"""Issue, deliver, resend, and revoke organization invitations."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import select, update

from aegis.db.models import Organization, User
from aegis.kernel.models import AdministrativeAudit, Invitation

logger = logging.getLogger(__name__)


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def invitation_link(settings, token: str) -> str:
    return f"{settings.dashboard_url}/invite#{token}"


async def issue_invitation(
    session,
    org_id: UUID,
    *,
    email: str,
    grants: list[dict],
    ttl_hours: int,
    name: str | None = None,
    invited_by: UUID | None = None,
    source: str = "manual",
    directory_user_id: UUID | None = None,
) -> tuple[Invitation, str]:
    """Create an invitation, superseding any pending one for the same email.

    Only the hash is stored, so a resend always issues a fresh token; superseding keeps
    exactly one live link per person.
    """

    now = datetime.now(UTC)
    await session.execute(
        update(Invitation)
        .where(
            Invitation.organization_id == org_id,
            Invitation.email == email,
            Invitation.consumed_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    token = token_urlsafe(36)
    row = Invitation(
        id=uuid4(),
        organization_id=org_id,
        email=email,
        name=name,
        grants=grants,
        token_hash=token_digest(token),
        expires_at=now + timedelta(hours=ttl_hours),
        invited_by=invited_by,
        source=source,
        directory_user_id=directory_user_id,
        send_count=0,
    )
    session.add(row)
    await session.flush()
    return row, token


async def deliver_invitation(session, email_service, settings, invitation: Invitation, token):
    """Send the invitation email and record the outcome on the row. Never raises."""

    if not email_service.configured:
        invitation.delivery_error = "No email provider is configured"
        return False
    from aegis.kernel.access import summary
    from aegis.kernel.models import OrganizationalUnit

    org = await session.get(Organization, invitation.organization_id)
    names = {
        str(u.id): u.name
        for u in await session.scalars(
            select(OrganizationalUnit).where(
                OrganizationalUnit.organization_id == invitation.organization_id
            )
        )
    }
    inviter = None
    if invitation.invited_by is not None:
        inviter = await session.scalar(select(User.email).where(User.id == invitation.invited_by))
    try:
        await email_service.send_invitation(
            to=invitation.email,
            organization=org.name,
            access=summary(invitation.grants or [], names),
            link=invitation_link(settings, token),
            invited_by=inviter,
            name=invitation.name,
            expires_hours=settings.invitation_ttl_hours,
        )
    except Exception as exc:  # delivery failures are reported, not fatal
        logger.warning("Invitation email to %s failed: %s", invitation.email, exc)
        invitation.delivery_error = str(exc)[:500]
        return False
    invitation.last_sent_at = datetime.now(UTC)
    invitation.send_count = (invitation.send_count or 0) + 1
    invitation.delivery_error = None
    return True


def invitation_status(invitation: Invitation, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    if invitation.consumed_at is not None:
        return "accepted"
    if invitation.revoked_at is not None:
        return "revoked"
    if invitation.expires_at <= now:
        return "expired"
    if invitation.delivery_error:
        return "delivery_failed"
    if invitation.last_sent_at is None:
        return "not_sent"
    return "sent"


def invitation_payload(invitation: Invitation) -> dict:
    return {
        "id": str(invitation.id),
        "email": invitation.email,
        "name": invitation.name,
        "grants": invitation.grants or [],
        "admin": any(g.get("permission") == "admin" for g in invitation.grants or []),
        "source": invitation.source,
        "status": invitation_status(invitation),
        "expires_at": invitation.expires_at.isoformat(),
        "created_at": invitation.created_at.isoformat() if invitation.created_at else None,
        "last_sent_at": invitation.last_sent_at.isoformat() if invitation.last_sent_at else None,
        "send_count": invitation.send_count or 0,
        "delivery_error": invitation.delivery_error,
    }


def audit(session, org_id, action, resource_id=None, details=None, actor_id=None):
    session.add(
        AdministrativeAudit(
            organization_id=org_id,
            actor_id=actor_id,
            action=action,
            resource_id=resource_id,
            details=details or {},
        )
    )
