"""The plain-language catalog covers every mandatory rule and states its real outcome."""

import z3

from aegis.kernel.constraints import FormulaContext, builtin_artifacts
from aegis.rule_catalog import (
    GROUP_KEYS,
    RULES,
    catalog_payload,
    describe_overlaps,
    display_name,
    explain_verification_error,
    rule_for_name,
)


def _possible(ctx: FormulaContext, formula) -> bool:
    solver = z3.Solver()
    solver.add(*ctx.axioms, formula)
    return solver.check() == z3.sat


def test_every_mandatory_rule_has_a_catalog_entry() -> None:
    names = {artifact.name for artifact in builtin_artifacts()}
    assert names == {rule.source_name for rule in RULES}
    assert len({rule.key for rule in RULES}) == len(RULES)


def test_catalog_outcomes_match_the_verifier() -> None:
    expected = {
        (True, False): "block",
        (False, True): "review",
        (True, True): "block_or_review",
        (False, False): "record",
    }
    for artifact in builtin_artifacts():
        ctx = FormulaContext()
        effects = ctx.outcomes(artifact.ir)
        outcome = expected[(_possible(ctx, effects["deny"]), _possible(ctx, effects["escalate"]))]
        assert rule_for_name(artifact.name).outcome == outcome, artifact.name


def test_catalog_entries_are_complete() -> None:
    for rule in RULES:
        assert rule.group in GROUP_KEYS
        assert rule.title and rule.summary and rule.details and rule.why
        assert rule.examples, rule.key
    payload = catalog_payload()
    assert [group["key"] for group in payload["groups"]] == GROUP_KEYS


def test_platform_rules_are_named_by_their_friendly_title() -> None:
    reference = {"id": "x", "name": "Platform: High-risk action governance"}
    assert display_name(reference) == "“Approval for destructive actions” (mandatory)"
    assert display_name({"id": "y", "name": "block-env-local"}) == "`block-env-local`"


def test_overlap_description_names_related_rules_and_precedence() -> None:
    overlaps = [
        {
            "existing": {"id": "a", "name": "Platform: Financial action governance"},
            "proposed_effect": "deny",
            "existing_effect": "escalate",
            "related": True,
        },
        {
            "existing": {"id": "b", "name": "Platform: Shell dangerous command block"},
            "proposed_effect": "deny",
            "existing_effect": "escalate",
            "related": False,
        },
    ]
    text = describe_overlaps(overlaps)
    assert "Review for financial actions of 50,000 or more" in text
    assert "No catastrophic shell commands" not in text
    assert "block takes precedence" in text
    assert describe_overlaps([]) == ""


def test_equivalent_rule_error_points_to_existing_rule() -> None:
    text = explain_verification_error(
        {"code": "equivalent_constraint", "existing": {"id": "x", "name": "block-env"}},
        "'block-env' already provides the same behavior",
    )
    assert "`block-env` already does exactly this" in text
