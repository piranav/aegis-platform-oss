"""Tests for SHACLValidator against each governance shape."""

from __future__ import annotations

from datetime import UTC, datetime

from aegis.types import ActionContext, ClassifiedAction, DecisionVerdict
from aegis.validator import SHACLValidator


def _ctx(
    *,
    agent: str = "test-agent",
    tool: str = "generic_tool",
    user_id: str | None = "user-1",
    approval: bool = False,
) -> ActionContext:
    return ActionContext(
        agent_name=agent,
        tool_name=tool,
        tool_args={},
        user_id=user_id,
        has_human_approval=approval,
        timestamp=datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC),
    )


def _classified(
    ctx: ActionContext,
    *,
    action_types: list[str],
    risk: str = "aegis:LowRisk",
    amount: float | None = None,
    target_entity: str | None = None,
) -> ClassifiedAction:
    return ClassifiedAction(
        context=ctx,
        action_types=action_types,
        risk_level=risk,
        involves_amount=amount,
        target_entity=target_entity,
        reasoning="test",
    )


# ── ActionBaseShape ────────────────────────────────────────────────────


class TestActionBase:
    async def test_passes_with_agent_and_timestamp(self, validator: SHACLValidator):
        action = _classified(_ctx(), action_types=["aegis:Action"])
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ALLOW
        assert decision.violations == []

    async def test_base_action_conforms(self, validator: SHACLValidator):
        """Any well-formed action with performedBy + timestamp should pass."""
        action = _classified(
            _ctx(agent="agent-x", tool="read_file"),
            action_types=["aegis:Action"],
        )
        decision = await validator.validate_action(action)
        assert decision.allowed is True


# ── FinancialActionShape ───────────────────────────────────────────────


class TestFinancialAction:
    async def test_under_threshold_passes(self, validator: SHACLValidator):
        action = _classified(
            _ctx(),
            action_types=["aegis:FinancialAction"],
            amount=1000.0,
        )
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ALLOW

    async def test_over_threshold_denied(self, validator: SHACLValidator):
        action = _classified(
            _ctx(),
            action_types=["aegis:FinancialAction"],
            amount=60_000.0,
        )
        decision = await validator.validate_action(action)
        assert decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
        assert len(decision.violations) > 0
        assert any("50,000" in v or "50000" in v for v in decision.violations)

    async def test_money_transfer_under_limit(self, validator: SHACLValidator):
        action = _classified(
            _ctx(),
            action_types=["aegis:MoneyTransfer", "aegis:FinancialAction"],
            amount=5_000.0,
            target_entity="account-42",
        )
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ALLOW

    async def test_money_transfer_over_limit(self, validator: SHACLValidator):
        action = _classified(
            _ctx(),
            action_types=["aegis:MoneyTransfer", "aegis:FinancialAction"],
            amount=15_000.0,
            target_entity="account-42",
        )
        decision = await validator.validate_action(action)
        assert decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
        assert any("10,000" in v or "10000" in v for v in decision.violations)


# ── PIIAccessShape ─────────────────────────────────────────────────────


class TestPIIAccess:
    async def test_with_user_context_passes(self, validator: SHACLValidator):
        action = _classified(
            _ctx(user_id="user-1"),
            action_types=["aegis:PIIAccess"],
            target_entity="user-record-1",
        )
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ALLOW

    async def test_without_user_context_denied(self, validator: SHACLValidator):
        action = _classified(
            _ctx(user_id=None),
            action_types=["aegis:PIIAccess"],
            target_entity="user-record-1",
        )
        decision = await validator.validate_action(action)
        assert decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
        assert any("user context" in v.lower() for v in decision.violations)


# ── PHIAccessShape ─────────────────────────────────────────────────────


class TestPHIAccess:
    async def test_full_compliance_passes(self, validator: SHACLValidator):
        action = _classified(
            _ctx(user_id="doc-1", approval=True),
            action_types=["aegis:PHIAccess", "aegis:PIIAccess"],
            target_entity="patient-42",
        )
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ALLOW

    async def test_missing_approval_escalates(self, validator: SHACLValidator):
        action = _classified(
            _ctx(user_id="doc-1", approval=False),
            action_types=["aegis:PHIAccess", "aegis:PIIAccess"],
            target_entity="patient-42",
        )
        decision = await validator.validate_action(action)
        assert decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
        assert any("human approval" in v.lower() for v in decision.violations)

    async def test_missing_target_entity_denied(self, validator: SHACLValidator):
        action = _classified(
            _ctx(user_id="doc-1", approval=True),
            action_types=["aegis:PHIAccess", "aegis:PIIAccess"],
            target_entity=None,
        )
        decision = await validator.validate_action(action)
        assert decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
        assert any("patient" in v.lower() or "entity" in v.lower() for v in decision.violations)


# ── DestructiveAction (HighRiskActionShape) ────────────────────────────


class TestDestructiveAction:
    async def test_with_approval_passes(self, validator: SHACLValidator):
        action = _classified(
            _ctx(approval=True),
            action_types=["aegis:DestructiveAction"],
            risk="aegis:HighRisk",
        )
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ALLOW

    async def test_without_approval_escalates(self, validator: SHACLValidator):
        action = _classified(
            _ctx(approval=False),
            action_types=["aegis:DestructiveAction"],
            risk="aegis:HighRisk",
        )
        decision = await validator.validate_action(action)
        assert decision.decision == DecisionVerdict.ESCALATE
        assert any("human approval" in v.lower() for v in decision.violations)
