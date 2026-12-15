"""Directory connections, synced people, and invitation management for IT administrators."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from aegis.api.kernel import get_kernel
from aegis.db.models import User
from aegis.directory import google, microsoft
from aegis.directory.google import DirectoryProviderError
from aegis.directory.invites import (
    deliver_invitation,
    invitation_payload,
    issue_invitation,
)
from aegis.directory.models import DirectoryConnection, DirectoryGroup, DirectoryUser
from aegis.directory.service import (
    consume_state,
    deliver_pending,
    make_state,
    parse_csv,
    provider_configured,
    record_sync,
    redirect_uri,
    run_pull_sync,
)
from aegis.directory.sync import (
    MAPPING_FIELDS,
    apply_records,
    default_settings,
    invite_people,
    org_root,
    resolve_mapping,
)
from aegis.kernel import access as access_grants
from aegis.kernel.models import Invitation, Membership, OrganizationalUnit
from aegis.kernel.service import Kernel
from aegis.kernel.types import KernelError

router = APIRouter(prefix="/v1")


def _provider_error(exc: DirectoryProviderError) -> KernelError:
    return KernelError(502, str(exc))


def connection_payload(connection: DirectoryConnection, counts: dict | None = None) -> dict:
    return {
        "id": str(connection.id),
        "provider": connection.provider,
        "status": connection.status,
        "external_tenant": connection.external_tenant,
        "display_name": connection.display_name,
        "settings": connection.settings or {},
        "created_at": connection.created_at.isoformat() if connection.created_at else None,
        "last_sync_at": connection.last_sync_at.isoformat() if connection.last_sync_at else None,
        "last_sync_summary": connection.last_sync_summary or {},
        "last_error": connection.last_error,
        "people": (counts or {}).get(connection.id, 0),
    }


async def _connection(kernel: Kernel, connection_id: UUID) -> DirectoryConnection:
    row = await kernel.session.get(DirectoryConnection, connection_id)
    if row is None or row.organization_id != kernel.org_id or row.status == "disconnected":
        raise KernelError(404, "Directory connection not found")
    return row


async def _upsert_connection(kernel: Kernel, provider: str, tenant: str | None):
    """One live connection per provider and tenant; reconnecting refreshes credentials."""

    query = select(DirectoryConnection).where(
        DirectoryConnection.organization_id == kernel.org_id,
        DirectoryConnection.provider == provider,
    )
    if tenant is not None:
        query = query.where(DirectoryConnection.external_tenant == tenant)
    row = await kernel.session.scalar(query.order_by(DirectoryConnection.created_at.desc()))
    if row is None:
        root = await org_root(kernel.session, kernel.org_id)
        row = DirectoryConnection(
            organization_id=kernel.org_id,
            provider=provider,
            external_tenant=tenant,
            settings=default_settings(root),
            connected_by=kernel.context.user_id,
        )
        kernel.session.add(row)
    row.status = "active"
    row.last_error = None
    return row


# ---------------------------------------------------------------- providers and connections


@router.get("/directory/providers")
async def providers(request: Request, kernel: Kernel = Depends(get_kernel)):
    await kernel.require("people.manage")
    settings = request.app.state.settings
    email = request.app.state.email_service
    api_base = (settings.public_api_url or str(request.base_url)).rstrip("/")
    return {
        "email": {"configured": email.configured, "backend": email.backend},
        "providers": {
            name: {
                "configured": provider_configured(settings, name),
                "redirect_uri": redirect_uri(settings, name)
                if name in {"google", "microsoft"}
                else None,
            }
            for name in ("google", "microsoft", "scim", "csv")
        },
        "scim_base_url": f"{api_base}/scim/v2",
        "mapping_fields": list(MAPPING_FIELDS),
    }


@router.get("/directory/connections")
async def connections(kernel: Kernel = Depends(get_kernel)):
    await kernel.require("people.manage")
    rows = list(
        await kernel.session.scalars(
            select(DirectoryConnection)
            .where(
                DirectoryConnection.organization_id == kernel.org_id,
                DirectoryConnection.status != "disconnected",
            )
            .order_by(DirectoryConnection.created_at)
        )
    )
    counts: dict = {}
    for connection_id in await kernel.session.scalars(
        select(DirectoryUser.connection_id).where(
            DirectoryUser.organization_id == kernel.org_id, DirectoryUser.status != "removed"
        )
    ):
        counts[connection_id] = counts.get(connection_id, 0) + 1
    return [connection_payload(r, counts) for r in rows]


@router.post("/directory/{provider}/connect")
async def start_connect(
    provider: Literal["google", "microsoft"],
    request: Request,
    kernel: Kernel = Depends(get_kernel),
):
    await kernel.require("people.manage")
    settings = request.app.state.settings
    if not provider_configured(settings, provider):
        raise KernelError(
            503,
            f"{provider.title()} sign-in isn't configured. Set the AEGIS_"
            f"{provider.upper()}_CLIENT_ID and _CLIENT_SECRET environment variables.",
        )
    state = await make_state(
        request.app.state.cache,
        settings,
        org_id=kernel.org_id,
        user_id=kernel.context.user_id,
        provider=provider,
    )
    module = google if provider == "google" else microsoft
    client_id = settings.google_client_id if provider == "google" else settings.microsoft_client_id
    return {
        "authorize_url": module.authorize_url(client_id, redirect_uri(settings, provider), state)
    }


class CompleteInput(BaseModel):
    state: str = Field(min_length=10, max_length=4000)
    code: str | None = Field(default=None, max_length=4000)
    tenant: str | None = Field(default=None, max_length=100)
    error: str | None = Field(default=None, max_length=500)
    error_description: str | None = Field(default=None, max_length=2000)


@router.post("/directory/{provider}/complete")
async def complete_connect(
    provider: Literal["google", "microsoft"],
    body: CompleteInput,
    request: Request,
    kernel: Kernel = Depends(get_kernel),
):
    """Finish OAuth from the dashboard callback page, then run the first sync."""

    await kernel.lock()
    await kernel.require("people.manage")
    settings = request.app.state.settings
    transport = getattr(request.app.state, "directory_transport", None)
    if body.error:
        raise KernelError(400, body.error_description or body.error)
    try:
        await consume_state(
            request.app.state.cache,
            settings,
            body.state,
            org_id=kernel.org_id,
            user_id=kernel.context.user_id,
            provider=provider,
        )
        if provider == "google":
            if not body.code:
                raise DirectoryProviderError("Google didn't return an authorization code")
            refresh, domain = await google.exchange_code(
                body.code,
                client_id=settings.google_client_id,
                client_secret=settings.google_client_secret,
                redirect_uri=redirect_uri(settings, "google"),
                transport=transport,
            )
            connection = await _upsert_connection(kernel, "google", domain)
            connection.display_name = domain
            connection.credentials_encrypted = request.app.state.secret_cipher.encrypt(refresh)
        else:
            tenant = microsoft.validate_tenant(body.tenant or "")
            connection = await _upsert_connection(kernel, "microsoft", tenant)
        await kernel.session.flush()
        result = await run_pull_sync(
            kernel.session,
            connection,
            settings,
            request.app.state.secret_cipher,
            transport=transport,
            actor_id=kernel.context.user_id,
        )
    except DirectoryProviderError as exc:
        raise _provider_error(exc) from exc
    if provider == "microsoft" and not connection.display_name:
        domains = [u.email.split("@", 1)[1] for u in await _people(kernel, connection.id)]
        connection.display_name = max(set(domains), key=domains.count) if domains else None
    await deliver_pending(kernel.session, request.app.state.email_service, settings, result)
    await kernel.record(
        "directory.connect",
        connection.id,
        {"provider": provider, "tenant": connection.external_tenant},
    )
    return connection_payload(connection, {connection.id: result.summary.get("total", 0)})


class ScimCreate(BaseModel):
    display_name: str = Field(default="SCIM", min_length=1, max_length=120)


@router.post("/directory/scim", status_code=201)
async def create_scim(body: ScimCreate, request: Request, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("people.manage")
    root = await org_root(kernel.session, kernel.org_id)
    token = "aegs_" + token_urlsafe(36)
    connection = DirectoryConnection(
        organization_id=kernel.org_id,
        provider="scim",
        display_name=body.display_name,
        scim_token_hash=sha256(token.encode()).hexdigest(),
        settings=default_settings(root),
        connected_by=kernel.context.user_id,
    )
    kernel.session.add(connection)
    await kernel.session.flush()
    await kernel.record("directory.connect", connection.id, {"provider": "scim"})
    settings = request.app.state.settings
    api_base = (settings.public_api_url or str(request.base_url)).rstrip("/")
    return {
        "connection": connection_payload(connection),
        "scim_base_url": f"{api_base}/scim/v2",
        "token": token,
    }


@router.post("/directory/connections/{connection_id}/rotate-token")
async def rotate_scim(connection_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("people.manage")
    connection = await _connection(kernel, connection_id)
    if connection.provider != "scim":
        raise KernelError(422, "Only SCIM connections use tokens")
    token = "aegs_" + token_urlsafe(36)
    connection.scim_token_hash = sha256(token.encode()).hexdigest()
    await kernel.record("directory.rotate_token", connection.id)
    return {"token": token}


class GrantSpecInput(BaseModel):
    permission: str = Field(min_length=1, max_length=64)
    scope: Literal["company", "team", "own"]
    unit_id: UUID | None = None


class AccessSpec(BaseModel):
    grants: list[GrantSpecInput] = Field(min_length=1, max_length=100)


class RuleInput(BaseModel):
    field: Literal["group", "org_unit", "department", "email_domain", "title"]
    value: str = Field(min_length=1, max_length=300)
    access: AccessSpec


class SettingsInput(BaseModel):
    auto_invite: bool | None = None
    deprovision: bool | None = None
    # ``None`` in the body leaves it unchanged; send ``{"invite": false}`` semantics via
    # ``default_access_none`` to stop inviting people no rule matches.
    default_access: AccessSpec | None = None
    default_access_none: bool = False
    rules: list[RuleInput] | None = Field(default=None, max_length=200)


async def _checked_access(kernel, spec: AccessSpec) -> dict:
    grants = await access_grants.normalize(kernel, spec.grants)
    await access_grants.ensure_can_grant(kernel, grants)
    return {"grants": grants}


@router.patch("/directory/connections/{connection_id}")
async def update_connection(
    connection_id: UUID, body: SettingsInput, kernel: Kernel = Depends(get_kernel)
):
    await kernel.lock()
    await kernel.require("people.manage")
    connection = await _connection(kernel, connection_id)
    current = dict(connection.settings or {})
    if body.default_access_none:
        current["default_access"] = None
    elif body.default_access is not None:
        current["default_access"] = await _checked_access(kernel, body.default_access)
    if body.rules is not None:
        current["rules"] = [
            {"field": r.field, "value": r.value, "access": await _checked_access(kernel, r.access)}
            for r in body.rules
        ]
    for key in ("auto_invite", "deprovision"):
        value = getattr(body, key)
        if value is not None:
            current[key] = value
    connection.settings = current
    await kernel.record("directory.update", connection.id, current)
    return connection_payload(connection)


@router.post("/directory/connections/{connection_id}/sync")
async def sync_now(connection_id: UUID, request: Request, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("people.manage")
    connection = await _connection(kernel, connection_id)
    settings = request.app.state.settings
    try:
        if connection.provider in {"google", "microsoft"}:
            result = await run_pull_sync(
                kernel.session,
                connection,
                settings,
                request.app.state.secret_cipher,
                transport=getattr(request.app.state, "directory_transport", None),
                actor_id=kernel.context.user_id,
            )
        else:
            # Pushed directories: re-apply mapping and auto-invite to what we already hold.
            from aegis.directory.sync import SyncResult, reconcile

            result = SyncResult()
            people = await _people(kernel, connection.id)
            await reconcile(
                kernel.session,
                connection,
                people,
                result,
                ttl_hours=settings.invitation_ttl_hours,
                actor_id=kernel.context.user_id,
            )
            result.summary["total"] = len(people)
            record_sync(connection, result)
    except DirectoryProviderError as exc:
        # Keep the error status visible: commit it instead of rolling back with a 4xx/5xx.
        return {"ok": False, "error": str(exc), "connection": connection_payload(connection)}
    await deliver_pending(kernel.session, request.app.state.email_service, settings, result)
    connection.last_sync_summary = dict(result.summary)
    return {"ok": True, "summary": result.summary, "connection": connection_payload(connection)}


@router.delete("/directory/connections/{connection_id}")
async def disconnect(connection_id: UUID, kernel: Kernel = Depends(get_kernel)):
    """Forget the directory and its credentials. Existing members keep their access."""

    await kernel.lock()
    await kernel.require("people.manage")
    connection = await _connection(kernel, connection_id)
    await kernel.session.execute(
        delete(DirectoryUser).where(DirectoryUser.connection_id == connection.id)
    )
    await kernel.session.execute(
        delete(DirectoryGroup).where(DirectoryGroup.connection_id == connection.id)
    )
    connection.status = "disconnected"
    connection.credentials_encrypted = None
    connection.scim_token_hash = None
    await kernel.record("directory.disconnect", connection.id, {"provider": connection.provider})
    return {"ok": True}


class CsvInput(BaseModel):
    csv: str = Field(min_length=5, max_length=2_000_000)
    invite: bool = True


@router.post("/directory/csv/import")
async def import_csv(body: CsvInput, request: Request, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("people.manage")
    settings = request.app.state.settings
    try:
        records, errors = await parse_csv(kernel.session, kernel.org_id, body.csv)
    except DirectoryProviderError as exc:
        raise KernelError(422, str(exc)) from exc
    if any(record.admin for record in records):
        await kernel.admin()  # only admins can make admins
    connection = await _upsert_connection(kernel, "csv", None)
    connection.display_name = "CSV upload"
    await kernel.session.flush()
    settings_snapshot = dict(connection.settings or {})
    # A CSV upload is an explicit instruction, so its invite choice wins for this import.
    connection.settings = {**settings_snapshot, "auto_invite": body.invite}
    result = await apply_records(
        kernel.session,
        connection,
        records,
        full=False,
        ttl_hours=settings.invitation_ttl_hours,
        actor_id=kernel.context.user_id,
    )
    connection.settings = settings_snapshot
    record_sync(connection, result)
    await deliver_pending(kernel.session, request.app.state.email_service, settings, result)
    connection.last_sync_summary = dict(result.summary)
    await kernel.record("directory.csv_import", connection.id, result.summary)
    return {
        "summary": result.summary,
        "errors": errors,
        "connection": connection_payload(connection),
    }


# ------------------------------------------------------------------------- directory people


async def _people(kernel, connection_id) -> list[DirectoryUser]:
    return list(
        await kernel.session.scalars(
            select(DirectoryUser).where(
                DirectoryUser.organization_id == kernel.org_id,
                DirectoryUser.connection_id == connection_id,
            )
        )
    )


@router.get("/directory/users")
async def directory_users(connection_id: UUID | None = None, kernel: Kernel = Depends(get_kernel)):
    await kernel.require("people.manage")
    query = (
        select(DirectoryUser, DirectoryConnection)
        .join(DirectoryConnection, DirectoryConnection.id == DirectoryUser.connection_id)
        .where(
            DirectoryUser.organization_id == kernel.org_id,
            DirectoryConnection.status != "disconnected",
        )
        .order_by(DirectoryUser.email)
    )
    if connection_id is not None:
        query = query.where(DirectoryUser.connection_id == connection_id)
    rows = (await kernel.session.execute(query.limit(5000))).all()
    emails = {person.email for person, _ in rows}
    members = {
        email: active
        for email, active in (
            await kernel.session.execute(
                select(User.email, Membership.active)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.organization_id == kernel.org_id, User.email.in_(emails))
            )
        ).all()
    }
    now = datetime.now(UTC)
    invites = {
        i.email: i
        for i in await kernel.session.scalars(
            select(Invitation)
            .where(
                Invitation.organization_id == kernel.org_id,
                Invitation.email.in_(emails),
                Invitation.consumed_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now,
            )
            .order_by(Invitation.created_at)
        )
    }
    names = {
        str(u.id): u.name
        for u in await kernel.session.scalars(
            select(OrganizationalUnit).where(OrganizationalUnit.organization_id == kernel.org_id)
        )
    }
    payload = []
    for person, connection in rows:
        if person.email in members:
            state = "member" if members[person.email] else "suspended_member"
        elif person.email in invites:
            state = "invited"
        else:
            state = "not_invited"
        mapping = resolve_mapping(connection.settings or {}, person)
        payload.append(
            {
                "id": str(person.id),
                "connection_id": str(connection.id),
                "provider": connection.provider,
                "email": person.email,
                "name": person.name,
                "status": person.status,
                "department": person.department,
                "title": person.title,
                "org_unit_path": person.org_unit_path,
                "groups": person.groups or [],
                "state": state,
                "proposed_access": access_grants.summary(mapping, names) if mapping else None,
                "proposed_admin": bool(mapping)
                and any(g["permission"] == "admin" for g in mapping),
                "invitation_id": str(invites[person.email].id)
                if person.email in invites
                else None,
            }
        )
    return payload


class InvitePeopleInput(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=1000)
    # Explicit access for everyone selected; omit to use each directory's mapping.
    grants: list[GrantSpecInput] | None = Field(default=None, max_length=100)


@router.post("/directory/users/invite")
async def invite_directory_people(
    body: InvitePeopleInput, request: Request, kernel: Kernel = Depends(get_kernel)
):
    await kernel.lock()
    await kernel.require("people.manage")
    settings = request.app.state.settings
    explicit = await access_grants.normalize(kernel, body.grants) if body.grants else None
    people = list(
        await kernel.session.scalars(
            select(DirectoryUser).where(
                DirectoryUser.organization_id == kernel.org_id, DirectoryUser.id.in_(body.ids)
            )
        )
    )
    summary: dict[str, int] = {}
    by_connection: dict[UUID, list[DirectoryUser]] = {}
    for person in people:
        by_connection.setdefault(person.connection_id, []).append(person)
    for connection_id, group in by_connection.items():
        connection = await _connection(kernel, connection_id)
        # Never invite anyone with more than the inviter could grant directly.
        for person in group:
            chosen = explicit or resolve_mapping(connection.settings or {}, person)
            await access_grants.ensure_can_grant(kernel, chosen or [])
        result = await invite_people(
            kernel.session,
            connection,
            group,
            ttl_hours=settings.invitation_ttl_hours,
            actor_id=kernel.context.user_id,
            grants=explicit,
        )
        await deliver_pending(kernel.session, request.app.state.email_service, settings, result)
        for key, value in result.summary.items():
            summary[key] = summary.get(key, 0) + value
    await kernel.record("directory.invite", None, {"count": len(people), **summary})
    return {"summary": summary}


# ------------------------------------------------------------------------------ invitations


@router.get("/invitations")
async def list_invitations(include_closed: bool = False, kernel: Kernel = Depends(get_kernel)):
    await kernel.require("people.manage")
    query = select(Invitation).where(Invitation.organization_id == kernel.org_id)
    if not include_closed:
        query = query.where(Invitation.consumed_at.is_(None), Invitation.revoked_at.is_(None))
    rows = await kernel.session.scalars(query.order_by(Invitation.created_at.desc()).limit(500))
    return [invitation_payload(r) for r in rows]


@router.post("/invitations/{invitation_id}/resend")
async def resend_invitation(
    invitation_id: UUID, request: Request, kernel: Kernel = Depends(get_kernel)
):
    """Issue a fresh link (the old one stops working) and email it."""

    await kernel.lock()
    await kernel.require("people.manage")
    old = await kernel.session.get(Invitation, invitation_id)
    if old is None or old.organization_id != kernel.org_id:
        raise KernelError(404, "Invitation not found")
    if old.consumed_at is not None:
        raise KernelError(409, "This invitation was already accepted")
    await access_grants.ensure_can_grant(kernel, old.grants or [])
    settings = request.app.state.settings
    invitation, token = await issue_invitation(
        kernel.session,
        kernel.org_id,
        email=old.email,
        grants=old.grants or [],
        ttl_hours=settings.invitation_ttl_hours,
        name=old.name,
        invited_by=kernel.context.user_id,
        source=old.source,
        directory_user_id=old.directory_user_id,
    )
    invitation.send_count = old.send_count or 0
    await deliver_invitation(
        kernel.session, request.app.state.email_service, settings, invitation, token
    )
    await kernel.record("invitation.resend", invitation.id, {"email": invitation.email})
    return {**invitation_payload(invitation), "link": f"{settings.dashboard_url}/invite#{token}"}


@router.delete("/invitations/{invitation_id}")
async def revoke_invitation(invitation_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("people.manage")
    row = await kernel.session.get(Invitation, invitation_id)
    if row is None or row.organization_id != kernel.org_id:
        raise KernelError(404, "Invitation not found")
    if row.consumed_at is not None:
        raise KernelError(409, "This invitation was already accepted")
    row.revoked_at = row.revoked_at or datetime.now(UTC)
    await kernel.record("invitation.revoke", row.id, {"email": row.email})
    return invitation_payload(row)
