"""Compiled string selectors must enforce the same terms verified by Z3."""

from uuid import uuid4

import pytest
from rdflib import Literal
from rdflib.namespace import XSD

from aegis.compiler import compile_dsl
from aegis.storage import MemoryBackend
from aegis.types import ActionContext, ClassifiedAction, DecisionVerdict
from aegis.validator import SHACLValidator


@pytest.mark.parametrize(
    "selector", ['tool_name = "delete_inventory"', 'tool_name in ["delete_inventory", "other"]']
)
async def test_compiled_string_trigger_blocks_matching_tool_only(selector):
    validator = SHACLValidator(MemoryBackend(), uuid4())
    validator._loaded = True
    validator.replace_runtime_shapes(
        compile_dsl(f'constraint "tool restriction"\n when Action\n where {selector}\n then deny')
    )
    for tool, expected in [
        ("delete_inventory", DecisionVerdict.DENY),
        ("read_inventory", DecisionVerdict.ALLOW),
    ]:
        action = ClassifiedAction(
            context=ActionContext(agent_name="test", tool_name=tool, tool_args={}),
            action_types=["aegis:DatabaseQuery"],
            risk_level="aegis:LowRisk",
            reasoning="test",
        )
        assert (await validator.validate_action(action)).decision == expected


def test_string_normalization_preserves_language_and_numeric_terms():
    validator = SHACLValidator(MemoryBackend(), uuid4())
    from rdflib import URIRef

    subject, predicate = URIRef("urn:test:subject"), URIRef("urn:test:predicate")
    terms = [
        Literal("bonjour", lang="fr"),
        Literal(1, datatype=XSD.integer),
        Literal("1.0", datatype=XSD.decimal),
    ]
    for term in terms:
        validator._runtime_shapes_graph.add((subject, predicate, term))
    validator._rebuild_shapes_graph()
    assert set(validator._shapes_graph.objects(subject, predicate)) == set(terms)
