"""Provider-independent directory reconciliation.

Every provider produces ``DirectoryRecord`` values. ``apply_records`` upserts them, maps each
person to a set of permissions, invites people who aren't members yet (when auto-invite is on), and
suspends memberships of people the directory has suspended or removed (when deprovisioning is
on). Owners and IT administrators are never suspended automatically.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update

from aegis.db.models import User
from aegis.directory.invites import audit, issue_invitation
from aegis.directory.models import DirectoryConnection, DirectoryUser
from aegis.kernel.models import Invitation, Membership, OrganizationalUnit, RoleAssignment

MAPPING_FIELDS = ("group", "org_unit", "department", "email_domain", "title")
PROTECTED_ROLES = {"admin"}


@dataclass
class DirectoryRecord:
    external_id: str
    email: str
    name: str | None = None
    active: bool = True
    department: str | None = None
    title: str | None = None
    org_unit_path: str | None = None
    groups: list[str] = field(default_factory=list)
    # Explicit per-person access from a CSV "admin" column; overrides mapping rules.
    admin: bool = False


@dataclass
class SyncResult:
    summary: dict[str, int] = field(default_factory=dict)
    # (invitation, plaintext token) pairs to email once the transaction commits.
    pending: list[tuple[Invitation, str]] = field(default_factory=list)

    def bump(self, key: str, by: int = 1) -> None:
        self.summary[key] = self.summary.get(key, 0) + by


# Unless IT chooses otherwise, people synced from a directory can read the company's rules.
DEFAULT_ACCESS = {"grants": [{"permission": "rules.view", "scope": "company", "unit_id": None}]}
ADMIN_ACCESS = {"grants": [{"permission": "admin", "scope": "company", "unit_id": None}]}


def default_settings(root_id: UUID | None = None) -> dict:
    del root_id
    return {
        "auto_invite": False,
        "deprovision": False,
        "default_access": DEFAULT_ACCESS,
        "rules": [],
    }


def resolve_mapping(settings: dict, person: DirectoryUser, root_id: UUID | None = None):
    """Return the grants a person should be invited with, or ``None`` to not invite them.

    An explicit per-person admin flag (CSV) wins; then the first matching rule; then the
    default access.
    """

    del root_id
    if person.role_override == "admin":
        return ADMIN_ACCESS["grants"]
    for rule in settings.get("rules") or []:
        if _matches(rule, person):
            return (rule.get("access") or {}).get("grants") or None
    default = settings.get("default_access")
    return (default or {}).get("grants") or None


def grants_valid(grants, valid_units) -> bool:
    """Team grants must point at teams that still exist."""
    return all(
        g["scope"] != "team" or UUID(str(g["unit_id"])) in valid_units for g in grants or []
    )


def _matches(rule: dict, person: DirectoryUser) -> bool:
    value = str(rule.get("value", "")).strip().lower()
    if not value:
        return False
    kind = rule.get("field")
    if kind == "group":
        return value in {g.lower() for g in person.groups or []}
    if kind == "org_unit":
        path = (person.org_unit_path or "").lower().rstrip("/")
        target = value.rstrip("/")
        return path == target or path.startswith(target + "/")
    if kind == "department":
        return (person.department or "").strip().lower() == value
    if kind == "title":
        return (person.title or "").strip().lower() == value
    if kind == "email_domain":
        return person.email.lower().endswith("@" + value.lstrip("@"))
    return False


async def org_root(session, org_id: UUID) -> UUID:
    return await session.scalar(
        select(OrganizationalUnit.id).where(
            OrganizationalUnit.organization_id == org_id,
            OrganizationalUnit.parent_id.is_(None),
        )
    )


async def apply_records(
    session,
    connection: DirectoryConnection,
    records: list[DirectoryRecord],
    *,
    full: bool,
    ttl_hours: int,
    actor_id: UUID | None = None,
) -> SyncResult:
    """Reconcile records into ``directory_users`` and act on memberships and invitations.

    ``full`` means the records are the complete directory, so anyone missing is removed.
    SCIM and CSV send partial updates and pass ``full=False``.
    """

    org_id = connection.organization_id
    now = datetime.now(UTC)
    result = SyncResult()
    existing = {
        row.external_id: row
        for row in await session.scalars(
            select(DirectoryUser).where(DirectoryUser.connection_id == connection.id)
        )
    }
    touched: list[DirectoryUser] = []
    seen: set[str] = set()
    for record in records:
        email = record.email.strip().lower()
        if "@" not in email or record.external_id in seen:
            result.bump("skipped")
            continue
        seen.add(record.external_id)
        row = existing.get(record.external_id)
        status = "active" if record.active else "suspended"
        if row is None:
            row = DirectoryUser(
                organization_id=org_id,
                connection_id=connection.id,
                external_id=record.external_id,
                email=email,
            )
            session.add(row)
            result.bump("added")
        elif row.status != status or row.email != email:
            result.bump("updated")
        row.email = email
        row.name = record.name
        row.status = status
        row.department = record.department
        row.title = record.title
        row.org_unit_path = record.org_unit_path
        row.groups = list(record.groups)
        row.role_override = "admin" if record.admin else None
        row.unit_override = None
        row.last_seen_at = now
        touched.append(row)
    if full:
        for external_id, row in existing.items():
            if external_id not in seen and row.status != "removed":
                row.status = "removed"
                touched.append(row)
                result.bump("removed")
    await session.flush()
    await reconcile(session, connection, touched, result, ttl_hours=ttl_hours, actor_id=actor_id)
    result.summary["total"] = len(seen)
    return result


async def reconcile(
    session,
    connection: DirectoryConnection,
    people: list[DirectoryUser],
    result: SyncResult,
    *,
    ttl_hours: int,
    actor_id: UUID | None = None,
) -> None:
    """Link people to accounts, then invite or deprovision according to settings."""

    org_id = connection.organization_id
    settings = connection.settings or {}
    emails = {p.email for p in people}
    if not emails:
        return
    members = {
        email: (user_id, membership)
        for user_id, email, membership in (
            await session.execute(
                select(User.id, User.email, Membership)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.organization_id == org_id, User.email.in_(emails))
            )
        ).all()
    }
    pending = set(
        await session.scalars(
            select(Invitation.email).where(
                Invitation.organization_id == org_id,
                Invitation.email.in_(emails),
                Invitation.consumed_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > datetime.now(UTC),
            )
        )
    )
    protected = set(
        await session.scalars(
            select(RoleAssignment.user_id).where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.role.in_(PROTECTED_ROLES),
            )
        )
    )
    valid_units = set(
        await session.scalars(
            select(OrganizationalUnit.id).where(OrganizationalUnit.organization_id == org_id)
        )
    )
    for person in people:
        member = members.get(person.email)
        person.user_id = member[0] if member else None
        if person.status == "active":
            if member and member[1].active:
                continue
            if member and not member[1].active:
                # Someone IT suspended stays suspended until IT reactivates them.
                result.bump("suspended_members")
                continue
            if not settings.get("auto_invite") or person.email in pending:
                continue
            grants = resolve_mapping(settings, person)
            if not grants or not grants_valid(grants, valid_units):
                result.bump("unmapped")
                continue
            invitation, token = await issue_invitation(
                session,
                org_id,
                email=person.email,
                grants=grants,
                ttl_hours=ttl_hours,
                name=person.name,
                invited_by=actor_id,
                source=connection.provider,
                directory_user_id=person.id,
            )
            pending.add(person.email)
            result.pending.append((invitation, token))
            result.bump("invited")
            continue
        # Suspended or removed in the directory.
        revoked = await session.execute(
            update(Invitation)
            .where(
                Invitation.organization_id == org_id,
                Invitation.email == person.email,
                Invitation.consumed_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(UTC))
        )
        if revoked.rowcount:
            result.bump("invitations_revoked", revoked.rowcount)
        if not settings.get("deprovision") or not member or not member[1].active:
            continue
        if member[0] in protected:
            result.bump("protected")
            continue
        member[1].active = False
        result.bump("deactivated")
        audit(
            session,
            org_id,
            "membership.deprovisioned",
            member[1].id,
            {"email": person.email, "provider": connection.provider, "reason": person.status},
            actor_id,
        )
    await session.flush()


async def invite_people(
    session,
    connection: DirectoryConnection,
    people: list[DirectoryUser],
    *,
    ttl_hours: int,
    actor_id: UUID | None,
    grants: list[dict] | None = None,
) -> SyncResult:
    """Invite selected directory people now, with explicit grants or the mapping."""

    org_id = connection.organization_id
    result = SyncResult()
    for person in people:
        if person.status != "active":
            result.bump("inactive")
            continue
        member = await session.scalar(
            select(Membership)
            .join(User, User.id == Membership.user_id)
            .where(Membership.organization_id == org_id, User.email == person.email)
        )
        if member is not None:
            result.bump("already_members")
            continue
        chosen = grants or resolve_mapping(connection.settings or {}, person)
        if not chosen:
            result.bump("unmapped")
            continue
        invitation, token = await issue_invitation(
            session,
            org_id,
            email=person.email,
            grants=chosen,
            ttl_hours=ttl_hours,
            name=person.name,
            invited_by=actor_id,
            source=connection.provider,
            directory_user_id=person.id,
        )
        result.pending.append((invitation, token))
        result.bump("invited")
    return result
