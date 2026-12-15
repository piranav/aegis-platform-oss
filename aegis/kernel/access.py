"""Granting access: validation, the no-escalation rule, storage, and readable summaries.

A grant on the wire is ``{"permission": "rules.edit", "scope": "team", "unit_id": "..."}``.
Stored, it is a ``RoleAssignment`` row: company -> root team, team -> that team (both
inherited by sub-teams), own -> root team with ``own=True``.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import delete, select

from aegis.kernel.models import Membership, OrganizationalUnit, RoleAssignment
from aegis.kernel.permissions import COMPANY, OWN, PERMISSIONS, TEAM, validate_scope
from aegis.kernel.types import KernelError

ADMIN = {"permission": "admin", "scope": COMPANY, "unit_id": None}


async def normalize(kernel, grants) -> list[dict]:
    """Validate grants and return them in canonical, de-duplicated form."""

    root = (await kernel.root()).id
    out, seen = [], set()
    for raw in grants or []:
        grant = dict(raw if isinstance(raw, dict) else raw.model_dump(mode="json"))
        permission, scope = grant.get("permission"), grant.get("scope")
        unit_id = grant.get("unit_id")
        if scope == TEAM:
            if not unit_id:
                raise KernelError(422, "Choose a team for team-scoped access")
            unit = await kernel.session.get(OrganizationalUnit, UUID(str(unit_id)))
            if unit is None or unit.organization_id != kernel.org_id:
                raise KernelError(404, "Team not found")
            if unit.id == root:
                scope, unit_id = COMPANY, None
            else:
                unit_id = str(unit.id)
        else:
            unit_id = None
        try:
            validate_scope(permission, scope)
        except ValueError as exc:
            raise KernelError(422, str(exc)) from exc
        key = (permission, scope, unit_id)
        if key not in seen:
            seen.add(key)
            out.append({"permission": permission, "scope": scope, "unit_id": unit_id})
    if any(g["permission"] == "admin" for g in out):
        return [dict(ADMIN)]  # admin implies everything else
    return out


async def holds(kernel, permission: str, scope: str, unit_id) -> bool:
    """Does the acting person hold ``permission`` at a scope covering ``scope``/``unit_id``?"""

    if kernel.is_admin:
        return True
    if permission == "admin":
        return False
    root = (await kernel.root()).id
    covering = {root}
    if scope == TEAM:
        covering = set(await kernel.ancestors(UUID(unit_id)))
    for grant in kernel.context.grants:
        if grant.role != permission:
            continue
        if scope == OWN:
            return True  # any scope of a permission covers granting the own version of it
        if not grant.own and grant.unit_id in covering:
            return True
    return False


async def ensure_can_grant(kernel, grants: list[dict]) -> None:
    """Admins grant anything. People managers grant only what they hold, never admin."""

    if kernel.is_admin:
        return
    await kernel.require("people.manage")
    for grant in grants:
        if not await holds(kernel, grant["permission"], grant["scope"], grant["unit_id"]):
            label = PERMISSIONS[grant["permission"]].label
            raise KernelError(403, f"You can't grant “{label}” beyond your own access")


def to_row(org_id, user_id, grant, root_id) -> RoleAssignment:
    return RoleAssignment(
        id=uuid4(),
        organization_id=org_id,
        user_id=user_id,
        role=grant["permission"],
        unit_id=UUID(grant["unit_id"]) if grant["scope"] == TEAM else root_id,
        descendants=True,
        own=grant["scope"] == OWN,
    )


def from_row(row: RoleAssignment, root_id) -> dict:
    if row.own:
        scope, unit_id = OWN, None
    elif row.unit_id == root_id:
        scope, unit_id = COMPANY, None
    else:
        scope, unit_id = TEAM, str(row.unit_id)
    return {"id": str(row.id), "permission": row.role, "scope": scope, "unit_id": unit_id}


def from_row_grant(grant, root_id) -> dict:
    """Like ``from_row`` for the kernel's in-memory ``Grant`` (no row id)."""
    if grant.own:
        scope, unit_id = OWN, None
    elif grant.unit_id == root_id:
        scope, unit_id = COMPANY, None
    else:
        scope, unit_id = TEAM, str(grant.unit_id)
    return {"permission": grant.role, "scope": scope, "unit_id": unit_id}


async def current_grants(session, org_id, user_id, root_id) -> list[dict]:
    rows = await session.scalars(
        select(RoleAssignment).where(
            RoleAssignment.organization_id == org_id, RoleAssignment.user_id == user_id
        )
    )
    return [from_row(r, root_id) for r in rows]


async def active_admins(session, org_id) -> set[UUID]:
    return set(
        await session.scalars(
            select(RoleAssignment.user_id)
            .join(
                Membership,
                (Membership.user_id == RoleAssignment.user_id)
                & (Membership.organization_id == RoleAssignment.organization_id),
            )
            .where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.role == "admin",
                Membership.active.is_(True),
            )
        )
    )


async def replace_grants(kernel, user_id, grants: list[dict]) -> list[dict]:
    """Set a person's complete access. Checks escalation for both what is added and removed."""

    root = (await kernel.root()).id
    before = await current_grants(kernel.session, kernel.org_id, user_id, root)
    key = lambda g: (g["permission"], g["scope"], g["unit_id"])  # noqa: E731
    added = [g for g in grants if key(g) not in {key(b) for b in before}]
    removed = [b for b in before if key(b) not in {key(g) for g in grants}]
    # Adding is checked against the granter's own access; removing never escalates, so any
    # people manager may revoke - except admin, which only admins can take away.
    await ensure_can_grant(kernel, added)
    if not kernel.is_admin:
        await kernel.require("people.manage")
    if any(g["permission"] == "admin" for g in removed):
        await kernel.admin()
        admins = await active_admins(kernel.session, kernel.org_id)
        if admins <= {user_id}:
            raise KernelError(409, "Keep at least one active admin")
    await kernel.session.execute(
        delete(RoleAssignment).where(
            RoleAssignment.organization_id == kernel.org_id, RoleAssignment.user_id == user_id
        )
    )
    await kernel.session.flush()
    for grant in grants:
        kernel.session.add(to_row(kernel.org_id, user_id, grant, root))
    await kernel.session.flush()
    return grants


def summary(grants: list[dict], unit_names: dict | None = None) -> str:
    """Short human description, for emails and lists: "Admin" or "Edit rules (Platform), …"."""

    if not grants:
        return "No access yet"
    if any(g["permission"] == "admin" for g in grants):
        return "Admin"
    names = unit_names or {}
    parts = []
    for g in grants:
        spec = PERMISSIONS.get(g["permission"])
        label = spec.label if spec else g["permission"]
        where = {
            COMPANY: "company-wide",
            OWN: "own items",
            TEAM: names.get(g["unit_id"], "a team"),
        }[g["scope"]]
        parts.append(f"{label} ({where})")
    return ", ".join(parts)
