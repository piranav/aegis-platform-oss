"""Glue between providers, reconciliation, and invitation delivery."""

from __future__ import annotations

import csv
import io
import logging
import time
from datetime import UTC, datetime
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import text

from aegis.api.auth import AuthError, _decode_hs256_jwt, make_test_jwt
from aegis.db.session import set_current_org
from aegis.directory import google, microsoft
from aegis.directory.google import DirectoryProviderError
from aegis.directory.invites import deliver_invitation
from aegis.directory.models import DirectoryConnection
from aegis.directory.sync import DirectoryRecord, SyncResult, apply_records
from aegis.kernel.models import Invitation

logger = logging.getLogger(__name__)
STATE_AUDIENCE = "aegis-directory-connect"
STATE_TTL_SECONDS = 900


def provider_configured(settings, provider: str) -> bool:
    if provider == "google":
        return bool(settings.google_client_id and settings.google_client_secret)
    if provider == "microsoft":
        return bool(settings.microsoft_client_id and settings.microsoft_client_secret)
    return provider in {"scim", "csv"}


def redirect_uri(settings, provider: str) -> str:
    return f"{settings.dashboard_url}/directory/callback/{provider}"


async def make_state(cache, settings, *, org_id: UUID, user_id: UUID, provider: str) -> str:
    """A signed, single-use, short-lived state bound to the admin who started the connect."""

    nonce = token_urlsafe(24)
    await cache.set_json(f"directory:state:{nonce}", {"ok": True}, STATE_TTL_SECONDS)
    return make_test_jwt(
        {
            "aud": STATE_AUDIENCE,
            "org_id": str(org_id),
            "user_id": str(user_id),
            "provider": provider,
            "nonce": nonce,
            "exp": int(time.time()) + STATE_TTL_SECONDS,
        },
        settings.jwt_secret,
    )


async def consume_state(cache, settings, state: str, *, org_id, user_id, provider) -> None:
    try:
        claims = _decode_hs256_jwt(state, settings.jwt_secret)
    except AuthError as exc:
        raise DirectoryProviderError("The connection request is invalid. Start again.") from exc
    if (
        claims.get("aud") != STATE_AUDIENCE
        or claims.get("exp", 0) < time.time()
        or claims.get("provider") != provider
    ):
        raise DirectoryProviderError("The connection request expired. Start again.")
    # Binding to the signed-in admin stops someone from completing their own consent flow
    # in another administrator's session and attaching the wrong directory.
    if claims.get("org_id") != str(org_id) or claims.get("user_id") != str(user_id):
        raise DirectoryProviderError("Finish connecting with the account that started it.")
    key = f"directory:state:{claims.get('nonce')}"
    if await cache.get_json(key) is None:
        raise DirectoryProviderError("This connection link was already used. Start again.")
    await cache.delete(key)


async def pull_records(connection: DirectoryConnection, settings, cipher, transport=None):
    if connection.provider == "google":
        return await google.fetch_directory(
            cipher.decrypt(connection.credentials_encrypted),
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret,
            transport=transport,
        )
    if connection.provider == "microsoft":
        return await microsoft.fetch_directory(
            connection.external_tenant,
            client_id=settings.microsoft_client_id,
            client_secret=settings.microsoft_client_secret,
            transport=transport,
        )
    raise DirectoryProviderError(f"{connection.provider} directories are pushed, not pulled")


async def run_pull_sync(
    session, connection, settings, cipher, *, transport=None, actor_id=None
) -> SyncResult:
    """Fetch and reconcile one Google/Microsoft directory inside the caller's transaction."""

    if not provider_configured(settings, connection.provider):
        raise DirectoryProviderError(f"{connection.provider} sign-in isn't configured on Aegis")
    try:
        records = await pull_records(connection, settings, cipher, transport)
    except DirectoryProviderError as exc:
        connection.status = "error"
        connection.last_error = str(exc)
        raise
    result = await apply_records(
        session,
        connection,
        records,
        full=True,
        ttl_hours=settings.invitation_ttl_hours,
        actor_id=actor_id,
    )
    record_sync(connection, result)
    return result


def record_sync(connection, result: SyncResult) -> None:
    connection.status = "active"
    connection.last_error = None
    connection.last_sync_at = datetime.now(UTC)
    connection.last_sync_summary = dict(result.summary)


async def deliver_pending(session, email_service, settings, result: SyncResult) -> int:
    sent = 0
    for invitation, token in result.pending:
        if await deliver_invitation(session, email_service, settings, invitation, token):
            sent += 1
    if result.pending:
        result.summary["emailed"] = sent
    return sent


CSV_FIELDS = {"email", "name", "department", "title", "groups", "admin"}
TRUE = {"yes", "y", "true", "1", "admin"}


async def parse_csv(session, org_id: UUID, content: str) -> tuple[list[DirectoryRecord], list]:
    """Parse ``email,name,department,title,groups,admin`` rows. Returns records, errors.

    ``groups`` is ``;``-separated. ``admin`` (yes/no) makes that person an admin; everyone
    else gets access from the CSV directory's mapping rules, which can match department,
    title, groups, or email domain.
    """

    del session, org_id
    reader = csv.DictReader(io.StringIO(content.strip().lstrip("\ufeff")))
    if not reader.fieldnames or "email" not in {f.strip().lower() for f in reader.fieldnames}:
        raise DirectoryProviderError("The CSV needs a header row with at least an email column")
    records, errors = [], []
    for number, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        email = row.get("email", "").lower()
        if "@" not in email:
            errors.append({"row": number, "error": "Missing or invalid email"})
            continue
        admin = row.get("admin", "").lower()
        if admin and admin not in TRUE | {"no", "n", "false", "0"}:
            errors.append({"row": number, "error": "The admin column must be yes or no"})
            continue
        records.append(
            DirectoryRecord(
                external_id=email,
                email=email,
                name=row.get("name") or None,
                department=row.get("department") or None,
                title=row.get("title") or None,
                groups=[g.strip() for g in row.get("groups", "").split(";") if g.strip()],
                admin=admin in TRUE,
            )
        )
    return records, errors


async def sync_all(session_factory, settings, cipher, email_service, transport=None) -> dict:
    """Periodic job: pull every Google/Microsoft directory, then email new invitations."""

    totals = {"connections": 0, "errors": 0, "invited": 0}
    async with session_factory() as session:
        targets = list(
            (
                await session.execute(
                    text("SELECT organization_id, connection_id FROM directory_sync_connections()")
                )
            ).all()
        )
    for org_id, connection_id in targets:
        totals["connections"] += 1
        pending_ids: list[tuple[UUID, str]] = []
        try:
            async with session_factory() as session:
                async with session.begin():
                    await set_current_org(session, org_id)
                    connection = await session.get(DirectoryConnection, connection_id)
                    try:
                        result = await run_pull_sync(
                            session, connection, settings, cipher, transport=transport
                        )
                    except DirectoryProviderError:
                        totals["errors"] += 1
                        continue  # the error status commits with this transaction
                    pending_ids = [(inv.id, token) for inv, token in result.pending]
                    totals["invited"] += len(pending_ids)
            if pending_ids:
                # Email only after the invitations are committed, so every link works.
                async with session_factory() as session:
                    async with session.begin():
                        await set_current_org(session, org_id)
                        for invitation_id, token in pending_ids:
                            invitation = await session.get(Invitation, invitation_id)
                            await deliver_invitation(
                                session, email_service, settings, invitation, token
                            )
        except Exception:
            totals["errors"] += 1
            logger.exception("Directory sync failed for connection %s", connection_id)
    return totals
