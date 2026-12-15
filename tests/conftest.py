"""Pytest fixtures for Aegis governance tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from aegis.audit import AuditTrail
from aegis.engine import PolicyEngine
from aegis.storage import MemoryBackend
from aegis.types import ActionContext, ClassifiedAction, ResultClassification, ToolResultContext
from aegis.validator import SHACLValidator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")


# ---------------------------------------------------------------------------
# Mock classifier
# ---------------------------------------------------------------------------


class MockClassifier:
    """Deterministic classifier that returns pre-configured classifications.

    Satisfies ``ClassifierProtocol`` without hitting any LLM.
    """

    def __init__(
        self,
        action_types: list[str] | None = None,
        risk_level: str = "aegis:LowRisk",
        involves_amount: float | None = None,
        target_entity: str | None = None,
        reasoning: str = "mock classification",
        *,
        raise_on_classify: Exception | None = None,
    ):
        self.action_types = action_types or ["aegis:Action"]
        self.risk_level = risk_level
        self.involves_amount = involves_amount
        self.target_entity = target_entity
        self.reasoning = reasoning
        self.raise_on_classify = raise_on_classify
        self.call_count = 0
        self.last_context: ActionContext | None = None

    async def classify(self, ctx: ActionContext) -> ClassifiedAction:
        self.call_count += 1
        self.last_context = ctx
        if self.raise_on_classify is not None:
            raise self.raise_on_classify
        return ClassifiedAction(
            context=ctx,
            action_types=list(self.action_types),
            risk_level=self.risk_level,
            involves_amount=self.involves_amount,
            target_entity=self.target_entity,
            reasoning=self.reasoning,
        )


class MockOutputClassifier:
    """Deterministic output classifier that returns pre-configured results.

    Satisfies ``OutputClassifierProtocol`` without hitting any LLM.
    """

    def __init__(
        self,
        contains_pii: bool = False,
        contains_phi: bool = False,
        contains_credentials: bool = False,
        data_categories: list[str] | None = None,
        risk_assessment: str = "",
        reasoning: str = "mock output classification",
        *,
        raise_on_classify: Exception | None = None,
    ):
        self.contains_pii = contains_pii
        self.contains_phi = contains_phi
        self.contains_credentials = contains_credentials
        self.data_categories = data_categories or []
        self.risk_assessment = risk_assessment
        self.reasoning = reasoning
        self.raise_on_classify = raise_on_classify
        self.call_count = 0
        self.last_context: ToolResultContext | None = None

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification:
        self.call_count += 1
        self.last_context = ctx
        if self.raise_on_classify is not None:
            raise self.raise_on_classify
        return ResultClassification(
            contains_pii=self.contains_pii,
            contains_phi=self.contains_phi,
            contains_credentials=self.contains_credentials,
            data_categories=list(self.data_categories),
            risk_assessment=self.risk_assessment,
            reasoning=self.reasoning,
        )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def tenant_id() -> UUID:
    return TEST_TENANT_ID


@pytest.fixture()
def memory_backend(tenant_id: UUID) -> MemoryBackend:
    backend = MemoryBackend()
    backend.seed_tenant_from_files(
        tenant_id,
        ontology_dir=PROJECT_ROOT / "aegis" / "ontology",
        policies_dir=PROJECT_ROOT / "policies",
    )
    return backend


@pytest.fixture()
def repo_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture()
def policies_dir(repo_root: Path) -> Path:
    return repo_root / "policies"


@pytest.fixture()
def mock_classifier() -> MockClassifier:
    return MockClassifier()


@pytest.fixture()
def validator(memory_backend: MemoryBackend, tenant_id: UUID) -> SHACLValidator:
    return SHACLValidator(storage_backend=memory_backend, tenant_id=tenant_id)


@pytest.fixture()
def test_engine(mock_classifier: MockClassifier, validator: SHACLValidator) -> PolicyEngine:
    return PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
    )


@pytest.fixture()
def mock_output_classifier() -> MockOutputClassifier:
    return MockOutputClassifier()


@pytest.fixture()
def output_eval_engine(
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
    validator: SHACLValidator,
) -> PolicyEngine:
    return PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
        output_classifier=mock_output_classifier,
    )


@pytest.fixture()
def audit_trail() -> AuditTrail:
    backend = MemoryBackend()
    return AuditTrail(backend, TEST_TENANT_ID)


def classified_factory(
    *,
    agent_name: str = "test-agent",
    tool_name: str = "test_tool",
    tool_args: dict | None = None,
    user_id: str | None = None,
    has_human_approval: bool = False,
    action_types: list[str],
    risk_level: str = "aegis:MediumRisk",
    involves_amount: float | None = None,
    target_entity: str | None = None,
    reasoning: str = "fixture",
) -> ClassifiedAction:
    ctx = ActionContext(
        agent_name=agent_name,
        tool_name=tool_name,
        tool_args=tool_args or {},
        user_id=user_id,
        has_human_approval=has_human_approval,
    )
    return ClassifiedAction(
        context=ctx,
        action_types=action_types,
        risk_level=risk_level,
        involves_amount=involves_amount,
        target_entity=target_entity,
        reasoning=reasoning,
    )


# ---------------------------------------------------------------------------
# Sample ActionContext factories
# ---------------------------------------------------------------------------


def _ts() -> datetime:
    return datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC)


@pytest.fixture()
def basic_ctx() -> ActionContext:
    return ActionContext(
        agent_name="test-agent",
        tool_name="get_weather",
        tool_args={"city": "London"},
        user_id="user-1",
        timestamp=_ts(),
    )


@pytest.fixture()
def financial_ctx() -> ActionContext:
    return ActionContext(
        agent_name="finance-agent",
        tool_name="process_wire_transfer",
        tool_args={"recipient": "acct-456", "amount": 5000.0},
        user_id="user-1",
        timestamp=_ts(),
    )


@pytest.fixture()
def pii_ctx() -> ActionContext:
    return ActionContext(
        agent_name="support-agent",
        tool_name="lookup_customer",
        tool_args={"email": "alice@example.com"},
        user_id="user-1",
        timestamp=_ts(),
    )


@pytest.fixture()
def phi_ctx() -> ActionContext:
    return ActionContext(
        agent_name="health-agent",
        tool_name="get_medical_record",
        tool_args={"patient_id": "P-123"},
        user_id="user-1",
        has_human_approval=True,
        timestamp=_ts(),
    )


@pytest.fixture()
def destructive_ctx() -> ActionContext:
    return ActionContext(
        agent_name="admin-agent",
        tool_name="delete_database",
        tool_args={"db_name": "staging"},
        user_id="user-1",
        has_human_approval=True,
        timestamp=_ts(),
    )
