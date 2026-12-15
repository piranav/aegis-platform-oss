"""Tests for runtime DSL rule CRUD."""

from __future__ import annotations

import pytest

from aegis.engine import PolicyEngine
from aegis.rules import RuleManager
from aegis.types import ActionContext, DecisionVerdict

from .conftest import MockClassifier


def test_rule_manager_crud_and_export() -> None:
    manager = RuleManager()
    shape_name = manager.add_rule(
        'policy "test"\n  when FinancialAction\n  where amount > 1000\n  then deny'
    )

    assert shape_name == "aegis:TestShape"
    assert manager.list_rules() == [
        {
            "name": "aegis:TestShape",
            "dsl_text": (
                'policy "test"\n  when FinancialAction\n  where amount > 1000\n  then deny'
            ),
            "active": True,
        }
    ]
    assert "aegis:TestShape" in manager.export_all()

    new_shape = manager.update_rule(
        "aegis:TestShape",
        'policy "test-updated"\n  when FinancialAction\n  where amount > 2000\n  then escalate',
    )
    assert new_shape == "aegis:TestUpdatedShape"
    assert manager.remove_rule(new_shape) is True
    assert manager.remove_rule(new_shape) is False
    assert "sh:NodeShape" not in manager.export_all()


def test_rule_manager_rejects_duplicate_shape() -> None:
    manager = RuleManager()
    dsl = 'policy "test"\n  when FinancialAction\n  where amount > 1000\n  then deny'
    manager.add_rule(dsl)

    with pytest.raises(ValueError, match="already exists"):
        manager.add_rule(dsl)


@pytest.mark.asyncio
async def test_engine_rules_are_enforced_immediately(
    validator,
    mock_classifier: MockClassifier,
) -> None:
    engine = PolicyEngine(classifier=mock_classifier, validator=validator)
    mock_classifier.action_types = ["aegis:FinancialAction"]
    mock_classifier.risk_level = "aegis:LowRisk"
    mock_classifier.involves_amount = 1500.0
    ctx = ActionContext(
        agent_name="finance-agent",
        tool_name="transfer",
        tool_args={"amount": 1500.0},
        user_id="user-1",
        has_human_approval=False,
    )

    shape_name = engine.rules.add_rule(
        'policy "test"\n'
        "  when FinancialAction\n"
        "  where amount > 1000\n"
        "  then deny\n"
        '  reason "Runtime threshold exceeded"'
    )
    decision = await engine.evaluate(ctx)

    assert shape_name == "aegis:TestShape"
    assert decision.decision == DecisionVerdict.DENY
    assert decision.allowed is False
    assert any("Runtime threshold exceeded" in violation for violation in decision.violations)


@pytest.mark.asyncio
async def test_engine_rule_then_escalate_controls_decision(
    validator,
    mock_classifier: MockClassifier,
) -> None:
    engine = PolicyEngine(classifier=mock_classifier, validator=validator)
    mock_classifier.action_types = ["aegis:FinancialAction"]
    mock_classifier.risk_level = "aegis:LowRisk"
    mock_classifier.involves_amount = 1500.0
    ctx = ActionContext(
        agent_name="finance-agent",
        tool_name="transfer",
        tool_args={"amount": 1500.0},
        user_id="user-1",
        has_human_approval=False,
    )

    engine.rules.add_rule(
        'policy "approval-threshold"\n'
        "  when FinancialAction\n"
        "  where amount > 1000\n"
        "  then escalate\n"
        '  reason "Manual review required"'
    )
    decision = await engine.evaluate(ctx)

    assert decision.decision == DecisionVerdict.ESCALATE
    assert decision.allowed is False


@pytest.mark.asyncio
async def test_a_person_approving_satisfies_review_rules_but_not_blocks(
    validator,
    mock_classifier: MockClassifier,
    mock_output_classifier,
) -> None:
    engine = PolicyEngine(
        classifier=mock_classifier, validator=validator, output_classifier=mock_output_classifier
    )
    mock_classifier.action_types = ["aegis:FinancialAction"]
    mock_classifier.risk_level = "aegis:LowRisk"
    mock_classifier.involves_amount = 1500.0
    ctx = ActionContext(
        agent_name="finance-agent",
        tool_name="transfer",
        tool_args={"amount": 1500.0},
        user_id="user-1",
        has_human_approval=True,
    )
    engine.rules.add_rule(
        'policy "approval-threshold"\n'
        "  when FinancialAction\n"
        "  where amount > 1000\n"
        "  then escalate\n"
        '  reason "Manual review required"'
    )

    approved = await engine.evaluate(ctx)
    assert approved.decision == DecisionVerdict.ALLOW and approved.allowed
    # The approved call's result isn't held again by the same review rule.
    result = await engine.evaluate_result(ctx, "Transferred 1500.", approved)
    assert result.decision == DecisionVerdict.ALLOW and result.allowed

    engine.rules.add_rule(
        'policy "hard-limit"\n  when FinancialAction\n  where amount > 1200\n  then deny'
    )
    blocked = await engine.evaluate(ctx)
    assert blocked.decision == DecisionVerdict.DENY and not blocked.allowed


@pytest.mark.asyncio
async def test_a_block_among_review_rules_wins_so_confirming_cannot_clear_it(
    validator,
    mock_classifier: MockClassifier,
) -> None:
    engine = PolicyEngine(classifier=mock_classifier, validator=validator)
    mock_classifier.action_types = ["aegis:FinancialAction"]
    mock_classifier.risk_level = "aegis:LowRisk"
    mock_classifier.involves_amount = 1500.0
    engine.rules.add_rule(
        'policy "approval-threshold"\n  when FinancialAction\n  where amount > 1000\n'
        "  then escalate"
    )
    # A requirement without "then" blocks when unmet (here: no signed-in user).
    engine.rules.add_rule('policy "needs-user"\n  when FinancialAction\n  require user_context')
    for approved in (False, True):
        ctx = ActionContext(
            agent_name="finance-agent",
            tool_name="transfer",
            tool_args={"amount": 1500.0},
            user_id=None,
            has_human_approval=approved,
        )
        decision = await engine.evaluate(ctx)
        assert decision.decision == DecisionVerdict.DENY and not decision.allowed
