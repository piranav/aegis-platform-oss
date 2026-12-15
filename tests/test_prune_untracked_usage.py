"""The one-off cleanup of coding-assistant usage from before an assistant first connected.

Needs KERNEL_TEST_DATABASE_URL (the runtime role) and DATABASE_URL (a role that bypasses
row security, standing in for the maintenance role).
"""

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.pool import NullPool

from aegis.db.models import AuditLogCache
from aegis.db.session import create_async_engine_from_url, create_session_factory
from aegis.telemetry.models import AgentSession, LlmCall
from scripts import prune_untracked_usage
from tests.test_kernel_integration import URL, platform, setup_teams  # noqa: F401
from tests.test_subscriptions import connect, invite

MAINTENANCE_URL = os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (URL and MAINTENANCE_URL), reason="Needs KERNEL_TEST_DATABASE_URL and DATABASE_URL"
)


def llm(call_id, at, session_id="resumed"):
    return {
        "type": "llm.call",
        "session_id": session_id,
        "call_id": call_id,
        "model": "gpt-5.6-sol",
        "occurred_at": at.isoformat(),
        "usage": {"input_tokens": 1000, "output_tokens": 10},
    }


async def plant_old_call(session_id: UUID, months_ago: int) -> None:
    """What older plugins did: a resumed session's history, stored before the guard."""
    engine = create_async_engine_from_url(MAINTENANCE_URL, poolclass=NullPool)
    async with create_session_factory(engine)() as db, db.begin():
        row = await db.get(AgentSession, session_id)
        old = datetime.now(UTC) - timedelta(days=30 * months_ago)
        db.add(
            LlmCall(
                id=uuid4(),
                organization_id=row.organization_id,
                session_id=row.id,
                agent_id=row.agent_id,
                external_id="from-august",
                model="gpt-5.6-sol",
                provider="openai",
                input_tokens=200_000_000,
                output_tokens=100,
                cache_read_tokens=0,
                cache_write_tokens=0,
                reasoning_tokens=0,
                occurred_at=old,
                attributes={},
            )
        )
        row.llm_call_count += 1
        row.input_tokens += 200_000_000
        row.output_tokens += 100
        row.started_at = old
    await engine.dispose()


def run(tmp_path, *extra):
    os.environ["AEGIS_MAINTENANCE_DATABASE_URL"] = MAINTENANCE_URL
    args = argparse.Namespace(probe_session=[], apply=False, backup_dir=str(tmp_path))
    for flag in extra:
        if flag == "--apply":
            args.apply = True
        else:
            args.probe_session.append(flag)
    asyncio.run(prune_untracked_usage.run(args))


def test_usage_from_before_first_connecting_is_removed_and_audit_kept(  # noqa: F811
    platform,  # noqa: F811
    tmp_path,
    capsys,
):
    c, admin, _dev, _a, _b, person, _ = setup_teams(platform)
    key = {
        "x-api-key": connect(
            c, invite(c, admin, person, tool="codex")["code"], tool="codex"
        ).json()["api_key"]
    }
    now = datetime.now(UTC)
    probe_key = f"probe-{uuid4().hex[:8]}"
    c.post("/v1/telemetry/events", headers=key, json={"events": [llm("today", now)]})
    probe = c.post(
        "/v1/evaluate",
        headers=key,
        json={
            "agent_name": "codex",
            "tool_name": "Bash",
            "tool_args": {"command": "ls"},
            "session_id": probe_key,
        },
    )
    assert probe.status_code == 200, probe.text
    (session,) = [
        s
        for s in c.get("/v1/sessions?agent_kind=subscription", headers=admin).json()["sessions"]
        if s["external_id"] == "resumed"
    ]
    asyncio.run(plant_old_call(UUID(session["id"]), months_ago=2))

    run(tmp_path, probe_key)
    assert "remove 1 earlier model calls (200,000,100 tokens" in capsys.readouterr().out
    assert not list(tmp_path.iterdir()), "a dry run changes and writes nothing"

    run(tmp_path, probe_key, "--apply")
    capsys.readouterr()
    run(tmp_path, probe_key)
    rerun = capsys.readouterr().out
    assert "remove 0 session(s) and undo the inventory usage of 0" in rerun, rerun
    detail = c.get(f"/v1/sessions/{session['id']}", headers=admin).json()
    assert (detail["llm_call_count"], detail["usage"]["input_tokens"]) == (1, 1000)
    assert detail["started_at"] >= now.isoformat()[:19]
    external = [
        s["external_id"]
        for s in c.get("/v1/sessions?agent_kind=subscription", headers=admin).json()["sessions"]
    ]
    assert probe_key not in external
    (backup,) = tmp_path.iterdir()
    saved = json.loads(backup.read_text())
    assert [call["external_id"] for call in saved["llm_calls"]] == ["from-august"]

    async def audit_rows():
        engine = create_async_engine_from_url(MAINTENANCE_URL, poolclass=NullPool)
        async with create_session_factory(engine)() as db:
            rows = await db.scalars(
                select(AuditLogCache).where(AuditLogCache.session_key == probe_key)
            )
            found = len(list(rows))
        await engine.dispose()
        return found

    assert asyncio.run(audit_rows()) == 1, "the audit trail is never changed"
