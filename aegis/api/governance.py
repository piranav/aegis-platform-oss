"""IT administration and self-service onboarding through kernel services."""

from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from aegis.api.auth import hash_password, verify_password
from aegis.api.kernel import get_kernel
from aegis.api.passwords import password_error
from aegis.compiler import DSLParseError
from aegis.db.models import Agent, AuditLogCache, Organization, Rule, User
from aegis.db.session import set_current_org
from aegis.kernel import access as access_grants
from aegis.kernel.models import (
    AdministrativeAudit,
    EvaluationSnapshot,
    Invitation,
    Membership,
    OrganizationalUnit,
    RoleAssignment,
    RuleAssignment,
    RuleVersion,
)
from aegis.kernel.permissions import TEAM, catalog_payload
from aegis.kernel.service import Kernel
from aegis.kernel.types import KernelError, Resource

router = APIRouter(prefix="/v1")


def unit_payload(unit):
    return {
        "id": str(unit.id),
        "name": unit.name,
        "parent_id": str(unit.parent_id) if unit.parent_id else None,
    }


class UnitInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    parent_id: UUID


class GrantSpec(BaseModel):
    permission: str = Field(min_length=1, max_length=64)
    scope: Literal["company", "team", "own"]
    unit_id: UUID | None = None


class AccessInput(BaseModel):
    grants: list[GrantSpec] = Field(default_factory=list, max_length=100)


class AssignmentInput(BaseModel):
    rule_id: UUID
    unit_id: UUID | None = None
    agent_id: UUID | None = None
    user_id: UUID | None = None
    applies_to: Literal["all", "agents", "subscriptions"] = "all"


class InviteInput(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    grants: list[GrantSpec] = Field(min_length=1, max_length=100)
    name: str | None = Field(default=None, max_length=200)
    send_email: bool = True


class AcceptInput(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    email: str
    password: str = Field(min_length=8, max_length=256)


class CompileInput(BaseModel):
    dsl: str = Field(min_length=1, max_length=100000)


class HeldCallInput(BaseModel):
    tool_name: str = Field(min_length=1, max_length=200)
    tool_args: dict
    action_types: list[str] = Field(default_factory=list, max_length=32)


class ExtractorsInput(BaseModel):
    additions: dict


class PublishInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    dsl_source: str = Field(min_length=1, max_length=100000)
    enabled: bool = True
    # Only used when creating a rule: where it lives (decides who may edit or delete it).
    scope: Literal["company", "team", "own"] = "company"
    unit_id: UUID | None = None


class MoveAgentInput(BaseModel):
    unit_id: UUID
    owner_id: UUID


async def unit_names(kernel):
    rows = await kernel.session.scalars(
        select(OrganizationalUnit).where(OrganizationalUnit.organization_id == kernel.org_id)
    )
    return {str(u.id): u.name for u in rows}


@router.get("/org-units")
async def units(action: str = "unit.read", kernel: Kernel = Depends(get_kernel)):
    if action not in {
        "unit.read",
        "agent.create",
        "audit.read",
        "rule.create",
        "rule.attach",
        "subscription.read",
        "subscription.manage",
        "subscription.rules",
    }:
        raise KernelError(422, "Unsupported scope action")
    allowed = await kernel.allowed_units(action)
    rows = await kernel.session.scalars(
        select(OrganizationalUnit).where(
            OrganizationalUnit.organization_id == kernel.org_id, OrganizationalUnit.id.in_(allowed)
        )
    )
    return [unit_payload(u) for u in rows]


@router.post("/org-units", status_code=201)
async def create_unit(body: UnitInput, kernel: Kernel = Depends(get_kernel)):
    return unit_payload(await kernel.create_unit(body.name.strip(), body.parent_id))


@router.patch("/org-units/{unit_id}")
async def move_unit(unit_id: UUID, body: UnitInput, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("unit.manage")
    unit = await kernel.session.get(OrganizationalUnit, unit_id)
    parent = await kernel.session.get(OrganizationalUnit, body.parent_id)
    if (
        unit is None
        or parent is None
        or unit.organization_id != kernel.org_id
        or parent.organization_id != kernel.org_id
    ):
        raise KernelError(404, "Unit not found")
    if unit.parent_id is None or unit_id in await kernel.ancestors(body.parent_id):
        raise KernelError(409, "Cannot move the root or create a hierarchy cycle")
    unit.name = body.name.strip()
    unit.parent_id = parent.id
    await kernel.session.flush()
    await kernel.rebuild_closure()
    await kernel.record("unit.move", unit.id, {"parent_id": str(parent.id)})
    return unit_payload(unit)


@router.delete("/org-units/{unit_id}")
async def delete_unit(unit_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.require("unit.manage")
    unit = await kernel.session.get(OrganizationalUnit, unit_id)
    if unit is None or unit.organization_id != kernel.org_id:
        raise KernelError(404, "Unit not found")
    occupied = await kernel.session.scalar(
        select(Agent.id).where(Agent.unit_id == unit_id).limit(1)
    )
    child = await kernel.session.scalar(
        select(OrganizationalUnit.id).where(OrganizationalUnit.parent_id == unit_id).limit(1)
    )
    history = await kernel.session.scalar(
        select(EvaluationSnapshot.id).where(EvaluationSnapshot.unit_id == unit_id).limit(1)
    )
    audit_history = await kernel.session.scalar(
        select(AuditLogCache.id).where(AuditLogCache.unit_id == unit_id).limit(1)
    )
    references = any(
        [
            await kernel.session.scalar(select(model.id).where(model.unit_id == unit_id).limit(1))
            for model in (RoleAssignment, RuleAssignment, Invitation)
        ]
    )
    if unit.parent_id is None or occupied or child or references or history or audit_history:
        raise KernelError(409, "Move resources and remove assignments before deleting this unit")
    await kernel.session.delete(unit)
    await kernel.record("unit.delete", unit_id)
    return {"ok": True}


@router.get("/permissions")
async def permissions(kernel: Kernel = Depends(get_kernel)):
    return catalog_payload()


@router.get("/memberships")
async def memberships(kernel: Kernel = Depends(get_kernel)):
    # Subscription managers need the member list to invite people; only people managers see
    # what access each person has.
    try:
        await kernel.require("people.manage")
        show_access = True
    except KernelError:
        if not await kernel.can_anywhere("subscription.manage"):
            raise
        show_access = False
    root = (await kernel.root()).id
    rows = (
        await kernel.session.execute(
            select(Membership, User.email)
            .join(User, User.id == Membership.user_id)
            .where(Membership.organization_id == kernel.org_id)
        )
    ).all()
    grants = list(
        await kernel.session.scalars(
            select(RoleAssignment).where(RoleAssignment.organization_id == kernel.org_id)
        )
    )
    names = await unit_names(kernel)
    result = []
    for m, email in rows:
        mine = (
            [access_grants.from_row(g, root) for g in grants if g.user_id == m.user_id]
            if show_access
            else []
        )
        result.append(
            {
                "id": str(m.id),
                "user_id": str(m.user_id),
                "email": email,
                "active": m.active,
                "admin": any(g["permission"] == "admin" for g in mine),
                "grants": mine,
                "summary": access_grants.summary(mine, names),
            }
        )
    return result


@router.put("/people/{user_id}/access")
async def set_access(user_id: UUID, body: AccessInput, kernel: Kernel = Depends(get_kernel)):
    """Replace a person's complete access (the permission editor saves this way)."""
    await kernel.lock()
    member = await kernel.session.scalar(
        select(Membership).where(
            Membership.organization_id == kernel.org_id, Membership.user_id == user_id
        )
    )
    if member is None:
        raise KernelError(404, "Person not found")
    grants = await access_grants.normalize(kernel, body.grants)
    await access_grants.replace_grants(kernel, user_id, grants)
    # Keep the dashboard's coarse user role in step for sessions issued later.
    user = await kernel.session.get(User, user_id)
    if user is not None and user.organization_id == kernel.org_id:
        user.role = "admin" if grants == [access_grants.ADMIN] else "viewer"
    await kernel.record("access.update", user_id, {"grants": grants})
    return {"grants": grants, "summary": access_grants.summary(grants, await unit_names(kernel))}


@router.delete("/role-assignments/{assignment_id}")
async def revoke_role(assignment_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    grant = await kernel.session.get(RoleAssignment, assignment_id)
    if grant is None or grant.organization_id != kernel.org_id:
        raise KernelError(404, "Assignment not found")
    root = (await kernel.root()).id
    spec = access_grants.from_row(grant, root)
    await kernel.require("people.manage")
    if grant.role == "admin":
        await kernel.admin()  # only admins take admin away
        admins = await access_grants.active_admins(kernel.session, kernel.org_id)
        if admins <= {grant.user_id}:
            raise KernelError(409, "Keep at least one active admin")
    await kernel.session.delete(grant)
    await kernel.record("access.revoke", assignment_id, spec)
    return {"ok": True}


class MemberInput(BaseModel):
    active: bool


@router.patch("/memberships/{membership_id}")
async def update_membership(
    membership_id: UUID, body: MemberInput, kernel: Kernel = Depends(get_kernel)
):
    await kernel.lock()
    await kernel.require("people.manage")
    member = await kernel.session.get(Membership, membership_id)
    if member is None or member.organization_id != kernel.org_id:
        raise KernelError(404, "Membership not found")
    if not body.active:
        admins = await access_grants.active_admins(kernel.session, kernel.org_id)
        if member.user_id in admins:
            await kernel.admin()  # only admins suspend admins
            if admins <= {member.user_id}:
                raise KernelError(409, "Keep at least one active admin")
    member.active = body.active
    await kernel.record("membership.update", member.id, {"active": body.active})
    return {"ok": True}


@router.post("/invitations", status_code=201)
async def invite(body: InviteInput, request: Request, kernel: Kernel = Depends(get_kernel)):
    from aegis.directory.invites import deliver_invitation, invitation_payload, issue_invitation

    await kernel.lock()
    grants = await access_grants.normalize(kernel, body.grants)
    await access_grants.ensure_can_grant(kernel, grants)
    email = body.email.strip().lower()
    if "@" not in email:
        raise KernelError(422, "A valid email is required")
    settings = request.app.state.settings
    row, token = await issue_invitation(
        kernel.session,
        kernel.org_id,
        email=email,
        grants=grants,
        ttl_hours=settings.invitation_ttl_hours,
        name=body.name,
        invited_by=kernel.context.user_id,
    )
    emailed = False
    if body.send_email:
        emailed = await deliver_invitation(
            kernel.session, request.app.state.email_service, settings, row, token
        )
    await kernel.record(
        "invitation.create",
        row.id,
        {"email": email, "grants": grants, "emailed": emailed},
    )
    return {
        **invitation_payload(row),
        "token": token,
        "link": f"{settings.dashboard_url}/invite#{token}",
        "emailed": emailed,
    }


@router.get("/invitations/preview")
async def preview_invite(token: str, request: Request):
    """What the invite page shows before acceptance: organization, email, and role."""

    factory = request.app.state.session_factory
    if factory is None:
        raise HTTPException(503, "Database is required")
    digest = sha256(token.encode()).hexdigest()
    async with factory() as session:
        async with session.begin():
            org_id = await session.scalar(
                text("SELECT organization_id FROM lookup_invitation(:hash)"), {"hash": digest}
            )
            if org_id is None:
                raise HTTPException(404, "This invitation is invalid, already used, or expired")
            await set_current_org(session, org_id)
            invitation = await session.scalar(
                select(Invitation).where(Invitation.token_hash == digest)
            )
            org = await session.get(Organization, org_id)
            existing = await _account_exists(session, invitation.email)
            names = {
                str(u.id): u.name
                for u in await session.scalars(
                    select(OrganizationalUnit).where(OrganizationalUnit.organization_id == org_id)
                )
            }
    return {
        "organization": org.name,
        "email": invitation.email,
        "name": invitation.name,
        "admin": any(g.get("permission") == "admin" for g in invitation.grants or []),
        "access": access_grants.summary(invitation.grants or [], names),
        "expires_at": invitation.expires_at.isoformat(),
        "account_exists": existing,
    }


async def _account_exists(session, email):
    return bool(
        await session.scalar(text("SELECT 1 FROM lookup_dashboard_user(:email)"), {"email": email})
    )


@router.post("/invitations/accept")
async def accept_invite(body: AcceptInput, request: Request):
    from aegis.api.routes import _dashboard_session, _lookup_dashboard_user

    factory = request.app.state.session_factory
    if factory is None:
        raise HTTPException(503, "Database is required")
    digest = sha256(body.token.encode()).hexdigest()
    email = body.email.strip().lower()
    existing = await _lookup_dashboard_user(factory, email)
    if existing is not None and not verify_password(existing.password_hash, body.password):
        raise HTTPException(401, "Sign in with your existing account password")
    if existing is None and (problem := password_error(body.password, email)):
        raise HTTPException(422, problem)
    async with factory() as session:
        async with session.begin():
            org_id = await session.scalar(
                text("SELECT organization_id FROM lookup_invitation(:hash)"), {"hash": digest}
            )
            if org_id is None:
                raise HTTPException(400, "Invitation is invalid, consumed, or expired")
            await set_current_org(session, org_id)
            invitation = await session.scalar(
                select(Invitation).where(Invitation.token_hash == digest).with_for_update()
            )
            if (
                invitation is None
                or invitation.consumed_at is not None
                or invitation.revoked_at is not None
                or invitation.expires_at <= datetime.now(UTC)
                or invitation.email != email
            ):
                raise HTTPException(400, "Invitation is invalid for this email")
            org = await session.get(Organization, org_id)
            if org.status != "active":
                raise HTTPException(403, "Organization is inactive")
            user_id = existing.id if existing else uuid4()
            await session.execute(
                text("SELECT set_config('app.current_user', :user, true)"), {"user": str(user_id)}
            )
            if existing is None:
                session.add(
                    User(
                        id=user_id,
                        organization_id=org_id,
                        email=email,
                        password_hash=hash_password(body.password),
                        role="viewer",
                        email_verified_at=datetime.now(UTC),
                    )
                )
                await session.flush()
            member = await session.scalar(
                select(Membership).where(
                    Membership.user_id == user_id, Membership.organization_id == org_id
                )
            )
            if member is None:
                session.add(Membership(user_id=user_id, organization_id=org_id, active=True))
                await session.flush()
            elif not member.active:
                raise HTTPException(403, "IT must reactivate your membership")
            root = await session.scalar(
                select(OrganizationalUnit.id).where(
                    OrganizationalUnit.organization_id == org_id,
                    OrganizationalUnit.parent_id.is_(None),
                )
            )
            held = {
                (g["permission"], g["scope"], g["unit_id"])
                for g in await access_grants.current_grants(session, org_id, user_id, root)
            }
            invited = invitation.grants or []
            for grant in invited:
                # Grants were validated when invited; teams deleted since are skipped.
                if (grant["permission"], grant["scope"], grant["unit_id"]) in held:
                    continue
                if grant["scope"] == TEAM and not await session.get(
                    OrganizationalUnit, UUID(grant["unit_id"])
                ):
                    continue
                session.add(access_grants.to_row(org_id, user_id, grant, root))
            is_admin = any(g["permission"] == "admin" for g in invited)
            invitation.consumed_at = datetime.now(UTC)
            from aegis.kernel.types import IdentityContext

            await Kernel(session, IdentityContext(org_id, user_id=user_id)).record(
                "invitation.accept", invitation.id
            )
            row = SimpleNamespace(
                id=user_id,
                email=email,
                role="admin" if is_admin else "member",
                email_verified_at=datetime.now(UTC),
                organization_id=org_id,
                organization_name=org.name,
                organization_slug=org.slug,
                organization_settings=org.settings,
            )
    return _dashboard_session(request, row)


@router.post("/rules/compile")
async def compile_rule(body: CompileInput, kernel: Kernel = Depends(get_kernel)):
    try:
        turtle = await kernel.compile_rule(body.dsl)
        return {"ok": True, "turtle": turtle, "diagnostics": []}
    except DSLParseError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/rules/{rule_id}/versions", status_code=201)
async def publish_version(rule_id: UUID, body: PublishInput, kernel: Kernel = Depends(get_kernel)):
    from aegis.api.routes import _rule_response

    try:
        rule = await kernel.publish(body.name, body.dsl_source, rule_id, body.enabled)
    except DSLParseError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _rule_response(rule)


@router.get("/rules/{rule_id}/extractors")
async def rule_extractors(rule_id: UUID, kernel: Kernel = Depends(get_kernel)):
    """Where Aegis reads this rule's fields from, beyond the built-in extractors."""
    visible = await kernel.visible_rule_ids()
    if visible is not None and rule_id not in visible:
        raise KernelError(404, "Rule not found")
    version = await kernel.session.scalar(
        select(RuleVersion)
        .join(Rule, (Rule.id == RuleVersion.rule_id) & (Rule.version == RuleVersion.version))
        .where(RuleVersion.organization_id == kernel.org_id, RuleVersion.rule_id == rule_id)
    )
    if version is None:
        raise KernelError(404, "Rule not found")
    normalized = version.normalized or {}
    return {
        "extractors": normalized.get("extractors"),
        "status": normalized.get("extractor_status"),
    }


@router.post("/rules/{rule_id}/extractors/proposals")
async def propose_extractors(
    rule_id: UUID, body: HeldCallInput, kernel: Kernel = Depends(get_kernel)
):
    """Extractor additions that would read a held call's fields; nothing is stored."""
    return await kernel.propose_rule_extractors(
        rule_id, body.tool_name, body.tool_args, body.action_types
    )


@router.post("/rules/{rule_id}/extractors")
async def store_extractors(
    rule_id: UUID, body: ExtractorsInput, kernel: Kernel = Depends(get_kernel)
):
    """Store reviewed extractor additions with the rule; every rule's tests must pass."""
    return {"extractors": await kernel.store_rule_extractors(rule_id, body.additions)}


@router.delete("/rules/{rule_id}")
async def delete_rule(rule_id: UUID, kernel: Kernel = Depends(get_kernel)):
    rule = await kernel.delete_rule(rule_id)
    return {"ok": True, "id": str(rule.id)}


@router.get("/rules/{rule_id}/versions")
async def versions(rule_id: UUID, kernel: Kernel = Depends(get_kernel)):
    visible = await kernel.visible_rule_ids()
    if visible is not None and rule_id not in visible:
        raise KernelError(404, "Rule not found")
    rows = (
        await kernel.session.execute(
            select(RuleVersion, User.email)
            .outerjoin(User, User.id == RuleVersion.created_by)
            .where(RuleVersion.organization_id == kernel.org_id, RuleVersion.rule_id == rule_id)
            .order_by(RuleVersion.version.desc())
        )
    ).all()
    return [
        {
            "version": v.version,
            "dsl_source": v.dsl_source,
            "created_at": v.created_at,
            "created_by": v.created_by,
            "created_by_email": email,
        }
        for v, email in rows
    ]


@router.get("/rule-assignments")
async def assignments(kernel: Kernel = Depends(get_kernel)):
    visible = await kernel.visible_rule_ids()
    if visible is not None and not visible:
        raise KernelError(403, "Rule access is required")
    query = select(RuleAssignment).where(RuleAssignment.organization_id == kernel.org_id)
    if visible is not None:
        query = query.where(RuleAssignment.rule_id.in_(visible))
    rows = await kernel.session.scalars(query)
    return [
        {
            "id": str(a.id),
            "rule_id": str(a.rule_id),
            "unit_id": str(a.unit_id) if a.unit_id else None,
            "agent_id": str(a.agent_id) if a.agent_id else None,
            "user_id": str(a.user_id) if a.user_id else None,
            "applies_to": a.applies_to,
            "mandatory": a.mandatory,
        }
        for a in rows
    ]


async def _assignment_target(kernel, unit_id=None, agent_id=None, user_id=None):
    """The resource a rule is being applied to, and the unit used for home containment."""
    if unit_id:
        unit = await kernel.session.get(OrganizationalUnit, unit_id)
        if unit is None or unit.organization_id != kernel.org_id:
            raise KernelError(404, "Unit not found")
        return Resource(kernel.org_id, unit.id), unit.id, None
    if agent_id:
        agent = await kernel.session.scalar(
            select(Agent).where(Agent.organization_id == kernel.org_id, Agent.id == agent_id)
        )
        if agent is None:
            raise KernelError(404, "Agent not found")
        return (
            Resource(kernel.org_id, agent.unit_id, agent.id, owner_id=agent.owner_id),
            agent.unit_id,
            agent.owner_id,
        )
    member = await kernel.session.scalar(
        select(Membership).where(
            Membership.organization_id == kernel.org_id, Membership.user_id == user_id
        )
    )
    if member is None:
        raise KernelError(404, "Person not found")
    root = (await kernel.root()).id
    return Resource(kernel.org_id, root, kind="subscription"), root, None


async def _authorize_assignment(kernel, rule, applies_to, unit_id, agent_id, user_id):
    target, target_unit, target_owner = await _assignment_target(
        kernel, unit_id, agent_id, user_id
    )
    subscriptions = bool(user_id) or applies_to == "subscriptions"
    await kernel.authorize("subscription.rules" if subscriptions else "rule.attach", target)
    if rule.scope == "company" and agent_id is None:
        # Applied to a team or person, an organization-wide rule becomes mandatory there:
        # that's an admin's decision. Anyone may add one to an agent they manage.
        await kernel.require_rule_admin()
    visible = await kernel.visible_rule_ids()
    if visible is not None and rule.id not in visible:
        raise KernelError(404, "Rule not found")
    # A rule only applies inside the place it lives.
    if rule.scope == "team" and rule.unit_id not in await kernel.ancestors(target_unit):
        raise KernelError(422, "A team rule can only be applied within its team")
    if rule.scope == "own" and (agent_id is None or target_owner != rule.created_by):
        raise KernelError(422, "A personal rule can only be applied to its creator's agents")


@router.post("/rule-assignments", status_code=201)
async def assign_rule(body: AssignmentInput, kernel: Kernel = Depends(get_kernel)):
    if sum(x is not None for x in (body.unit_id, body.agent_id, body.user_id)) != 1:
        raise KernelError(422, "Choose exactly one team, agent, or person")
    if body.unit_id is None and body.applies_to != "all":
        raise KernelError(422, "Only team assignments can be narrowed")
    await kernel.lock()
    rule = await kernel.session.get(Rule, body.rule_id)
    if (
        rule is None
        or rule.organization_id != kernel.org_id
        or not rule.enabled
        or rule.deleted_at is not None
    ):
        raise KernelError(404, "Published active rule not found")
    await _authorize_assignment(
        kernel, rule, body.applies_to, body.unit_id, body.agent_id, body.user_id
    )
    existing = await kernel.session.scalar(
        select(RuleAssignment).where(
            RuleAssignment.organization_id == kernel.org_id,
            RuleAssignment.rule_id == body.rule_id,
            RuleAssignment.unit_id == body.unit_id,
            RuleAssignment.agent_id == body.agent_id,
            RuleAssignment.user_id == body.user_id,
            RuleAssignment.applies_to == body.applies_to,
        )
    )
    if existing:
        return {"id": str(existing.id)}
    assignment = RuleAssignment(
        id=uuid4(),
        organization_id=kernel.org_id,
        assigned_by=kernel.context.user_id,
        # Team-level and person-level rules can't be removed from an individual agent.
        mandatory=body.agent_id is None,
        **body.model_dump(),
    )
    kernel.session.add(assignment)
    await kernel.record("rule.assign", assignment.id, body.model_dump(mode="json"))
    return {"id": str(assignment.id)}


@router.delete("/rule-assignments/{assignment_id}")
async def unassign_rule(assignment_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    assignment = await kernel.session.get(RuleAssignment, assignment_id)
    if assignment is None or assignment.organization_id != kernel.org_id:
        raise KernelError(404, "Assignment not found")
    target, _, _ = await _assignment_target(
        kernel, assignment.unit_id, assignment.agent_id, assignment.user_id
    )
    subscriptions = bool(assignment.user_id) or assignment.applies_to == "subscriptions"
    action = "subscription.rules" if subscriptions else "rule.attach"
    await kernel.authorize(action, target)
    rule = await kernel.session.get(Rule, assignment.rule_id)
    if assignment.agent_id is None and rule is not None and rule.scope == "company":
        # A company rule applied to a team or person is mandatory for them: only an admin
        # can lift it.
        await kernel.require_rule_admin()
    await kernel.session.delete(assignment)
    await kernel.record("rule.unassign", assignment_id)
    return {"ok": True}


@router.get("/org-units/{unit_id}/policies")
async def unit_policies(unit_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.authorize("unit.read", Resource(kernel.org_id, unit_id))
    placeholder = SimpleNamespace(unit_id=unit_id, id=uuid4())
    _, policies = await kernel.resolve_policies(placeholder)
    return {"policies": policies}


@router.get("/agents/{agent_id}/effective-access")
async def access(agent_id: UUID, kernel: Kernel = Depends(get_kernel)):
    agent = await kernel.agent(agent_id)
    return await kernel.effective_access(Resource(kernel.org_id, agent.unit_id, agent.id))


@router.get("/agents/{agent_id}/policies")
async def agent_policies(agent_id: UUID, kernel: Kernel = Depends(get_kernel)):
    agent = await kernel.agent(agent_id)
    _, policies = await kernel.resolve_policies(agent)
    return {
        "unit_id": str(agent.unit_id),
        "owner_id": str(agent.owner_id),
        "revision": kernel.context.revision,
        "policies": policies,
    }


@router.patch("/agents/{agent_id}/placement")
async def move_agent(agent_id: UUID, body: MoveAgentInput, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.admin()
    agent = await kernel.agent(agent_id, "agent.configure")
    await kernel.authorize("agent.create", Resource(kernel.org_id, body.unit_id))
    member = await kernel.session.scalar(
        select(Membership).where(
            Membership.organization_id == kernel.org_id,
            Membership.user_id == body.owner_id,
            Membership.active.is_(True),
        )
    )
    if member is None:
        raise KernelError(404, "Active owner membership not found")
    agent.unit_id = body.unit_id
    agent.owner_id = body.owner_id
    await kernel.record("agent.move", agent.id, body.model_dump(mode="json"))
    return {"ok": True}


@router.get("/administration/audit")
async def administration_audit(kernel: Kernel = Depends(get_kernel)):
    await kernel.admin()
    rows = await kernel.session.scalars(
        select(AdministrativeAudit)
        .where(AdministrativeAudit.organization_id == kernel.org_id)
        .order_by(AdministrativeAudit.created_at.desc())
        .limit(100)
    )
    return [
        {
            "id": str(r.id),
            "actor_id": str(r.actor_id),
            "action": r.action,
            "resource_id": str(r.resource_id) if r.resource_id else None,
            "details": r.details,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.get("/auth/organizations")
async def organizations(kernel: Kernel = Depends(get_kernel)):
    if kernel.context.user_id is None:
        raise KernelError(403, "Human identity is required")
    rows = await kernel.session.execute(
        text("SELECT * FROM lookup_user_organizations(:user)"), {"user": kernel.context.user_id}
    )
    return [dict(row) for row in rows.mappings()]


class OrganizationInput(BaseModel):
    organization_id: UUID


@router.post("/auth/organization")
async def switch_organization(
    body: OrganizationInput, request: Request, kernel: Kernel = Depends(get_kernel)
):
    from aegis.api.principal import Principal
    from aegis.api.routes import _dashboard_session, _lookup_dashboard_user

    if kernel.context.user_id is None:
        raise KernelError(403, "Human identity is required")
    user = await _lookup_dashboard_user(
        request.app.state.session_factory, request.state.principal.subject
    )
    async with request.app.state.session_factory() as session:
        async with session.begin():
            await set_current_org(session, body.organization_id)
            fresh = await Kernel.identify(
                session,
                Principal(
                    organization_id=body.organization_id,
                    kind="jwt",
                    user_id=kernel.context.user_id,
                    session_version=2,
                ),
            )
            org = await session.get(Organization, body.organization_id)
            role = "admin" if fresh.is_admin else "member"
            row = SimpleNamespace(
                id=user.id,
                email=user.email,
                role=role,
                email_verified_at=user.email_verified_at,
                organization_id=org.id,
                organization_name=org.name,
                organization_slug=org.slug,
                organization_settings=org.settings,
            )
    return _dashboard_session(request, row)


@router.get("/rule-catalog")
async def catalog(kernel: Kernel = Depends(get_kernel)):
    from aegis.kernel.catalog import RULE_CATALOG

    if not await kernel.can_anywhere("rule.read"):
        raise KernelError(403, "Rule access is required")
    return [
        {"key": key, "name": preset["name"], "summary": preset["summary"]}
        for key, preset in RULE_CATALOG.items()
    ]


@router.post("/rule-catalog/{preset_key}/publish", status_code=201)
async def publish_preset(preset_key: str, kernel: Kernel = Depends(get_kernel)):
    from aegis.api.routes import _rule_response
    from aegis.kernel.catalog import RULE_CATALOG

    await kernel.lock()
    await kernel.require_rule_admin()  # presets are organization-wide rules
    preset = RULE_CATALOG.get(preset_key)
    if preset is None:
        raise KernelError(404, "Rule preset not found")
    existing = await kernel.session.scalar(
        select(Rule).where(Rule.organization_id == kernel.org_id, Rule.name == preset["name"])
    )
    if existing is not None:
        if existing.dsl_source != preset["source"]:
            raise KernelError(409, "A different custom rule already uses this preset name")
        if not existing.enabled:
            existing = await kernel.publish(
                existing.name, existing.dsl_source, existing.id, enabled=True
            )
        return _rule_response(existing)
    return _rule_response(await kernel.publish(preset["name"], preset["source"], apply=False))


class BatchAssignmentInput(BaseModel):
    unit_id: UUID
    rule_ids: list[UUID] = Field(default_factory=list, max_length=100)
    preset_keys: list[str] = Field(default_factory=list, max_length=20)


@router.post("/rule-assignments/batch", status_code=201)
async def assign_batch(body: BatchAssignmentInput, kernel: Kernel = Depends(get_kernel)):
    from aegis.kernel.catalog import RULE_CATALOG

    await kernel.lock()
    unit = await kernel.session.get(OrganizationalUnit, body.unit_id)
    if unit is None or unit.organization_id != kernel.org_id:
        raise KernelError(404, "Unit not found")
    await kernel.authorize("rule.attach", Resource(kernel.org_id, unit.id))
    for rule_id in body.rule_ids:
        rule = await kernel.session.get(Rule, rule_id)
        if rule is None or rule.organization_id != kernel.org_id or not rule.enabled:
            raise KernelError(422, "Choose active published rules")
    if any(key not in RULE_CATALOG for key in body.preset_keys):
        raise KernelError(422, "Unknown rule preset")
    chosen = set(body.rule_ids)
    for key in body.preset_keys:
        published = await publish_preset(key, kernel)
        chosen.add(published.id)
    ids = []
    for rule_id in chosen:
        assigned = await assign_rule(AssignmentInput(rule_id=rule_id, unit_id=unit.id), kernel)
        ids.append(assigned["id"])
    return {"assignment_ids": ids}


class ITContactInput(BaseModel):
    email: str = Field(default="", max_length=254, pattern=r"^$|^[^\s@]+@[^\s@]+\.[^\s@]+$")


@router.get("/organization/permissions")
async def organization_permissions(kernel: Kernel = Depends(get_kernel)):
    """What the signed-in person can do, for showing and hiding parts of the dashboard."""
    root = (await kernel.root()).id
    mine = [access_grants.from_row_grant(g, root) for g in kernel.context.grants]
    scopes: dict[str, list[str]] = {}
    for grant in mine:
        scopes.setdefault(grant["permission"], [])
        if grant["scope"] not in scopes[grant["permission"]]:
            scopes[grant["permission"]].append(grant["scope"])

    async def anywhere(action):
        return await kernel.can_anywhere(action)

    return {
        "is_admin": kernel.is_admin,
        "grants": mine,
        "scopes": scopes,
        "can_administer": kernel.is_admin,
        "can_manage_people": kernel.is_admin or "company" in scopes.get("people.manage", []),
        "can_manage_teams": kernel.is_admin or "company" in scopes.get("teams.manage", []),
        "can_view_rules": await anywhere("rule.read"),
        "can_create_rules": await anywhere("rule.create"),
        "can_publish_rules": await anywhere("rule.create") or await anywhere("rule.edit"),
        # The Assistant drafts rules, so rule authors can use it.
        "can_use_assistant": await kernel.can_author_rules(),
        "can_assign_rules": await anywhere("rule.attach"),
        "can_read_activity": await anywhere("audit.read"),
        "can_read_sessions": await anywhere("sessions.read"),
        "can_read_inventory": await anywhere("inventory.read"),
        "can_create_agents": await anywhere("agent.create"),
        "can_read_agents": await anywhere("agent.read"),
        "can_view_subscriptions": await anywhere("subscription.read"),
        "can_manage_subscriptions": await anywhere("subscription.manage"),
    }


@router.get("/organization/it-contact")
async def it_contact(kernel: Kernel = Depends(get_kernel)):
    org = await kernel.session.get(Organization, kernel.org_id)
    return {"email": (org.settings or {}).get("it_contact_email", "")}


@router.put("/organization/it-contact")
async def save_it_contact(body: ITContactInput, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    await kernel.admin()
    org = await kernel.session.get(Organization, kernel.org_id)
    org.settings = {**(org.settings or {}), "it_contact_email": body.email.strip()}
    await kernel.record("organization.it_contact", org.id, {"email": body.email.strip()})
    return {"email": body.email.strip()}
