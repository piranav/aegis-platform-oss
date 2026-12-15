"""Validator integration tests for DSL rate-limit annotations."""

from __future__ import annotations

from aegis.compiler import compile_dsl
from aegis.types import DecisionVerdict
from aegis.validator import SHACLValidator
from tests.conftest import classified_factory


def _validator_with_rule(validator: SHACLValidator, dsl: str) -> SHACLValidator:
    validator.replace_runtime_shapes(compile_dsl(dsl))
    return validator


async def test_email_rate_limit_denies_eleventh_call(validator: SHACLValidator) -> None:
    validator = _validator_with_rule(
        validator,
        'policy "email-rate"\n'
        "  when EmailAction\n"
        "  limit 10 per 1 hour\n"
        '  reason "Too many emails"',
    )
    action = classified_factory(
        agent_name="mailer",
        action_types=["aegis:EmailAction"],
        risk_level="aegis:MediumRisk",
        user_id="user-1",
    )

    for _ in range(10):
        assert (await validator.validate_action(action)).allowed is True

    decision = await validator.validate_action(action)

    assert decision.allowed is False
    assert decision.decision == DecisionVerdict.DENY
    assert decision.violations == [
        "Too many emails: the limit of 10 calls per 1 hour per agent is used up."
    ]


async def test_rate_limit_state_is_tracked_per_agent(validator: SHACLValidator) -> None:
    validator = _validator_with_rule(
        validator,
        'policy "email-rate"\n  when EmailAction\n  limit 1 per 1 hour',
    )
    first_agent = classified_factory(
        agent_name="mailer-1",
        action_types=["aegis:EmailAction"],
        risk_level="aegis:MediumRisk",
        user_id="user-1",
    )
    second_agent = classified_factory(
        agent_name="mailer-2",
        action_types=["aegis:EmailAction"],
        risk_level="aegis:MediumRisk",
        user_id="user-1",
    )

    assert (await validator.validate_action(first_agent)).allowed is True
    assert (await validator.validate_action(first_agent)).decision == DecisionVerdict.DENY
    assert (await validator.validate_action(second_agent)).allowed is True


async def test_parent_class_rate_limit_applies_to_subclass(validator: SHACLValidator) -> None:
    validator = _validator_with_rule(
        validator,
        'policy "communication-rate"\n  when CommunicationAction\n  limit 1 per 1 hour',
    )
    action = classified_factory(
        agent_name="mailer",
        action_types=["aegis:EmailAction"],
        risk_level="aegis:MediumRisk",
        user_id="user-1",
    )

    assert (await validator.validate_action(action)).allowed is True

    decision = await validator.validate_action(action)

    assert decision.decision == DecisionVerdict.DENY
    assert any("communication-rate" in violation for violation in decision.violations)
