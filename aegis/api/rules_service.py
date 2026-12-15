"""Shared tenant rule creation service."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from rdflib import Graph
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.api.rule_authoring import ConceptProposal
from aegis.compiler import ConceptAST, DSLParseError, compile_dsl, concepts_from_dsl, parse_dsl
from aegis.db.models import Rule, TenantConcept
from aegis.namespaces import resolve_prefixed_iri
from aegis.storage.graphs import TENANT_SHAPES_GRAPH
from aegis.storage.protocol import StorageBackend


def apply_rule_metadata(
    rule: Rule,
    *,
    description: str | None,
    category: str | None,
    examples: list | None,
) -> None:
    """Attach the plain-language description people see for a tenant rule."""
    from aegis.rule_catalog import GROUP_KEYS

    rule.description = (description or "").strip() or None
    rule.category = category if category in GROUP_KEYS else "custom"
    rule.examples = [
        example.model_dump() if hasattr(example, "model_dump") else dict(example)
        for example in examples or []
    ]


@dataclass(frozen=True)
class CreatedRule:
    rule: Rule
    turtle: str


async def create_tenant_rule(
    *,
    session: AsyncSession,
    storage_backend: StorageBackend,
    org_id: UUID,
    name: str,
    dsl_source: str,
    created_by: UUID | None,
    enabled: bool = True,
    concept_proposals: list[ConceptProposal | dict] | None = None,
    scope: str | None = None,
    unit_id: UUID | None = None,
    examples: list | None = None,
) -> CreatedRule:
    """Compile, persist, and hot-load a tenant SHACL rule. Without a ``scope`` it lives in
    the widest place its author may create rules."""

    if isinstance(session, AsyncSession):
        from types import SimpleNamespace

        from aegis.kernel.service import Kernel

        kernel = await Kernel.identify(
            session,
            SimpleNamespace(
                organization_id=org_id, kind="jwt", user_id=created_by, session_version=2
            ),
        )
        if scope is None:
            scope, unit_id = await kernel.default_rule_home()
        rule = await kernel.publish(
            name, dsl_source, enabled=enabled, scope=scope, unit_id=unit_id, examples=examples
        )
        return CreatedRule(
            rule=rule, turtle=(await kernel.compile_rule(dsl_source, rule.id, rule.version))
        )
    tenant_concepts = await _tenant_concept_payloads(session, org_id)
    policies = parse_dsl(dsl_source, tenant_concepts=tenant_concepts)
    if len(policies) != 1:
        raise DSLParseError("Rule creation accepts exactly one policy")
    policy = policies[0]
    turtle = compile_dsl(dsl_source, tenant_concepts=tenant_concepts)
    derived_shape_iri = str(resolve_prefixed_iri(policy.shape_name))

    rule = Rule(
        organization_id=org_id,
        name=name.strip() or "Aegis chat rule",
        dsl_source=dsl_source.strip(),
        shape_iri=derived_shape_iri,
        enabled=enabled,
        created_by=created_by,
    )
    session.add(rule)
    await session.flush()
    dsl_concepts = [_concept_payload(concept) for concept in concepts_from_dsl(dsl_source)]
    await _persist_approved_concepts(
        session,
        org_id=org_id,
        created_by=created_by,
        concept_proposals=[*dsl_concepts, *(concept_proposals or [])],
    )

    await storage_backend.provision_tenant(org_id)
    await rebuild_tenant_shapes_graph(session, storage_backend, org_id)
    return CreatedRule(rule=rule, turtle=turtle)


async def replace_tenant_rule(
    *,
    session: AsyncSession,
    storage_backend: StorageBackend,
    org_id: UUID,
    rule_id: UUID,
    name: str,
    dsl_source: str,
    updated_by: UUID | None,
    concept_proposals: list[ConceptProposal | dict] | None = None,
    examples: list | None = None,
) -> CreatedRule:
    """Replace an existing tenant rule with a newly compiled DSL policy."""

    if isinstance(session, AsyncSession):
        from types import SimpleNamespace

        from aegis.kernel.service import Kernel

        kernel = await Kernel.identify(
            session,
            SimpleNamespace(
                organization_id=org_id, kind="jwt", user_id=updated_by, session_version=2
            ),
        )
        # A new version keeps the rule on or off as it is; editing content doesn't toggle it.
        current = await session.get(Rule, rule_id)
        rule = await kernel.publish(
            name,
            dsl_source,
            rule_id=rule_id,
            enabled=current.enabled if current else True,
            examples=examples,
        )
        return CreatedRule(
            rule=rule, turtle=(await kernel.compile_rule(dsl_source, rule.id, rule.version))
        )
    rule = await session.scalar(
        select(Rule).where(
            Rule.organization_id == org_id,
            Rule.id == rule_id,
        )
    )
    if rule is None:
        raise DSLParseError("Rule replacement target no longer exists")

    tenant_concepts = await _tenant_concept_payloads(session, org_id)
    policies = parse_dsl(dsl_source, tenant_concepts=tenant_concepts)
    if len(policies) != 1:
        raise DSLParseError("Rule replacement accepts exactly one policy")
    policy = policies[0]
    turtle = compile_dsl(dsl_source, tenant_concepts=tenant_concepts)

    rule.name = name.strip() or rule.name
    rule.dsl_source = dsl_source.strip()
    rule.shape_iri = str(resolve_prefixed_iri(policy.shape_name))
    rule.version += 1
    if updated_by is not None and rule.created_by is None:
        rule.created_by = updated_by
    await session.flush()

    dsl_concepts = [_concept_payload(concept) for concept in concepts_from_dsl(dsl_source)]
    await _persist_approved_concepts(
        session,
        org_id=org_id,
        created_by=updated_by,
        concept_proposals=[*dsl_concepts, *(concept_proposals or [])],
    )

    await storage_backend.provision_tenant(org_id)
    await rebuild_tenant_shapes_graph(session, storage_backend, org_id)
    return CreatedRule(rule=rule, turtle=turtle)


async def cleanup_invalid_tenant_rules(
    session: AsyncSession,
    storage_backend: StorageBackend,
    org_id: UUID,
) -> int:
    """Delete non-DSL or invalid tenant rules and rebuild tenant shapes."""

    rules = list(await session.scalars(select(Rule).where(Rule.organization_id == org_id)))
    invalid_ids = []
    tenant_concepts = await _tenant_concept_payloads(session, org_id)
    for rule in rules:
        try:
            parse_dsl(rule.dsl_source, tenant_concepts=tenant_concepts)
            compile_dsl(rule.dsl_source, tenant_concepts=tenant_concepts)
        except Exception:
            invalid_ids.append(rule.id)
    if invalid_ids:
        await session.execute(
            delete(Rule).where(
                Rule.organization_id == org_id,
                Rule.id.in_(invalid_ids),
            )
        )
        await session.flush()
    await rebuild_tenant_shapes_graph(session, storage_backend, org_id)
    return len(invalid_ids)


async def rebuild_tenant_shapes_graph(
    session: AsyncSession,
    storage_backend: StorageBackend,
    org_id: UUID,
) -> None:
    tenant_concepts = await _tenant_concept_payloads(session, org_id)
    result = await session.scalars(
        select(Rule).where(
            Rule.organization_id == org_id,
            Rule.enabled.is_(True),
        )
    )
    graph = Graph()
    for rule in result:
        turtle = compile_dsl(rule.dsl_source, tenant_concepts=tenant_concepts)
        graph.parse(data=turtle, format="turtle")
    await storage_backend.provision_tenant(org_id)
    await storage_backend.replace_graph(org_id, TENANT_SHAPES_GRAPH, list(graph))


async def _persist_approved_concepts(
    session: AsyncSession,
    *,
    org_id: UUID,
    created_by: UUID | None,
    concept_proposals: list[ConceptProposal | dict],
) -> None:
    for raw in concept_proposals:
        concept = raw if isinstance(raw, ConceptProposal) else ConceptProposal.model_validate(raw)
        existing = await session.scalar(
            select(TenantConcept).where(
                TenantConcept.organization_id == org_id,
                TenantConcept.label == concept.label,
                TenantConcept.kind == concept.kind,
            )
        )
        payload = {
            "bindings": concept.stored_bindings(),
            "aliases": list(concept.aliases),
            "positive_examples": list(concept.positive_examples),
            "negative_examples": list(concept.negative_examples),
            "source_prompt": concept.source_prompt,
            "status": "approved",
        }
        if existing is not None:
            for key, value in payload.items():
                setattr(existing, key, value)
            existing.version += 1
            continue
        session.add(
            TenantConcept(
                organization_id=org_id,
                label=concept.label,
                kind=concept.kind,
                created_by=created_by,
                **payload,
            )
        )
    if concept_proposals:
        await session.flush()


async def _tenant_concept_payloads(session: AsyncSession, org_id: UUID) -> list[dict]:
    result = await session.scalars(
        select(TenantConcept).where(
            TenantConcept.organization_id == org_id,
            TenantConcept.status == "approved",
        )
    )
    concepts = result.all() if hasattr(result, "all") else list(result)
    return [
        {
            "label": concept.label,
            "kind": concept.kind,
            "bindings": concept.bindings or [],
            "aliases": concept.aliases or [],
        }
        for concept in concepts
    ]


def _concept_payload(concept: ConceptAST) -> dict:
    if concept.kind == "described":
        return {
            "label": concept.label,
            "kind": concept.kind,
            "description": concept.description,
            "excludes": concept.excludes,
            "aliases": list(concept.aliases),
            "status": "approved",
        }
    return {
        "label": concept.label,
        "kind": concept.kind,
        "bindings": [
            {
                "property": clause.prop,
                "operator": "equals" if clause.op == "=" else clause.op,
                "value": clause.value,
            }
            for clause in concept.matches
        ],
        "aliases": list(concept.aliases),
        "positive_examples": [],
        "negative_examples": [],
        "status": "approved",
    }
