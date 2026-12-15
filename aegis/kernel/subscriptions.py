"""Subscription lifecycle: invites, connection codes, liveness, and reminders.

A subscription is a person's company-managed coding assistant. It is backed by an
agent of kind ``subscription`` so rule resolution, evaluation, and audit are shared
with custom agents. Liveness comes from the plugin: every session start, session end,
and evaluation updates ``last_seen_at``. A subscription that stays silent past the
organization's inactivity window, or that the person disconnects explicitly, becomes
``disconnected`` and the person is emailed a fresh connection code.
"""

from __future__ import annotations

import base64
import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import select, text

from aegis.db.models import Agent, ApiKey, Organization, User
from aegis.db.session import set_current_org
from aegis.kernel.assistants import ASSISTANTS, Step, label
from aegis.kernel.models import (
    AdministrativeAudit,
    Subscription,
    SubscriptionInvite,
    UnitClosure,
)

logger = logging.getLogger(__name__)

INVITE_TTL = timedelta(days=2)
CODE_PREFIX = "aegc_"


def encode_connect_code(api_url: str, token: str) -> str:
    """Bundle the API address with the secret so the person pastes one value."""
    payload = f"{api_url.rstrip('/')}|{token}".encode()
    return CODE_PREFIX + base64.urlsafe_b64encode(payload).decode().rstrip("=")


def decode_connect_code(code: str) -> tuple[str, str]:
    if not code.startswith(CODE_PREFIX):
        raise ValueError("Not an Aegis connection code")
    raw = code[len(CODE_PREFIX) :]
    decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    api_url, _, token = decoded.rpartition("|")
    if not api_url or not token:
        raise ValueError("Malformed Aegis connection code")
    return api_url, token


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def install_steps(tool: str, code: str, settings) -> list[Step]:
    ref = settings.plugin_marketplace_ref
    return ASSISTANTS[tool].steps(code, settings.plugin_marketplace, ref)


def step_heading(tool: str, step: Step) -> str:
    where = "In your terminal, run" if step.where == "terminal" else f"In {label(tool)}, send"
    return where + (f" ({step.note})" if step.note else "") + ":"


def render_steps(tool: str, steps: list[Step]) -> list[str]:
    """Plain-text install steps for emails.

    Each command sits alone on an unindented line so copying the line copies exactly the
    command: leading spaces stop an assistant from treating a pasted line as a command,
    and trailing notes become arguments.
    """
    lines = []
    for number, step in enumerate(steps, start=1):
        lines += [*([""] if lines else []), f"{number}. {step_heading(tool, step)}", step.text]
    return lines


async def issue_invite(session, subscription, *, created_by, api_url) -> tuple[str, datetime]:
    """Create a single-use connection code; older unused codes stop working."""
    now = datetime.now(UTC)
    for previous in await session.scalars(
        select(SubscriptionInvite).where(
            SubscriptionInvite.organization_id == subscription.organization_id,
            SubscriptionInvite.subscription_id == subscription.id,
            SubscriptionInvite.consumed_at.is_(None),
        )
    ):
        previous.consumed_at = now
    token = token_urlsafe(32)
    invite = SubscriptionInvite(
        id=uuid4(),
        organization_id=subscription.organization_id,
        subscription_id=subscription.id,
        token_hash=token_hash(token),
        created_by=created_by,
        expires_at=now + INVITE_TTL,
    )
    session.add(invite)
    await session.flush()
    return encode_connect_code(api_url, token), invite.expires_at


async def default_unit(session, org_id: UUID, user_id: UUID, root_id: UUID) -> UUID:
    """The person's team: the deepest unit where they hold a role, else the root."""
    from aegis.kernel.models import RoleAssignment

    rows = (
        await session.execute(
            select(RoleAssignment.unit_id, UnitClosure.depth)
            .join(
                UnitClosure,
                (UnitClosure.organization_id == RoleAssignment.organization_id)
                & (UnitClosure.descendant_id == RoleAssignment.unit_id)
                & (UnitClosure.ancestor_id == root_id),
            )
            .where(RoleAssignment.organization_id == org_id, RoleAssignment.user_id == user_id)
            .order_by(UnitClosure.depth.desc())
        )
    ).first()
    return rows[0] if rows else root_id


def touch(subscription, event: str, client: dict | None = None, now: datetime | None = None):
    """Record plugin liveness; any sign of life reconnects a disconnected subscription."""
    now = now or datetime.now(UTC)
    if client:
        subscription.client = {**(subscription.client or {}), **client}
    if event == "heartbeat":
        # Only `aegis status` sends this, often from a terminal. It shows the key works,
        # not that the plugin runs inside the assistant, so it isn't liveness.
        return
    subscription.last_seen_at = now
    subscription.last_event = event
    if event == "disconnect":
        subscription.status = "disconnected"
        subscription.disconnected_at = now
        subscription.disconnect_reason = "disconnected_by_user"
        subscription.reminder_count = 0
        subscription.reminder_sent_at = None
    elif subscription.status in {"invited", "disconnected"}:
        subscription.status = "active"
        subscription.disconnected_at = None
        subscription.disconnect_reason = None
        subscription.reminder_count = 0
        subscription.reminder_sent_at = None


def reminder_email(*, org_name, tool, steps, reason, dashboard_url):
    name = label(tool)
    why = (
        "you disconnected it"
        if reason == "disconnected_by_user"
        else "we haven't heard from it recently"
    )
    body = "\n".join(
        [
            "Hi,",
            "",
            f"{org_name} requires the Aegis plugin to be connected in {name}. "
            f"Your {name} is currently disconnected from Aegis because {why}.",
            "",
            "To reconnect:",
            "",
            *render_steps(tool, steps),
            "",
            "This code works once and expires in 48 hours. If the plugin is already "
            f"installed, make sure it is enabled in {name}, then send only the last message.",
            "",
            f"Questions? Reply to your IT team, or see {dashboard_url}/subscriptions.",
        ]
    )
    return f"Action needed: reconnect Aegis in {name}", body


def invite_email(*, org_name, tool, steps, expires_at):
    name = label(tool)
    body = "\n".join(
        [
            "Hi,",
            "",
            f"{org_name} manages {name} with Aegis. Connect your {name} with these steps:",
            "",
            *render_steps(tool, steps),
            "",
            f"The code works once and expires {expires_at:%Y-%m-%d %H:%M} UTC. Once connected, "
            "your IT team can see that the plugin is active and which rules apply to you.",
        ]
    )
    return f"Connect {name} to {org_name}'s Aegis", body


async def run_monitor(
    session_factory, email_service, settings, now: datetime | None = None, org_ids=None
):
    """Mark silent subscriptions disconnected and send reminders. Safe to run repeatedly.

    ``org_ids`` limits the run to specific organizations; by default every organization
    with live subscriptions is checked.
    """
    now = now or datetime.now(UTC)
    inactive_before = now - timedelta(hours=settings.subscription_inactivity_hours)
    remind_before = now - timedelta(hours=settings.subscription_reminder_interval_hours)
    api_url = settings.public_api_url or "http://127.0.0.1:8080"
    summary = {"disconnected": 0, "reminded": 0}
    async with session_factory() as session:
        candidates = list(
            await session.scalars(
                text("SELECT organization_id FROM subscription_monitor_organizations()")
            )
        )
    for org_id in candidates:
        if org_ids is not None and org_id not in org_ids:
            continue
        async with session_factory() as session:
            async with session.begin():
                await set_current_org(session, org_id)
                org = await session.get(Organization, org_id)
                silent = await session.scalars(
                    select(Subscription).where(
                        Subscription.organization_id == org_id,
                        Subscription.status == "active",
                        Subscription.last_seen_at < inactive_before,
                    )
                )
                for sub in silent:
                    sub.status = "disconnected"
                    sub.disconnected_at = now
                    sub.disconnect_reason = "inactive"
                    sub.reminder_count = 0
                    sub.reminder_sent_at = None
                    summary["disconnected"] += 1
                    session.add(
                        AdministrativeAudit(
                            organization_id=org_id,
                            action="subscription.disconnected",
                            resource_id=sub.id,
                            details={"reason": "inactive"},
                        )
                    )
                await session.flush()
                if not email_service.configured:
                    continue
                due = await session.scalars(
                    select(Subscription).where(
                        Subscription.organization_id == org_id,
                        Subscription.status == "disconnected",
                        Subscription.reminder_count < settings.subscription_max_reminders,
                        (Subscription.reminder_sent_at.is_(None))
                        | (Subscription.reminder_sent_at <= remind_before),
                    )
                )
                for sub in list(due):
                    if await send_reminder(
                        session, sub, org, email_service, settings, api_url=api_url, now=now
                    ):
                        summary["reminded"] += 1
    return summary


async def send_reminder(session, sub, org, email_service, settings, *, api_url, now=None):
    now = now or datetime.now(UTC)
    person = await session.get(User, sub.user_id)
    if person is None:
        return False
    code, _ = await issue_invite(session, sub, created_by=None, api_url=api_url)
    subject, body = reminder_email(
        org_name=org.name,
        tool=sub.tool,
        steps=install_steps(sub.tool, code, settings),
        reason=sub.disconnect_reason,
        dashboard_url=settings.dashboard_url,
    )
    it_contact = (org.settings or {}).get("it_contact_email") or None
    try:
        # Copy IT on the first reminder only, so repeats don't flood their inbox.
        cc = it_contact if not sub.reminder_count else None
        await email_service.send(to=person.email, subject=subject, body=body, cc=cc)
    except Exception:  # noqa: BLE001 - one failed mailbox must not stop the run
        logger.exception("Subscription reminder failed for %s", sub.id)
        return False
    sub.reminder_count = (sub.reminder_count or 0) + 1
    sub.reminder_sent_at = now
    session.add(
        AdministrativeAudit(
            organization_id=sub.organization_id,
            action="subscription.reminder",
            resource_id=sub.id,
            details={"count": sub.reminder_count},
        )
    )
    await session.flush()
    return True


async def revoke_keys(session, agent_id: UUID, now: datetime | None = None) -> list[UUID]:
    now = now or datetime.now(UTC)
    revoked = []
    for key in await session.scalars(
        select(ApiKey).where(ApiKey.agent_id == agent_id, ApiKey.revoked_at.is_(None))
    ):
        key.revoked_at = now
        revoked.append(key.id)
    return revoked


def agent_name(tool: str, email: str) -> str:
    return f"{label(tool)} · {email}"


async def backing_agent(session, sub) -> Agent:
    return await session.get(Agent, sub.agent_id)
