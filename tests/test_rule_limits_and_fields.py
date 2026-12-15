"""Rules on fields read from the call (recipients, row count), and rules with a limit."""

from __future__ import annotations

import pytest

from aegis.compiler import DSL_PROPERTY_MAP, compile_dsl, materialized_properties
from aegis.rule_counters import MemoryRuleCounters
from aegis.types import DecisionVerdict
from aegis.validator import SHACLValidator
from tests.conftest import classified_factory


async def _validator(memory_backend, tenant_id, dsl: str, counters=None) -> SHACLValidator:
    validator = SHACLValidator(memory_backend, tenant_id, counters=counters)
    await validator.load()
    validator.replace_runtime_shapes(compile_dsl(dsl))
    return validator


def _email(body="hello", user="u-1", agent="mailer", approved=False, **args):
    return classified_factory(
        action_types=["aegis:EmailAction"],
        risk_level="aegis:LowRisk",
        user_id=user,
        agent_name=agent,
        has_human_approval=approved,
        tool_args={"to": "a@example.com", "body": body, **args},
    )


def test_every_rule_field_is_filled_in_by_something() -> None:
    """A property nothing writes would publish a rule that can never match."""
    assert set(DSL_PROPERTY_MAP) <= materialized_properties()


BULK = 'constraint "bulk email"\n when EmailAction\n where recipients > 50\n then escalate'


async def test_a_recipient_count_rule_fires(memory_backend, tenant_id) -> None:
    v = await _validator(memory_backend, tenant_id, BULK)
    many = ", ".join(f"p{i}@example.com" for i in range(60))
    assert (await v.validate_action(_email(to=many))).decision == DecisionVerdict.ESCALATE
    assert (await v.validate_action(_email(cc=["b@example.com"]))).decision == (
        DecisionVerdict.ALLOW
    )


async def test_recipients_that_cant_be_read_are_held(memory_backend, tenant_id) -> None:
    v = await _validator(memory_backend, tenant_id, BULK)
    call = classified_factory(
        action_types=["aegis:EmailAction"],
        risk_level="aegis:LowRisk",
        user_id="u-1",
        tool_args={"mailing_list": "all-customers"},
    )
    decision = await v.validate_action(call)
    assert decision.decision == DecisionVerdict.ESCALATE
    assert any("could not determine" in v for v in decision.violations)


async def test_a_row_count_rule_fires(memory_backend, tenant_id) -> None:
    dsl = 'constraint "big export"\n when DatabaseQuery\n where row_count > 1000\n then deny'
    v = await _validator(memory_backend, tenant_id, dsl)

    def query(**args):
        return classified_factory(
            action_types=["aegis:DatabaseQuery"],
            risk_level="aegis:LowRisk",
            user_id="u-1",
            tool_args={"sql": "select * from orders", **args},
        )

    assert (await v.validate_action(query(limit=5000))).decision == DecisionVerdict.DENY
    assert (await v.validate_action(query(limit=10))).decision == DecisionVerdict.ALLOW
    assert (await v.validate_action(query())).decision == DecisionVerdict.ALLOW


async def _decisions(v, calls) -> list[str]:
    return [(await v.validate_action(call)).decision.value for call in calls]


async def test_a_limit_takes_effect_only_once_used_up(memory_backend, tenant_id) -> None:
    dsl = 'constraint "five"\n when EmailAction\n limit 3 per 1 hour\n then escalate'
    v = await _validator(memory_backend, tenant_id, dsl)
    got = await _decisions(v, [_email() for _ in range(5)])
    assert got == ["allow", "allow", "allow", "escalate", "escalate"]


async def test_a_limit_counts_only_calls_matching_the_rule(memory_backend, tenant_id) -> None:
    dsl = (
        'constraint "customer email"\n when EmailAction\n'
        ' where tool_args_text matches "customer"\n limit 2 per 1 hour\n then deny'
    )
    v = await _validator(memory_backend, tenant_id, dsl)
    calls = [_email("to customer"), _email("internal"), _email("internal")]
    calls += [_email("to customer"), _email("to customer")]
    assert await _decisions(v, calls) == ["allow", "allow", "allow", "allow", "deny"]


async def test_held_and_blocked_calls_are_not_counted(memory_backend, tenant_id) -> None:
    dsl = 'constraint "two"\n when EmailAction\n limit 2 per 1 hour\n then escalate'
    v = await _validator(memory_backend, tenant_id, dsl)
    assert await _decisions(v, [_email(), _email(), _email()]) == ["allow", "allow", "escalate"]
    # The person approves the third: it goes ahead and is counted; the fourth is held.
    assert await _decisions(v, [_email(approved=True), _email()]) == ["allow", "escalate"]


async def test_a_limit_counts_per_agent_person_or_organization(memory_backend, tenant_id) -> None:
    per_agent = 'constraint "a"\n when EmailAction\n limit 1 per 1 hour\n then deny'
    v = await _validator(memory_backend, tenant_id, per_agent)
    assert await _decisions(v, [_email(agent="x"), _email(agent="y"), _email(agent="x")]) == [
        "allow",
        "allow",
        "deny",
    ]
    per_user = 'constraint "u"\n when EmailAction\n limit 1 per 1 hour by user\n then deny'
    v = await _validator(memory_backend, tenant_id, per_user)
    calls = [_email(user="ann", agent="x"), _email(user="bob", agent="x")]
    calls += [_email(user="ann", agent="y")]
    assert await _decisions(v, calls) == ["allow", "allow", "deny"]
    per_org = 'constraint "o"\n when EmailAction\n limit 1 per 1 hour by organization\n then deny'
    v = await _validator(memory_backend, tenant_id, per_org)
    assert await _decisions(v, [_email(user="ann"), _email(user="bob")]) == ["allow", "deny"]


def _transfer(amount, user="ann"):
    return classified_factory(
        action_types=["aegis:MoneyTransfer"],
        risk_level="aegis:LowRisk",
        user_id=user,
        involves_amount=amount,
        target_entity="acct_1",
    )


async def test_a_limit_can_add_up_amounts(memory_backend, tenant_id) -> None:
    dsl = (
        'constraint "daily spend"\n when MoneyTransfer\n'
        " limit 1000 amount per 1 day by user\n then deny"
    )
    v = await _validator(memory_backend, tenant_id, dsl)

    def mine(decision):
        return [x for x in decision.violations if "daily spend" in x]

    assert not mine(await v.validate_action(_transfer(600)))
    assert not mine(await v.validate_action(_transfer(400)))
    over = await v.validate_action(_transfer(1))
    assert mine(over) == ["daily spend: the limit of a total amount of 1000 per 1 day per "
                          "person is used up."]  # fmt: skip
    assert not mine(await v.validate_action(_transfer(900, user="bob")))


async def test_a_total_of_an_unknown_amount_is_held(memory_backend, tenant_id) -> None:
    dsl = 'constraint "spend"\n when MoneyTransfer\n limit 1000 amount per 1 day\n then deny'
    v = await _validator(memory_backend, tenant_id, dsl)
    decision = await v.validate_action(_transfer(None))
    assert any("adds up the amount" in x for x in decision.violations)


async def test_counters_outlive_the_validator(memory_backend, tenant_id) -> None:
    """A redeploy builds new validators; the counts must not start again."""
    dsl = 'constraint "one"\n when EmailAction\n limit 1 per 1 hour\n then deny'
    counters = MemoryRuleCounters()
    first = await _validator(memory_backend, tenant_id, dsl, counters)
    assert (await first.validate_action(_email())).decision == DecisionVerdict.ALLOW
    second = await _validator(memory_backend, tenant_id, dsl, counters)
    assert (await second.validate_action(_email())).decision == DecisionVerdict.DENY


@pytest.mark.parametrize("window", [1, 61])
async def test_counts_leave_the_window(window) -> None:
    now = [0.0]
    counters = MemoryRuleCounters(clock=lambda: now[0])
    await counters.add("k", 1, 60)
    now[0] = window
    assert await counters.total("k", 60) == (1 if window < 60 else 0)
