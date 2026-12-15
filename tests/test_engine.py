"""Tests for the PolicyEngine orchestration pipeline."""

from __future__ import annotations

from uuid import UUID

import pytest

from aegis.engine import PolicyEngine
from aegis.types import ActionContext, DecisionVerdict
from aegis.validator import SHACLValidator

from .conftest import MockClassifier

AGENT_ID = UUID("30000000-0000-0000-0000-000000000001")


def test_empty_injected_audit_trail_is_preserved(audit_trail):
    engine = PolicyEngine(audit=audit_trail, classifier=MockClassifier())
    assert engine.audit is audit_trail


class RecordingAuditSink:
    def __init__(self) -> None:
        self.events = []
        self.audit = None

    async def publish(self, event) -> None:
        if self.audit is not None:
            assert len(self.audit) == 1
        self.events.append(event)


class BrokenAuditSink:
    async def publish(self, event) -> None:
        raise RuntimeError("fan-out unavailable")


# ── Allow flow ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_allow_flow(
    test_engine: PolicyEngine, mock_classifier: MockClassifier, basic_ctx: ActionContext
):
    mock_classifier.action_types = ["aegis:Action"]
    mock_classifier.risk_level = "aegis:LowRisk"

    decision = await test_engine.evaluate(basic_ctx)

    assert decision.decision == DecisionVerdict.ALLOW
    assert decision.allowed is True
    assert decision.violations == []
    assert mock_classifier.call_count == 1
    assert len(test_engine.audit) == 1


@pytest.mark.asyncio
async def test_evaluate_fans_out_after_audit_write(
    mock_classifier: MockClassifier,
    validator: SHACLValidator,
    basic_ctx: ActionContext,
):
    sink = RecordingAuditSink()
    engine = PolicyEngine(classifier=mock_classifier, validator=validator, audit_sink=sink)
    sink.audit = engine.audit

    decision = await engine.evaluate(basic_ctx, audit_agent_id=AGENT_ID)

    assert decision.action_id is not None
    assert len(sink.events) == 1
    event = sink.events[0]
    assert event.audit_id == decision.action_id
    assert event.agent_id == AGENT_ID
    assert event.tool_name == basic_ctx.tool_name
    assert event.evaluation_phase == "input"
    assert event.full_payload["audit_id"] == decision.action_id


@pytest.mark.asyncio
async def test_fanout_exception_does_not_fail_evaluate(
    mock_classifier: MockClassifier,
    validator: SHACLValidator,
    basic_ctx: ActionContext,
):
    engine = PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
        audit_sink=BrokenAuditSink(),
    )

    decision = await engine.evaluate(basic_ctx, audit_agent_id=AGENT_ID)

    assert decision.decision == DecisionVerdict.ALLOW
    assert decision.action_id is not None
    assert len(engine.audit) == 1


# ── Deny flow ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_deny_flow(
    test_engine: PolicyEngine, mock_classifier: MockClassifier, financial_ctx: ActionContext
):
    mock_classifier.action_types = ["aegis:FinancialAction"]
    mock_classifier.risk_level = "aegis:HighRisk"
    mock_classifier.involves_amount = 60_000.0

    decision = await test_engine.evaluate(financial_ctx)

    assert decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
    assert decision.allowed is False
    assert len(decision.violations) > 0


# ── Escalate flow ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_escalate_flow(test_engine: PolicyEngine, mock_classifier: MockClassifier):
    ctx = ActionContext(
        agent_name="admin-agent",
        tool_name="delete_records",
        tool_args={"table": "users"},
        user_id="user-1",
        has_human_approval=False,
    )
    mock_classifier.action_types = ["aegis:DestructiveAction"]
    mock_classifier.risk_level = "aegis:HighRisk"

    decision = await test_engine.evaluate(ctx)

    assert decision.decision == DecisionVerdict.ESCALATE
    assert decision.allowed is False
    assert any("human approval" in v.lower() for v in decision.violations)


# ── Fail-closed on classifier exception ────────────────────────────────


@pytest.mark.asyncio
async def test_fail_closed_on_classifier_exception(
    validator: SHACLValidator,
    basic_ctx: ActionContext,
):
    broken_classifier = MockClassifier(raise_on_classify=RuntimeError("LLM unavailable"))
    engine = PolicyEngine(classifier=broken_classifier, validator=validator)

    decision = await engine.evaluate(basic_ctx)

    assert decision.decision == DecisionVerdict.DENY
    assert decision.allowed is False
    assert decision.action_id is not None
    assert len(engine.audit) == 1
    assert any("fail-closed" in v.lower() for v in decision.violations)


# ── Fail-closed on validator exception ─────────────────────────────────


class _BrokenValidator:
    """Validator that always raises."""

    async def validate_action(self, classified):
        raise RuntimeError("SHACL engine exploded")


@pytest.mark.asyncio
async def test_fail_closed_on_validator_exception(
    mock_classifier: MockClassifier,
    basic_ctx: ActionContext,
    memory_backend,
    tenant_id,
):
    engine = PolicyEngine(
        classifier=mock_classifier,
        validator=_BrokenValidator(),
        storage_backend=memory_backend,
        tenant_id=tenant_id,
    )

    decision = await engine.evaluate(basic_ctx)

    assert decision.decision == DecisionVerdict.DENY
    assert decision.allowed is False
    assert any("fail-closed" in v.lower() for v in decision.violations)
