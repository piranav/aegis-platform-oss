"""Semantic compatibility and conservative selection regression tests."""

from uuid import uuid4

import pytest
import z3
from pyshacl import validate
from rdflib import Graph, Literal
from rdflib.namespace import RDF, XSD

from aegis.compiler import compile_dsl
from aegis.kernel.constraints import (
    ConstraintArtifact,
    ConstraintVerificationError,
    FormulaContext,
    builtin_artifacts,
    check_registry,
    normalize,
    selector_metadata,
    vocabulary,
)
from aegis.kernel.selection import select_manifest
from aegis.namespaces import AEGIS


def artifact(source, name="candidate", identity=None):
    turtle = compile_dsl(source)
    return ConstraintArtifact(
        identity or str(uuid4()),
        name,
        1,
        normalize(Graph().parse(data=turtle, format="turtle")),
        turtle,
    )


def financial(amount=1000, effect="deny", name="candidate"):
    return artifact(
        f'constraint "{name}"\n  when FinancialAction\n  where amount > {amount}\n  then {effect}',
        name,
    )


def test_opposite_effect_overlap_is_reported_with_request_witness():
    old = financial(name="XYZ")
    new = financial(effect="escalate", name="XYZ-star-1")
    [overlap] = check_registry(new, [old])
    assert overlap["existing"]["name"] == "XYZ"
    assert (overlap["proposed_effect"], overlap["existing_effect"]) == ("escalate", "deny")
    # Deny takes precedence at evaluation time, so the overlap has one outcome.
    assert overlap["outcome"] == "deny"
    assert overlap["witness"]["properties"][str(AEGIS.involvesAmount)]


def test_renamed_equivalent_constraint_is_rejected():
    with pytest.raises(ConstraintVerificationError) as error:
        check_registry(financial(name="copy"), [financial(name="original")])
    assert error.value.diagnostic["code"] == "equivalent_constraint"


def test_replacement_excludes_own_identity():
    old = financial()
    new = financial(effect="escalate")
    new = ConstraintArtifact(old.id, new.name, 2, new.ir, new.turtle)
    check_registry(new, [old])


def test_compatible_overlapping_restrictions_are_allowed():
    check_registry(financial(2000), [financial(1000)])


def test_disjoint_property_guards_allow_different_effects():
    old = artifact('constraint "A"\n when Action\n where tool_name = "database"\n then deny')
    new = artifact('constraint "B"\n when Action\n where tool_name = "payments"\n then escalate')
    check_registry(new, [old])


def test_different_action_categories_can_overlap():
    old = artifact('constraint "A"\n when DatabaseQuery\n then deny')
    new = financial(effect="escalate")
    [overlap] = check_registry(new, [old])
    assert overlap["existing"]["id"] == old.id


def test_compatible_effects_report_no_overlap():
    assert check_registry(financial(2000), [financial(1000)]) == []


def test_every_builtin_constraint_is_verifiable():
    for item in builtin_artifacts():
        check_registry(item, [])


def test_deny_rule_is_accepted_alongside_platform_baseline():
    rule = artifact(
        'policy "block-env"\n when Action\n where path matches "\\\\.env"\n then deny'
        '\n reason "No secrets"'
    )
    overlaps = check_registry(rule, builtin_artifacts())
    assert "High-risk action governance" in {o["existing"]["name"] for o in overlaps}


def test_joint_mandatory_requirements_report_unsat_core():
    old = artifact('constraint "A"\n when DatabaseQuery\n where tool_name = "one"')
    new = artifact('constraint "B"\n when DatabaseQuery\n where tool_name = "two"')
    with pytest.raises(ConstraintVerificationError) as error:
        check_registry(new, [old])
    assert error.value.diagnostic["code"] == "incompatible_requirements"
    assert len(error.value.diagnostic["conflicting"]) == 2


def test_three_way_requirement_conflict():
    constraints = [
        artifact(f'constraint "{i}"\n when DatabaseQuery\n where tool_name in {members}')
        for i, members in enumerate(['["a", "b"]', '["b", "c"]', '["a", "c"]'])
    ]
    with pytest.raises(ConstraintVerificationError) as error:
        check_registry(constraints[-1], constraints[:-1])
    assert error.value.diagnostic["code"] == "incompatible_requirements"
    assert len(error.value.diagnostic["conflicting"]) == 3


@pytest.mark.parametrize("pattern", ["(?i:delete)", "\\bdelete", "(a)\\1", "(?=x)x", "(a$)+"])
def test_unverifiable_regex_blocks_activation(pattern):
    import json

    item = artifact(
        f'constraint "regex"\n when Action\n where command matches {json.dumps(pattern)}\n'
        " then deny"
    )
    with pytest.raises(ConstraintVerificationError) as error:
        check_registry(item, [])
    assert error.value.status == 422


@pytest.mark.parametrize("amount", [None, 999, 1000, 1001])
def test_smt_matches_shacl_threshold_and_missing_value(amount):
    item = financial()
    ontology, _ = vocabulary()
    data = Graph()
    data.add((AEGIS.request, RDF.type, AEGIS.FinancialAction))
    if amount is not None:
        data.add((AEGIS.request, AEGIS.involvesAmount, Literal(amount, datatype=XSD.decimal)))
    conforms, _, _ = validate(
        data,
        shacl_graph=Graph().parse(data=item.turtle, format="turtle"),
        ont_graph=ontology,
        inference="rdfs",
    )
    context = FormulaContext()
    effect = context.outcomes(item.ir)["deny"]
    present, value = context.field(str(AEGIS.involvesAmount))
    solver = z3.Solver()
    solver.add(
        *context.axioms, context.types[str(AEGIS.FinancialAction)], present == (amount is not None)
    )
    if amount is not None:
        solver.add(value == amount)
    solver.add(effect)
    assert (solver.check() == z3.sat) == (not conforms)


def test_subset_selection_scales_and_preserves_multi_label_global_output():
    ontology, _ = vocabulary()
    entries = [
        {"rule_id": str(i), "version": 1, "normalized": financial().ir} for i in range(1000)
    ]
    db = artifact('constraint "db"\n when DatabaseQuery\n require user_context')
    global_item = artifact('constraint "global"\n when Action\n require user_context')
    for key, item in [("db", db), ("global", global_item)]:
        entries.append({"rule_id": key, "version": 1, "normalized": item.ir})
    selected, fallback = select_manifest(entries, ["aegis:DatabaseQuery"], ontology, Graph())
    assert [e["rule_id"] for e in selected] == ["db", "global"]
    assert fallback is None
    selected, _ = select_manifest(
        entries, ["aegis:DatabaseQuery", "aegis:MoneyTransfer"], ontology, Graph()
    )
    assert len(selected) == 1002
    selected, fallback = select_manifest(entries, ["aegis:Action"], ontology, Graph())
    assert len(selected) == 1002 and fallback


def test_platform_import_preserves_referenced_shapes():
    artifacts = builtin_artifacts()
    assert len(artifacts) > 30
    file_artifact = next(a for a in artifacts if "FileAccessPolicy" in a.id)
    graph = Graph().parse(data=file_artifact.turtle, format="turtle")
    assert len(graph) > 10


def test_numeric_rdf_term_equality_does_not_coerce_integer_to_decimal():
    item = artifact(
        'constraint "amount-equality"\n when FinancialAction\n where amount = 1000\n then deny'
    )
    context = FormulaContext()
    outcome = context.outcomes(item.ir)["deny"]
    present, value = context.field(str(AEGIS.involvesAmount))
    solver = z3.Solver()
    solver.add(
        *context.axioms, context.types[str(AEGIS.FinancialAction)], present, value == 1000, outcome
    )
    assert solver.check() == z3.unsat
    data = Graph()
    data.add((AEGIS.request, RDF.type, AEGIS.FinancialAction))
    data.add((AEGIS.request, AEGIS.involvesAmount, Literal(1000.0, datatype=XSD.decimal)))
    assert validate(data, shacl_graph=Graph().parse(data=item.turtle, format="turtle"))[0]


def test_property_domain_inference_preserves_financial_candidates():
    ontology, _ = vocabulary()
    data = Graph()
    data.add((AEGIS.request, AEGIS.involvesAmount, Literal(1000, datatype=XSD.decimal)))
    entries = [{"rule_id": "financial", "version": 1, "normalized": financial().ir}]
    selected, _ = select_manifest(entries, ["aegis:DatabaseQuery"], ontology, data)
    assert selected == entries


def test_rate_limit_duplicate_and_runtime_enforcement():
    old = artifact('constraint "limit-one"\n when EmailAction\n limit 10 per 1 hour')
    new = artifact('constraint "limit-copy"\n when EmailAction\n limit 10 per 1 hour')
    with pytest.raises(ConstraintVerificationError) as error:
        check_registry(new, [old])
    assert error.value.diagnostic["code"] == "equivalent_constraint"
    context = FormulaContext()
    outcome = context.outcomes(old.ir)["deny"]
    reached = next(iter(context.counters.values()))
    for limit_reached in (False, True):
        solver = z3.Solver()
        solver.add(
            *context.axioms,
            context.types[str(AEGIS.EmailAction)],
            z3.Not(context.phase),
            reached == limit_reached,
            outcome,
        )
        assert (solver.check() == z3.sat) == limit_reached


def test_output_only_selector_preserves_original_eligible_manifest():
    item = artifact(
        'constraint "output"\n when Action\n where result_contains_credentials = true\n then deny'
    )
    ontology, _ = vocabulary()
    manifest = [
        {"rule_id": item.id, "version": item.version, "normalized": selector_metadata(item.ir)}
    ]
    selected, _ = select_manifest(manifest, ["aegis:DatabaseQuery"], ontology, Graph())
    assert selected == []
    selected, _ = select_manifest(manifest, ["aegis:DatabaseQuery"], ontology, Graph(), "output")
    assert selected == manifest


def test_stale_reference_vocabulary_blocks_activation():
    item = financial()
    item.ir["vocabulary_version"] = "previous-ontology"
    with pytest.raises(ConstraintVerificationError) as error:
        check_registry(item, [])
    assert error.value.diagnostic["code"] == "vocabulary_version_mismatch"
