"""Tests for DSL-first rule authoring artifacts."""

from __future__ import annotations

from uuid import UUID

import pytest

from aegis.api.rule_authoring import ConceptBinding, ConceptProposal, get_rule_authoring_metadata
from aegis.api.rules_service import create_tenant_rule
from aegis.compiler import parse_dsl
from aegis.db.models import Rule, TenantConcept
from aegis.storage.graphs import TENANT_SHAPES_GRAPH


def test_rule_authoring_metadata_is_built_from_ontology_and_compiler() -> None:
    metadata = get_rule_authoring_metadata().to_public_dict()

    class_names = {item["name"] for item in metadata["ontology_classes"]}
    property_names = {item["name"] for item in metadata["properties"]}

    assert "FinancialAction" in class_names
    assert "ShellCommandAction" in class_names
    assert "amount" in property_names
    assert "tool_name" in property_names
    assert "tool_args_text" in property_names
    assert "operation" in metadata["grammar"]["concept_proposal_kinds"]
    assert "kind described" in metadata["grammar"]["syntax"]
    assert "described" in metadata["grammar"]["concept_proposal_kinds"]
    assert "described_concept" not in property_names
    # Fuzzy conditions are drafted as described concepts, regex only for exact formats.
    assert "Default to kind described" in metadata["grammar"]["concept_note"]
    assert set(metadata["grammar"]["builtin_concepts"]) == {
        "personal data",
        "health data",
        "credentials",
    }
    first = metadata["examples"][0]["dsl"]
    assert "kind described" in first and "matches" not in first
    for example in metadata["examples"]:
        parse_dsl(example["dsl"])
    assert "supported_templates" not in metadata["grammar"]
    assert "Do not mint ontology classes" in metadata["grammar"]["tbox_note"]


def test_concept_proposal_status_is_platform_owned() -> None:
    proposal = ConceptProposal(
        label="Customer Agent",
        kind="tool",
        bindings=[{"property": "tool_name", "operator": "equals", "value": "Customer Agent"}],
        status="approved",
    )

    assert proposal.status == "pending"


@pytest.mark.asyncio
async def test_create_tenant_rule_compiles_dsl_and_replaces_tenant_shapes(memory_backend) -> None:
    session = _FakeSession()
    org_id = UUID("00000000-0000-0000-0000-000000000001")

    created = await create_tenant_rule(
        session=session,
        storage_backend=memory_backend,
        org_id=org_id,
        name="block-customer-agent-deletion",
        dsl_source=_customer_agent_dsl(),
        created_by=None,
    )

    graph = await memory_backend.load_graph(org_id, TENANT_SHAPES_GRAPH)

    assert created.rule.name == "block-customer-agent-deletion"
    assert created.rule.shape_iri.endswith("BlockCustomerAgentDeletionShape")
    assert "sh:not" in created.turtle
    assert "sh:and" in created.turtle
    assert (None, None, None) in graph


@pytest.mark.asyncio
async def test_create_tenant_rule_persists_approved_concepts(memory_backend) -> None:
    session = _ConceptSession()
    org_id = UUID("00000000-0000-0000-0000-000000000001")

    await create_tenant_rule(
        session=session,
        storage_backend=memory_backend,
        org_id=org_id,
        name="block-customer-agent-deletion",
        dsl_source=_customer_agent_dsl(),
        created_by=None,
        concept_proposals=[
            ConceptProposal(
                label="Customer Agent",
                kind="tool",
                bindings=[
                    ConceptBinding(
                        property="tool_name",
                        operator="equals",
                        value="Customer Agent",
                    )
                ],
            )
        ],
    )

    concepts = [item for item in session.added if isinstance(item, TenantConcept)]
    assert len(concepts) == 2
    assert concepts[0].label == "Customer Agent"
    assert concepts[0].status == "approved"


@pytest.mark.asyncio
async def test_described_concepts_persist_their_texts(memory_backend) -> None:
    session = _ConceptSession()
    org_id = UUID("00000000-0000-0000-0000-000000000001")
    dsl = (
        'concept "competitors"\n'
        "  kind described\n"
        '  description "Websites or products of Acme and Globex"\n'
        '  not "Our own products"\n\n'
        'policy "review-competitor-research"\n'
        "  when Action\n"
        '  where concept "competitors"\n'
        '  where concept "personal data"\n'
        "  then escalate\n"
    )

    await create_tenant_rule(
        session=session,
        storage_backend=memory_backend,
        org_id=org_id,
        name="review-competitor-research",
        dsl_source=dsl,
        created_by=None,
    )

    # Built-in concepts are not copied into the organization's vocabulary.
    (concept,) = [item for item in session.added if isinstance(item, TenantConcept)]
    assert (concept.label, concept.kind) == ("competitors", "described")
    assert concept.bindings == [
        {"description": "Websites or products of Acme and Globex", "excludes": "Our own products"}
    ]
    tenant = [{"label": concept.label, "kind": concept.kind, "bindings": concept.bindings}]
    (policy,) = parse_dsl(
        'policy "p"\n  when Action\n  where concept "competitors"\n  then deny\n',
        tenant_concepts=tenant,
    )
    assert policy.concepts["competitors"].excludes == "Our own products"


def _customer_agent_dsl() -> str:
    return (
        'concept "Customer Agent"\n'
        "  kind tool\n"
        '  match tool_name = "Customer Agent"\n\n'
        'policy "block-customer-agent-deletion"\n'
        "  when Action\n"
        '  where concept "Customer Agent"\n'
        '  where tool_args_text matches "[Dd]elete|[Dd]eletion|[Rr]emove|[Pp]urge|[Ee]rase"\n'
        "  then deny\n"
        '  reason "Customer Agent cannot perform deletion operations."'
    )


class _FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, value: object) -> None:
        self.added.append(value)

    async def scalar(self, _query):
        return None

    async def scalars(self, query):
        text = str(query).lower()
        if "tenant_concepts" in text:
            return _ScalarResult([item for item in self.added if isinstance(item, TenantConcept)])
        return _ScalarResult([item for item in self.added if isinstance(item, Rule)])

    async def flush(self) -> None:
        return None


class _ConceptSession(_FakeSession):
    async def scalar(self, _query):
        return None


class _ScalarResult:
    def __init__(self, values):
        self.values = list(values)

    def __iter__(self):
        return iter(self.values)

    def all(self):
        return self.values
