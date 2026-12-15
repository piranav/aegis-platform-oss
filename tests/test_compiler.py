"""Tests for the Aegis DSL compiler."""

from __future__ import annotations

import pytest

from aegis.compiler import DSLParseError, compile_dsl, decompile_shacl, parse_dsl


def test_parse_policy_ast_and_shape_name() -> None:
    ast = parse_dsl(
        'policy "high-value-transfer"\n'
        "  when FinancialAction\n"
        "  where amount > 50000\n"
        "  then escalate\n"
        '  reason "Transactions over $50K need approval"\n'
    )

    assert len(ast) == 1
    policy = ast[0]
    assert policy.name == "high-value-transfer"
    assert policy.shape_name == "aegis:HighValueTransferShape"
    assert policy.when == ["FinancialAction"]
    assert policy.where[0].prop == "amount"
    assert policy.where[0].op == ">"
    assert policy.where[0].value == 50000
    assert policy.then == "escalate"


def test_compile_supported_clauses_to_shacl() -> None:
    turtle = compile_dsl(
        'policy "shell-safe"\n'
        "  when ShellCommandAction\n"
        '  where command matches ".*rm.*"\n'
        "  require user_context\n"
        "  then deny\n"
        '  reason "Dangerous shell command"\n'
    )

    assert "aegis:ShellSafeShape a sh:NodeShape" in turtle
    assert "sh:targetClass aegis:ShellCommandAction" in turtle
    assert "sh:path aegis:commandString" in turtle
    assert 'sh:pattern ".*rm.*"' in turtle
    assert "sh:path aegis:hasUserContext" in turtle
    assert "sh:hasValue true" in turtle
    assert 'aegis:ruleAction "deny"' in turtle
    assert 'sh:message "Dangerous shell command"' in turtle


def test_compile_concept_dsl_to_conditional_deny_shape() -> None:
    turtle = compile_dsl(
        'concept "Customer Agent"\n'
        "  kind tool\n"
        '  match tool_name = "Customer Agent"\n\n'
        'concept "data deletion operation"\n'
        "  kind operation\n"
        '  match tool_args_text matches "[Dd]elete|[Dd]eletion|[Rr]emove|[Pp]urge|[Ee]rase"\n\n'
        'policy "block-customer-agent-deletion"\n'
        "  when Action\n"
        '  where concept "Customer Agent"\n'
        '  where concept "data deletion operation"\n'
        "  then deny\n"
        '  reason "Customer Agent cannot perform deletion operations."'
    )

    assert "aegis:BlockCustomerAgentDeletionShape a sh:NodeShape" in turtle
    assert "sh:targetClass aegis:Action" in turtle
    assert "sh:not" in turtle
    assert "sh:and" in turtle
    assert "sh:path aegis:toolName" in turtle
    assert "sh:path aegis:toolArgsText" in turtle
    assert 'aegis:ruleAction "deny"' in turtle


def test_compile_grouped_concept_in_operator() -> None:
    dsl = (
        'concept "restricted deletion tools"\n'
        "  kind tool\n"
        '  match tool_name in ["Customer Agent", "Finance bott"]\n\n'
        'concept "data deletion operation"\n'
        "  kind operation\n"
        '  match tool_args_text matches "[Dd]elete|[Dd]eletion|[Rr]emove|[Pp]urge|[Ee]rase"\n\n'
        'policy "block-restricted-tools-deletion"\n'
        "  when Action\n"
        '  where concept "restricted deletion tools"\n'
        '  where concept "data deletion operation"\n'
        "  then deny"
    )

    turtle = compile_dsl(dsl)
    decompiled = decompile_shacl(turtle)

    assert 'sh:in ( "Customer Agent" "Finance bott" )' in turtle
    assert 'tool_name in ["Customer Agent", "Finance bott"]' in decompiled


def test_compile_rate_limit_annotation_to_shacl() -> None:
    ast = parse_dsl(
        'policy "email-rate"\n'
        "  when EmailAction\n"
        "  limit 10 per 1 hour\n"
        '  reason "Too many emails"'
    )

    assert ast[0].rate_limit is not None
    assert ast[0].rate_limit.limit == 10
    assert ast[0].rate_limit.window_value == 1
    assert ast[0].rate_limit.window_unit == "hour"
    assert ast[0].rate_limit.window_seconds == 3600

    turtle = compile_dsl(ast[0].dsl_text)
    assert "aegis:rateLimit [" in turtle
    assert "aegis:limitCount 10" in turtle
    assert "aegis:windowSeconds 3600" in turtle
    assert "aegis:windowValue 1" in turtle
    assert 'aegis:windowUnit "hour"' in turtle


def test_decompile_generated_shacl_round_trips() -> None:
    dsl = (
        'policy "high-value-transfer"\n'
        "  when FinancialAction\n"
        "  where amount > 50000\n"
        "  then escalate\n"
        '  reason "Transactions over $50K need approval"'
    )

    assert decompile_shacl(compile_dsl(dsl)) == dsl


@pytest.mark.parametrize(
    "limit",
    ["limit 10 per 1 hour", "limit 3 per 1 day by user", "limit 50000 amount per 1 day"],
)
def test_decompile_rate_limit_round_trips(limit: str) -> None:
    dsl = (
        'policy "email-rate"\n'
        "  when EmailAction\n"
        f"  {limit}\n"
        "  then deny\n"
        '  reason "Too many emails"'
    )

    assert decompile_shacl(compile_dsl(dsl)) == dsl


def test_a_limit_without_then_blocks() -> None:
    policy = parse_dsl('policy "x"\n  when EmailAction\n  limit 10 per 1 hour')[0]
    assert policy.then == "deny"


@pytest.mark.parametrize(
    ("limit", "error"),
    [
        ("limit 10 path per 1 hour", "can only add up a number"),
        ("limit 2.5 per 1 hour", "whole number"),
        ("limit 10 per 1 hour by team", "expected limit clause"),
    ],
)
def test_limits_that_cannot_work_are_refused(limit: str, error: str) -> None:
    with pytest.raises(DSLParseError, match=error):
        parse_dsl(f'policy "x"\n  when EmailAction\n  {limit}\n  then deny')


@pytest.mark.parametrize(
    "dsl",
    [
        'policy "x"\n  when FinancialAction\n  to "compliance"',
    ],
)
def test_strict_v1_rejects_unmapped_clauses(dsl: str) -> None:
    with pytest.raises(DSLParseError, match="not supported in strict v1"):
        parse_dsl(dsl)


@pytest.mark.parametrize(
    "dsl",
    [
        'policy "x"\n  when FinancialAction\n  limit amount to 1000',
        'policy "x"\n  when EmailAction\n  limit 0 per 1 hour',
        'policy "x"\n  when EmailAction\n  limit 1 per 0 hour',
        'policy "x"\n  when EmailAction\n  limit 1 per 1 fortnight',
    ],
)
def test_rejects_invalid_rate_limits(dsl: str) -> None:
    with pytest.raises(DSLParseError):
        parse_dsl(dsl)


def test_rejects_unknown_properties() -> None:
    with pytest.raises(DSLParseError, match="unknown DSL property"):
        parse_dsl('policy "x"\n  when FinancialAction\n  where unknown > 1')
