"""Canonical HTTP interface to the kernel constraint registry."""

from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from rdflib import Graph
from sqlalchemy import select

from aegis.api.governance import (
    AssignmentInput,
    CompileInput,
    PublishInput,
    assign_rule,
    assignments,
    unassign_rule,
    versions,
)
from aegis.api.kernel import get_kernel
from aegis.db.models import Rule
from aegis.kernel.constraints import ConstraintArtifact, normalize
from aegis.kernel.models import (
    ConstraintPack,
    ConstraintPackAssignment,
    ConstraintPackVersion,
    GovernanceState,
    OrganizationalUnit,
)
from aegis.kernel.service import Kernel
from aegis.kernel.types import KernelError

router = APIRouter(prefix="/v1")


class ConstraintAssignmentInput(BaseModel):
    constraint_id: UUID
    unit_id: UUID | None = None
    agent_id: UUID | None = None


class PackInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    constraint_ids: list[UUID] = Field(default_factory=list, max_length=10000)


class PackAssignmentInput(BaseModel):
    pack_id: UUID
    unit_id: UUID | None = None
    agent_id: UUID | None = None


class ActivationInput(BaseModel):
    enabled: bool


class ValidationInput(PublishInput):
    constraint_id: UUID | None = None


def payload(rule):
    from aegis.api.routes import _rule_response

    return _rule_response(rule)


@router.get("/constraints")
async def list_constraints(kernel: Kernel = Depends(get_kernel)):
    visible = await kernel.visible_rule_ids()
    if visible is not None and not visible:
        raise KernelError(403, "Constraint read permission is required")
    query = select(Rule).where(Rule.organization_id == kernel.org_id, Rule.deleted_at.is_(None))
    if visible is not None:
        query = query.where(Rule.id.in_(visible))
    return [payload(row) for row in await kernel.session.scalars(query)]


@router.post("/constraints", status_code=201)
async def publish_constraint(body: PublishInput, kernel: Kernel = Depends(get_kernel)):
    return payload(
        await kernel.publish(
            body.name,
            body.dsl_source,
            enabled=body.enabled,
            scope=body.scope,
            unit_id=body.unit_id,
        )
    )


@router.post("/constraints/validate")
async def validate_constraint(body: ValidationInput, kernel: Kernel = Depends(get_kernel)):
    rule = await kernel.session.get(Rule, body.constraint_id) if body.constraint_id else None
    own = rule is not None and rule.organization_id == kernel.org_id and kernel.wrote(rule)
    turtle = await kernel.compile_rule(body.dsl_source, authorized=own)
    artifact = ConstraintArtifact(
        str(body.constraint_id or uuid4()),
        body.name,
        1,
        normalize(Graph().parse(data=turtle, format="turtle")),
        turtle,
    )
    await kernel.validate_constraint(artifact)
    return {"ok": True, "turtle": turtle, "normalized": artifact.ir, "diagnostics": []}


@router.post("/constraints/compile")
async def compile_constraint(body: CompileInput, kernel: Kernel = Depends(get_kernel)):
    return {"ok": True, "turtle": await kernel.compile_rule(body.dsl), "diagnostics": []}


@router.post("/constraints/{constraint_id}/versions", status_code=201)
async def publish_constraint_version(
    constraint_id: UUID, body: PublishInput, kernel: Kernel = Depends(get_kernel)
):
    return payload(await kernel.publish(body.name, body.dsl_source, constraint_id, body.enabled))


@router.get("/constraints/{constraint_id}/versions")
async def constraint_versions(constraint_id: UUID, kernel: Kernel = Depends(get_kernel)):
    return await versions(constraint_id, kernel)


@router.patch("/constraints/{constraint_id}/activation")
async def constraint_activation(
    constraint_id: UUID, body: ActivationInput, kernel: Kernel = Depends(get_kernel)
):
    return payload(await kernel.set_constraint_enabled(constraint_id, body.enabled))


@router.get("/constraint-assignments")
async def list_constraint_assignments(kernel: Kernel = Depends(get_kernel)):
    return [
        {"constraint_id": row["rule_id"], **{k: v for k, v in row.items() if k != "rule_id"}}
        for row in await assignments(kernel)
    ]


@router.post("/constraint-assignments", status_code=201)
async def assign_constraint(body: ConstraintAssignmentInput, kernel: Kernel = Depends(get_kernel)):
    return await assign_rule(
        AssignmentInput(rule_id=body.constraint_id, unit_id=body.unit_id, agent_id=body.agent_id),
        kernel,
    )


@router.delete("/constraint-assignments/{assignment_id}")
async def remove_constraint_assignment(assignment_id: UUID, kernel: Kernel = Depends(get_kernel)):
    return await unassign_rule(assignment_id, kernel)


@router.get("/constraint-registry/preflight")
async def preflight(kernel: Kernel = Depends(get_kernel)):
    state = await kernel.session.get(GovernanceState, kernel.org_id)
    return {**await kernel.registry_preflight(), "registry_enforced": state.registry_enforced}


@router.post("/constraint-registry/activate")
async def activate(kernel: Kernel = Depends(get_kernel)):
    return await kernel.activate_registry()


@router.get("/constraint-packs")
async def list_packs(kernel: Kernel = Depends(get_kernel)):
    if not await kernel.allowed_units("rule.read"):
        raise KernelError(403, "Constraint read permission is required")
    rows = (
        await kernel.session.execute(
            select(ConstraintPack, ConstraintPackVersion)
            .join(
                ConstraintPackVersion,
                (ConstraintPackVersion.pack_id == ConstraintPack.id)
                & (ConstraintPackVersion.organization_id == ConstraintPack.organization_id)
                & (ConstraintPackVersion.version == ConstraintPack.version),
            )
            .where(ConstraintPack.organization_id == kernel.org_id)
        )
    ).all()
    return [
        {
            "id": str(pack.id),
            "name": pack.name,
            "version": pack.version,
            "constraint_ids": version.constraint_ids,
        }
        for pack, version in rows
    ]


@router.post("/constraint-packs", status_code=201)
async def create_pack(body: PackInput, kernel: Kernel = Depends(get_kernel)):
    pack = await kernel.publish_pack(body.name, body.constraint_ids)
    return {"id": str(pack.id), "name": pack.name, "version": pack.version}


@router.post("/constraint-packs/{pack_id}/versions", status_code=201)
async def update_pack(pack_id: UUID, body: PackInput, kernel: Kernel = Depends(get_kernel)):
    pack = await kernel.publish_pack(body.name, body.constraint_ids, pack_id)
    return {"id": str(pack.id), "name": pack.name, "version": pack.version}


@router.get("/constraint-packs/{pack_id}/versions")
async def pack_versions(pack_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.admin()
    rows = await kernel.session.scalars(
        select(ConstraintPackVersion)
        .where(
            ConstraintPackVersion.organization_id == kernel.org_id,
            ConstraintPackVersion.pack_id == pack_id,
        )
        .order_by(ConstraintPackVersion.version.desc())
    )
    return [
        {"version": v.version, "constraint_ids": v.constraint_ids, "created_at": v.created_at}
        for v in rows
    ]


@router.get("/constraint-pack-assignments")
async def pack_assignments(kernel: Kernel = Depends(get_kernel)):
    await kernel.admin()
    rows = await kernel.session.scalars(
        select(ConstraintPackAssignment).where(
            ConstraintPackAssignment.organization_id == kernel.org_id
        )
    )
    return [
        {
            "id": str(a.id),
            "pack_id": str(a.pack_id),
            "mandatory": a.mandatory,
            "unit_id": str(a.unit_id) if a.unit_id else None,
            "agent_id": str(a.agent_id) if a.agent_id else None,
        }
        for a in rows
    ]


@router.post("/constraint-pack-assignments", status_code=201)
async def assign_pack(body: PackAssignmentInput, kernel: Kernel = Depends(get_kernel)):
    if (body.unit_id is None) == (body.agent_id is None):
        raise KernelError(422, "Choose exactly one unit or agent")
    await kernel.lock()
    if body.unit_id:
        await kernel.admin()
        unit = await kernel.session.get(OrganizationalUnit, body.unit_id)
        if unit is None or unit.organization_id != kernel.org_id:
            raise KernelError(404, "Unit not found")
        mandatory = True
    else:
        await kernel.agent(body.agent_id, "rule.attach")
        mandatory = kernel.is_admin
    pack = await kernel.session.get(ConstraintPack, body.pack_id)
    if pack is None or pack.organization_id != kernel.org_id:
        raise KernelError(404, "Constraint pack not found")
    existing = await kernel.session.scalar(
        select(ConstraintPackAssignment).where(
            ConstraintPackAssignment.organization_id == kernel.org_id,
            ConstraintPackAssignment.pack_id == body.pack_id,
            ConstraintPackAssignment.unit_id == body.unit_id,
            ConstraintPackAssignment.agent_id == body.agent_id,
        )
    )
    if existing:
        return {"id": str(existing.id)}
    assignment = ConstraintPackAssignment(
        id=uuid4(), organization_id=kernel.org_id, mandatory=mandatory, **body.model_dump()
    )
    kernel.session.add(assignment)
    await kernel.record("constraint_pack.assign", assignment.id, body.model_dump(mode="json"))
    return {"id": str(assignment.id)}


@router.delete("/constraint-pack-assignments/{assignment_id}")
async def unassign_pack(assignment_id: UUID, kernel: Kernel = Depends(get_kernel)):
    await kernel.lock()
    assignment = await kernel.session.get(ConstraintPackAssignment, assignment_id)
    if assignment is None or assignment.organization_id != kernel.org_id:
        raise KernelError(404, "Assignment not found")
    if assignment.mandatory or assignment.unit_id:
        await kernel.admin()
    else:
        await kernel.agent(assignment.agent_id, "rule.attach")
    await kernel.session.delete(assignment)
    await kernel.record("constraint_pack.unassign", assignment_id)
    return {"ok": True}
