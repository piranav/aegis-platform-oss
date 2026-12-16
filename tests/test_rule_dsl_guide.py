"""Keep the examples in the public rule-writing guide executable."""

import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from rdflib import Graph

from aegis.compiler import parse_dsl
from aegis.kernel.constraints import (
    ConstraintArtifact,
    builtin_artifacts,
    check_registry,
    normalize,
)
from aegis.kernel.policy import compile_artifact
from aegis.types import DecisionVerdict
from tests.conftest import classified_factory

GUIDE = (Path(__file__).resolve().parents[1] / "docs" / "RULE_DSL.md").read_text()
EXAMPLES = re.findall(r"^```aegis\n(.*?)\n```$", GUIDE, re.M | re.S)


def test_examples_publish_together():
    active = builtin_artifacts()
    for source in EXAMPLES:
        identity = uuid4()
        turtle = compile_artifact(source, identity, 1)
        graph = Graph().parse(data=turtle, format="turtle")
        artifact = ConstraintArtifact(
            str(identity), parse_dsl(source)[0].name, 1, normalize(graph), turtle
        )
        check_registry(artifact, active)
        active.append(artifact)


def test_guide_validation_request():
    payload = json.loads(GUIDE.split("```json\n")[1].split("\n```")[0])
    assert payload["dsl_source"] == EXAMPLES[0]
    assert payload["name"] == parse_dsl(EXAMPLES[0])[0].name


@pytest.mark.parametrize(
    "tool,expected",
    [
        ("delete_inventory", DecisionVerdict.DENY),
        ("read_inventory", DecisionVerdict.ALLOW),
        ("inventory", DecisionVerdict.ALLOW),
    ],
)
async def test_first_rule(validator, tool, expected):
    validator.replace_runtime_shapes(compile_artifact(EXAMPLES[0], uuid4(), 1))
    call = classified_factory(
        tool_name=tool,
        tool_args={"delete": True},
        action_types=["aegis:Action"],
        user_id="tester",
        risk_level="aegis:LowRisk",
    )
    assert (await validator.validate_action(call)).decision == expected
