"""Remove coding-assistant usage that should never have been tracked.

Coding assistants are tracked from when they first connected to Aegis. Before the
gateway enforced that, a resumed session could report its whole history; this removes
those model calls and repairs what was derived from them (session totals, token
drivers, model usage in the inventory). ``--probe-session`` also removes named test
sessions' telemetry and the inventory usage they added. The audit trail is never
changed: governance decisions stay on record.

Dry run by default. ``--apply`` first writes a JSON backup of every row it removes or
changes. Run with the maintenance database role (it reads across organizations):

    bin/aegis prune-untracked-usage [--probe-session KEY ...] [--apply]
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, text

from aegis.api.settings import ApiSettings
from aegis.db.models import AuditLogCache, User
from aegis.db.session import create_async_engine_from_url, create_session_factory
from aegis.inventory.components import ComponentKind, ComponentPath, InvalidComponentPathError
from aegis.inventory.models import AgentDependency, InventoryComponent
from aegis.inventory.resolution import ToolCall, ToolCallResolver
from aegis.kernel.models import Subscription
from aegis.telemetry.models import AgentSession, LlmCall, LlmToolCall
from aegis.tokenomics.repository import TokenomicsRepository
from aegis.tokenomics.service import TokenAttributionService

TOKEN_COLUMNS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
)


def row_dict(row: Any) -> dict:
    return {c.name: getattr(row, c.key) for c in row.__table__.columns}


def jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [jsonable(v) for v in value]
    return value


class Plan:
    def __init__(self) -> None:
        self.calls: list[LlmCall] = []
        self.probe_sessions: list[AgentSession] = []
        self.probe_audit: list[AuditLogCache] = []
        self.lines: list[str] = []


async def build_plan(session, probe_keys: list[str]) -> Plan:
    plan = Plan()
    subs = (
        await session.execute(
            select(Subscription, User.email)
            .join(User, User.id == Subscription.user_id)
            .where(Subscription.first_connected_at.is_not(None))
        )
    ).all()
    for sub, email in subs:
        calls = list(
            await session.scalars(
                select(LlmCall).where(
                    LlmCall.organization_id == sub.organization_id,
                    LlmCall.agent_id == sub.agent_id,
                    LlmCall.occurred_at < sub.first_connected_at,
                )
            )
        )
        if calls:
            tokens = sum(c.input_tokens + c.output_tokens for c in calls)
            sessions = len({c.session_id for c in calls})
            first = min(c.occurred_at for c in calls)
            plan.lines.append(
                f"{email} · {sub.tool}: first connected {sub.first_connected_at:%Y-%m-%d %H:%M}Z; "
                f"remove {len(calls)} earlier model calls ({tokens:,} tokens, from "
                f"{first:%Y-%m-%d}) in {sessions} session(s)"
            )
            plan.calls.extend(calls)
    if probe_keys:
        agents = select(Subscription.agent_id)
        plan.probe_sessions = list(
            await session.scalars(
                select(AgentSession).where(
                    AgentSession.external_id.in_(probe_keys), AgentSession.agent_id.in_(agents)
                )
            )
        )
        # Audit records stay, so they can't say whether their usage was undone already:
        # undo it only together with removing the session, which happens once.
        live = [(s.agent_id, s.external_id) for s in plan.probe_sessions]
        plan.probe_audit = [
            row
            for row in await session.scalars(
                select(AuditLogCache).where(
                    AuditLogCache.session_key.in_(probe_keys), AuditLogCache.agent_id.in_(agents)
                )
            )
            if (row.agent_id, row.session_key) in live
        ]
        plan.lines.append(
            f"probe sessions {probe_keys}: remove {len(plan.probe_sessions)} session(s) and "
            f"undo the inventory usage of {len(plan.probe_audit)} governed call(s) "
            "(their audit records stay)"
        )
    # Calls inside probe sessions go with the session.
    probe_ids = {s.id for s in plan.probe_sessions}
    plan.calls = [c for c in plan.calls if c.session_id not in probe_ids]
    return plan


async def apply(session, plan: Plan, backup: dict) -> None:
    resolver = ToolCallResolver()
    removed = {c.id for c in plan.calls}
    affected = {(c.organization_id, c.session_id) for c in plan.calls}

    # ------------------------------------------------------ inventory usage to undo
    # Model uses come from each removed call; probe tool uses from each audited call.
    undo: Counter = Counter()  # (org, agent, identity) -> uses
    for call in plan.calls:
        try:
            identity = ComponentPath.of((ComponentKind.MODEL, call.model)).identity
        except InvalidComponentPathError:
            continue
        undo[(call.organization_id, call.agent_id, identity)] += 1
    for probe in plan.probe_audit:
        context = (probe.full_payload.get("action") or {}).get("context") or {}
        if (probe.full_payload.get("evaluation_phase") or "input") != "input":
            continue
        call = ToolCall(
            context.get("tool_name") or probe.tool_name, context.get("tool_args") or {}
        )
        for path in resolver.resolve_all(call):
            for ancestor in path.lineage():
                undo[(probe.organization_id, probe.agent_id, ancestor.identity)] += 1
    for (org_id, agent_id, identity), uses in undo.items():
        edge = await session.scalar(
            select(AgentDependency)
            .join(
                InventoryComponent,
                (InventoryComponent.organization_id == AgentDependency.organization_id)
                & (InventoryComponent.id == AgentDependency.component_id),
            )
            .where(
                AgentDependency.organization_id == org_id,
                AgentDependency.agent_id == agent_id,
                InventoryComponent.identity == identity,
            )
        )
        if edge is None:
            continue
        backup["dependencies"].append(row_dict(edge))
        edge.use_count = max(0, edge.use_count - uses)
        if edge.use_count == 0:
            edge.first_used_at = edge.last_used_at = None

    # --------------------------------------------------------------- model calls
    for call in plan.calls:
        backup["llm_calls"].append(row_dict(call))
    for org_id, session_id in affected:
        links = list(
            await session.scalars(
                select(LlmToolCall).where(
                    LlmToolCall.organization_id == org_id, LlmToolCall.session_id == session_id
                )
            )
        )
        for link in links:
            touches = {link.requested_by, link.consumed_by} - {None}
            if touches and touches <= removed:
                backup["llm_tool_calls"].append(row_dict(link))
                await session.delete(link)
    if removed:
        await session.execute(delete(LlmCall).where(LlmCall.id.in_(removed)))

    # ------------------------------------------------- sessions: repair or remove
    for org_id, session_id in affected:
        row = await session.get(AgentSession, session_id)
        if row is None:
            continue
        backup["sessions"].append(row_dict(row))
        kept = list(
            await session.scalars(
                select(LlmCall).where(
                    LlmCall.organization_id == org_id, LlmCall.session_id == session_id
                )
            )
        )
        if not kept and not row.tool_call_count:
            await session.delete(row)
            continue
        row.llm_call_count = len(kept)
        for column in TOKEN_COLUMNS:
            setattr(row, column, sum(getattr(c, column) for c in kept))
        if kept:
            row.started_at = max(row.started_at, min(c.occurred_at for c in kept))
            row.turn_started_at = max(row.turn_started_at, row.started_at)
        await session.flush()
        await TokenAttributionService(TokenomicsRepository(session, org_id)).recompute(session_id)

    # ---------------------------------------------------------- probe sessions
    for probe_session in plan.probe_sessions:
        backup["sessions"].append(row_dict(probe_session))
        await session.delete(probe_session)  # its calls, links and drivers cascade
    await session.flush()


async def run(args: argparse.Namespace) -> None:
    settings = ApiSettings.from_env()
    url = settings.maintenance_database_url or settings.database_url
    engine = create_async_engine_from_url(url)
    try:
        async with create_session_factory(engine)() as session:
            bypass = await session.scalar(
                text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user")
            )
            if not bypass:
                raise SystemExit(
                    "Run with the maintenance database role (AEGIS_MAINTENANCE_DATABASE_URL)"
                )
            plan = await build_plan(session, args.probe_session)
            print("\n".join(plan.lines) or "Nothing to remove.")
            if not args.apply or not (plan.calls or plan.probe_sessions):
                if plan.lines and not args.apply:
                    print("\nDry run: nothing changed. Re-run with --apply to remove these.")
                return
            backup: dict = defaultdict(list)
            async with session.begin_nested():
                await apply(session, plan, backup)
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            path = Path(args.backup_dir) / f"pruned-usage-{stamp}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(jsonable(backup), indent=1))
            await session.commit()
            counts = {k: len(v) for k, v in backup.items()}
            print(f"\nApplied. Backup of removed and changed rows: {path}\n{counts}")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--probe-session", action="append", default=[], metavar="KEY")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", default="backups")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
