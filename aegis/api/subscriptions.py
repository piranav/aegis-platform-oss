"""Company-managed coding assistant subscriptions (Claude Code, Codex, Cursor).

IT invites people, each person connects the Aegis plugin with a single-use code, and
the plugin reports liveness. Rules are assigned with the existing rule-assignment
routes: to a team (optionally narrowed to subscriptions), a person, or the
subscription's backing agent.
"""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from aegis.api.auth import generate_api_key
from aegis.api.kernel import get_kernel
from aegis.db.models import Agent, ApiKey, Organization, User
from aegis.db.session import set_current_org
from aegis.kernel.assistants import ASSISTANTS, label
from aegis.kernel.models import (
    AdministrativeAudit,
    Membership,
    OrganizationalUnit,
    Subscription,
    SubscriptionInvite,
)
from aegis.kernel.service import Kernel
from aegis.kernel.subscriptions import (
    agent_name,
    decode_connect_code,
    default_unit,
    install_steps,
    invite_email,
    issue_invite,
    revoke_keys,
    send_reminder,
    token_hash,
    touch,
)
from aegis.kernel.types import KernelError, Resource

router = APIRouter(prefix="/v1/subscriptions")

Tool = Literal["claude-code", "codex"]
FAILURE_MODES = ("open", "closed")


class InviteInput(BaseModel):
    user_ids: list[UUID] = Field(min_length=1, max_length=200)
    tool: Tool
    unit_id: UUID | None = None
    send_email: bool = True


class UpdateInput(BaseModel):
    status: Literal["active", "suspended", "revoked"] | None = None
    unit_id: UUID | None = None


class SettingsInput(BaseModel):
    failure_mode: Literal["open", "closed"]


class ConnectInput(BaseModel):
    code: str = Field(min_length=10, max_length=600)
    tool: Tool
    client: dict = Field(default_factory=dict)


class HeartbeatInput(BaseModel):
    event: Literal["session_start", "session_end", "heartbeat", "disconnect"]
    client: dict = Field(default_factory=dict)


def _api_url(request: Request) -> str:
    settings = request.app.state.settings
    return settings.public_api_url or str(request.base_url).rstrip("/")


def _client(raw: dict) -> dict:
    """Keep only short descriptive strings; the plugin is not a trusted source."""
    allowed = (
        "hostname",
        "os",
        "os_user",
        "tool_version",
        "plugin_version",
        "account_email",
        "account_organization",
        "account_organization_id",
    )
    return {k: str(raw[k])[:200] for k in allowed if raw.get(k) not in (None, "")}


def _failure_mode(org) -> str:
    mode = (org.settings or {}).get("subscription_failure_mode", "open")
    return mode if mode in FAILURE_MODES else "open"


def _payload(sub, email, agent, unit, invite):
    now = datetime.now(UTC)
    pending = invite is not None and invite.consumed_at is None and invite.expires_at > now
    return {
        "id": str(sub.id),
        "tool": sub.tool,
        "tool_label": label(sub.tool),
        "status": sub.status,
        "user_id": str(sub.user_id),
        "email": email,
        "agent_id": str(sub.agent_id),
        "unit_id": str(agent.unit_id),
        "unit_name": unit.name if unit else None,
        "created_at": sub.created_at.isoformat() if sub.created_at else None,
        "connected_at": sub.connected_at.isoformat() if sub.connected_at else None,
        "first_connected_at": sub.first_connected_at.isoformat()
        if sub.first_connected_at
        else None,
        "last_seen_at": sub.last_seen_at.isoformat() if sub.last_seen_at else None,
        "last_event": sub.last_event,
        "disconnected_at": sub.disconnected_at.isoformat() if sub.disconnected_at else None,
        "disconnect_reason": sub.disconnect_reason,
        "client": sub.client or {},
        "reminder_count": sub.reminder_count,
        "reminder_sent_at": sub.reminder_sent_at.isoformat() if sub.reminder_sent_at else None,
        "invite_expires_at": invite.expires_at.isoformat() if pending else None,
    }


async def _require(kernel, action, unit_id=None):
    """Subscriptions are scoped by the team their assistant belongs to."""
    if unit_id is not None:
        await kernel.authorize(action, Resource(kernel.org_id, unit_id))
    elif not await kernel.can_anywhere(action):
        raise KernelError(403, "Subscription access is required")


async def _rows(kernel, subscription_id=None, user_id=None, action="subscription.read"):
    latest_invite = (
        select(
            SubscriptionInvite.subscription_id,
            func.max(SubscriptionInvite.created_at).label("created_at"),
        )
        .where(SubscriptionInvite.organization_id == kernel.org_id)
        .group_by(SubscriptionInvite.subscription_id)
        .subquery()
    )
    query = (
        select(Subscription, User.email, Agent, OrganizationalUnit, SubscriptionInvite)
        .join(User, User.id == Subscription.user_id)
        .join(Agent, Agent.id == Subscription.agent_id)
        .outerjoin(OrganizationalUnit, OrganizationalUnit.id == Agent.unit_id)
        .outerjoin(latest_invite, latest_invite.c.subscription_id == Subscription.id)
        .outerjoin(
            SubscriptionInvite,
            (SubscriptionInvite.subscription_id == Subscription.id)
            & (SubscriptionInvite.created_at == latest_invite.c.created_at),
        )
        .where(Subscription.organization_id == kernel.org_id)
        .order_by(User.email, Subscription.tool)
    )
    if subscription_id is not None:
        query = query.where(Subscription.id == subscription_id)
    if user_id is not None:
        query = query.where(Subscription.user_id == user_id)
    if not kernel.is_admin:
        query = query.where(Agent.unit_id.in_(await kernel.allowed_units(action)))
    return (await kernel.session.execute(query)).all()


async def _get(kernel, subscription_id):
    sub = await kernel.session.get(Subscription, subscription_id)
    if sub is None or sub.organization_id != kernel.org_id:
        raise KernelError(404, "Subscription not found")
    return sub


async def _unit(kernel, unit_id):
    unit = await kernel.session.get(OrganizationalUnit, unit_id)
    if unit is None or unit.organization_id != kernel.org_id:
        raise KernelError(404, "Team not found")
    return unit


@router.get("")
async def list_subscriptions(kernel: Kernel = Depends(get_kernel)):
    await _require(kernel, "subscription.read")
    return [_payload(*row) for row in await _rows(kernel)]


@router.get("/tools")
async def tools(kernel: Kernel = Depends(get_kernel)):
    await _require(kernel, "subscription.read")
    return [{"key": a.key, "label": a.label, "available": True} for a in ASSISTANTS.values()]


@router.get("/settings")
async def get_settings(kernel: Kernel = Depends(get_kernel)):
    await _require(kernel, "subscription.read")
    org = await kernel.session.get(Organization, kernel.org_id)
    return {"failure_mode": _failure_mode(org)}


@router.put("/settings")
async def save_settings(body: SettingsInput, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("subscription.manage")  # an organization-wide setting
    org = await kernel.session.get(Organization, kernel.org_id)
    org.settings = {**(org.settings or {}), "subscription_failure_mode": body.failure_mode}
    await kernel.record("subscription.settings", None, body.model_dump())
    return {"failure_mode": body.failure_mode}


@router.post("/invites", status_code=201)
async def invite(body: InviteInput, request: Request, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await _require(kernel, "subscription.manage")
    settings = request.app.state.settings
    email_service = request.app.state.email_service
    root = await kernel.root()
    if body.unit_id is not None:
        await _unit(kernel, body.unit_id)
    org = await kernel.session.get(Organization, kernel.org_id)
    results = []
    for user_id in dict.fromkeys(body.user_ids):
        member = await kernel.session.scalar(
            select(Membership).where(
                Membership.organization_id == kernel.org_id,
                Membership.user_id == user_id,
                Membership.active.is_(True),
            )
        )
        person = await kernel.session.get(User, user_id) if member else None
        if person is None:
            raise KernelError(422, "Invite active members of this organization")
        sub = await kernel.session.scalar(
            select(Subscription).where(
                Subscription.organization_id == kernel.org_id,
                Subscription.user_id == user_id,
                Subscription.tool == body.tool,
            )
        )
        if sub is None:
            unit_id = body.unit_id or await default_unit(
                kernel.session, kernel.org_id, user_id, root.id
            )
            await _require(kernel, "subscription.manage", unit_id)
            agent = Agent(
                id=uuid4(),
                organization_id=kernel.org_id,
                unit_id=unit_id,
                owner_id=user_id,
                kind="subscription",
                name=agent_name(body.tool, person.email),
                framework=body.tool,
                authorized_by=str(kernel.context.user_id),
                metadata_={"subscription": True},
            )
            kernel.session.add(agent)
            await kernel.session.flush()
            sub = Subscription(
                id=uuid4(),
                organization_id=kernel.org_id,
                user_id=user_id,
                agent_id=agent.id,
                tool=body.tool,
                status="invited",
                invited_by=kernel.context.user_id,
            )
            kernel.session.add(sub)
            await kernel.session.flush()
        elif sub.status in {"revoked", "suspended"}:
            raise KernelError(409, f"{person.email}'s {label(body.tool)} is {sub.status}")
        elif body.unit_id is not None:
            agent = await kernel.session.get(Agent, sub.agent_id)
            agent.unit_id = body.unit_id
        code, expires_at = await issue_invite(
            kernel.session, sub, created_by=kernel.context.user_id, api_url=_api_url(request)
        )
        steps = install_steps(body.tool, code, settings)
        emailed = False
        if body.send_email and email_service.configured:
            subject, text_body = invite_email(
                org_name=org.name, tool=body.tool, steps=steps, expires_at=expires_at
            )
            await email_service.send(to=person.email, subject=subject, body=text_body)
            emailed = True
        await kernel.record(
            "subscription.invite",
            sub.id,
            {"user_id": str(user_id), "tool": body.tool, "emailed": emailed},
        )
        results.append(
            {
                "subscription_id": str(sub.id),
                "user_id": str(user_id),
                "email": person.email,
                "tool": body.tool,
                "code": code,
                "steps": [step.text for step in steps],
                "instructions": [asdict(step) for step in steps],
                "expires_at": expires_at.isoformat(),
                "emailed": emailed,
            }
        )
    return {"invites": results, "email_configured": email_service.configured}


@router.get("/people/{user_id}")
async def get_person(user_id: UUID, kernel: Kernel = Depends(get_kernel)):
    """One person's coding assistants: the unit IT manages and approves tooling for."""

    await _require(kernel, "subscription.read")
    rows = await _rows(kernel, user_id=user_id)
    if not rows:
        raise KernelError(404, "This person has no assistant subscriptions")
    assistants = [_payload(*row) for row in rows]
    return {"user_id": str(user_id), "email": assistants[0]["email"], "assistants": assistants}


@router.get("/{subscription_id}")
async def get_subscription(subscription_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await _require(kernel, "subscription.read")
    rows = await _rows(kernel, subscription_id)
    if not rows:
        raise KernelError(404, "Subscription not found")
    payload = _payload(*rows[0])
    _, policies = await kernel.resolve_policies(rows[0][2])
    payload["policies"] = policies
    return payload


@router.patch("/{subscription_id}")
async def update_subscription(
    subscription_id: UUID,
    body: UpdateInput,
    request: Request,
    kernel: Kernel = Depends(get_kernel),
):
    if not body.model_fields_set:
        raise KernelError(422, "Select fields to update")
    await kernel.lock()
    sub = await _get(kernel, subscription_id)
    agent = await kernel.session.get(Agent, sub.agent_id)
    await _require(kernel, "subscription.manage", agent.unit_id)
    if body.unit_id is not None:
        await _unit(kernel, body.unit_id)
        await _require(kernel, "subscription.manage", body.unit_id)
        agent.unit_id = body.unit_id
    revoked = []
    if body.status == "suspended":
        sub.status, agent.status = "suspended", "disabled"
    elif body.status == "active":
        agent.status = "active"
        # A revoked subscription has no key left, so it needs a fresh invite to reconnect.
        live_key = await kernel.session.scalar(
            select(ApiKey.id).where(ApiKey.agent_id == agent.id, ApiKey.revoked_at.is_(None))
        )
        sub.status = "active" if live_key and sub.connected_at else "invited"
    elif body.status == "revoked":
        sub.status, agent.status = "revoked", "archived"
        revoked = await revoke_keys(kernel.session, agent.id)
    for key in await kernel.session.scalars(select(ApiKey.id).where(ApiKey.agent_id == agent.id)):
        await request.app.state.auth_service.invalidate_key(key)
    await kernel.record(
        "subscription.update",
        sub.id,
        {**body.model_dump(mode="json", exclude_unset=True), "revoked_keys": len(revoked)},
    )
    rows = await _rows(kernel, subscription_id)
    return _payload(*rows[0])


@router.post("/{subscription_id}/remind")
async def remind(subscription_id: UUID, request: Request, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    reminded = await _get(kernel, subscription_id)
    await _require(
        kernel, "subscription.manage", (await kernel.session.get(Agent, reminded.agent_id)).unit_id
    )
    settings = request.app.state.settings
    email_service = request.app.state.email_service
    if not email_service.configured:
        raise KernelError(503, "Email delivery is not configured")
    sub = await _get(kernel, subscription_id)
    if sub.status not in {"invited", "disconnected"}:
        raise KernelError(409, "Only invited or disconnected subscriptions need a reminder")
    org = await kernel.session.get(Organization, kernel.org_id)
    if sub.status == "invited":
        person = await kernel.session.get(User, sub.user_id)
        code, expires_at = await issue_invite(
            kernel.session, sub, created_by=kernel.context.user_id, api_url=_api_url(request)
        )
        subject, body = invite_email(
            org_name=org.name,
            tool=sub.tool,
            steps=install_steps(sub.tool, code, settings),
            expires_at=expires_at,
        )
        await email_service.send(to=person.email, subject=subject, body=body)
    elif not await send_reminder(
        kernel.session, sub, org, email_service, settings, api_url=_api_url(request)
    ):
        raise KernelError(502, "The reminder could not be sent")
    await kernel.record("subscription.remind", sub.id)
    return {"ok": True}


@router.post("/connect")
async def connect(body: ConnectInput, request: Request):
    """Exchange a single-use code for a subscription key. Public: the code is the credential."""
    factory = request.app.state.session_factory
    if factory is None:
        raise HTTPException(503, "Database is required")
    try:
        _, token = decode_connect_code(body.code.strip())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    digest = token_hash(token)
    async with factory() as session:
        async with session.begin():
            org_id = await session.scalar(
                text("SELECT organization_id FROM lookup_subscription_invite(:hash)"),
                {"hash": digest},
            )
            if org_id is None:
                raise HTTPException(400, "This code is invalid, already used, or expired")
            await set_current_org(session, org_id)
            invite_row = await session.scalar(
                select(SubscriptionInvite)
                .where(SubscriptionInvite.token_hash == digest)
                .with_for_update()
            )
            now = datetime.now(UTC)
            if (
                invite_row is None
                or invite_row.consumed_at is not None
                or invite_row.expires_at <= now
            ):
                raise HTTPException(400, "This code is invalid, already used, or expired")
            sub = await session.get(Subscription, invite_row.subscription_id)
            if sub.tool != body.tool:
                raise HTTPException(
                    400, f"This code is for {label(sub.tool)}, not {label(body.tool)}"
                )
            if sub.status in {"suspended", "revoked"}:
                raise HTTPException(403, f"This subscription is {sub.status}; contact IT")
            org = await session.get(Organization, org_id)
            member = await session.scalar(
                select(Membership).where(
                    Membership.organization_id == org_id,
                    Membership.user_id == sub.user_id,
                    Membership.active.is_(True),
                )
            )
            if org is None or org.status != "active" or member is None:
                raise HTTPException(403, "Organization membership is inactive")
            invite_row.consumed_at = now
            agent = await session.get(Agent, sub.agent_id)
            agent.status = "active"
            # One live key per subscription: connecting a new machine replaces the old one.
            revoked = await revoke_keys(session, agent.id, now)
            plain_key, prefix = generate_api_key()
            session.add(
                ApiKey(
                    organization_id=org_id,
                    agent_id=agent.id,
                    prefix=prefix,
                    key_hash=request.app.state.auth_service.hash_key(plain_key),
                    scopes=["evaluate"],
                )
            )
            sub.connected_at = now
            sub.first_connected_at = sub.first_connected_at or now
            touch(sub, "connect", _client(body.client), now)
            person = await session.get(User, sub.user_id)
            session.add(
                AdministrativeAudit(
                    organization_id=org_id,
                    actor_id=sub.user_id,
                    action="subscription.connect",
                    resource_id=sub.id,
                    details={"client": sub.client, "replaced_keys": len(revoked)},
                )
            )
            await session.flush()
            result = {
                "api_key": plain_key,
                "subscription_id": str(sub.id),
                "organization": org.name,
                "email": person.email,
                "tool": sub.tool,
                "failure_mode": _failure_mode(org),
                # Usage is tracked from here, across reconnects; the plugin reads from it.
                "tracked_since": sub.first_connected_at.isoformat(),
            }
    for key_id in revoked:
        await request.app.state.auth_service.invalidate_key(key_id)
    return result


@router.post("/heartbeat")
async def heartbeat(body: HeartbeatInput, request: Request, kernel: Kernel = Depends(get_kernel)):
    agent_id = kernel.context.agent_id
    if agent_id is None:
        raise KernelError(403, "A subscription key is required")
    sub = await kernel.session.scalar(
        select(Subscription).where(
            Subscription.organization_id == kernel.org_id, Subscription.agent_id == agent_id
        )
    )
    if sub is None:
        raise KernelError(403, "This key does not belong to a subscription")
    touch(sub, body.event, _client(body.client))
    if body.event == "disconnect":
        agent = await kernel.session.get(Agent, agent_id)
        revoked = await revoke_keys(kernel.session, agent.id)
        for key_id in revoked:
            await request.app.state.auth_service.invalidate_key(key_id)
        kernel.session.add(
            AdministrativeAudit(
                organization_id=kernel.org_id,
                actor_id=sub.user_id,
                action="subscription.disconnected",
                resource_id=sub.id,
                details={"reason": "disconnected_by_user"},
            )
        )
    await kernel.session.flush()
    org = await kernel.session.get(Organization, kernel.org_id)
    tracked = sub.first_connected_at.isoformat() if sub.first_connected_at else None
    return {"status": sub.status, "failure_mode": _failure_mode(org), "tracked_since": tracked}
