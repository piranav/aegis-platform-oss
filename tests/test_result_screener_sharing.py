"""Per-agent engines check tool results with the organization's full screener settings.

Production ran with Jev (TypeSafe) classification. Each evaluation builds a per-agent
engine, which created its own result screener without the TypeSafe key, so every result
check failed in about a millisecond and was recorded only as "Output classification
unavailable -- fail-closed".
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from aegis.engine import PolicyEngine, failure_cause
from aegis.kernel.service import Kernel
from aegis.result_screening.typesafe import JevResultClassifier
from aegis.storage.memory import MemoryBackend
from aegis.types import ActionContext, ClassifiedAction, DecisionVerdict, GovernanceDecision

from .conftest import MockClassifier


def _org_engine(tenant):
    return PolicyEngine(
        classifier=MockClassifier(),
        classifier_provider="jev",
        output_semantic_classifier="auto",
        typesafe_api_key="apik_test_key",
        typesafe_model="jev-1.13.0",
        storage_backend=MemoryBackend(),
        tenant_id=tenant,
    )


@pytest.mark.asyncio
async def test_per_agent_engines_share_the_organizations_jev_screener() -> None:
    tenant = uuid4()
    base = _org_engine(tenant)
    base.storage_backend.seed_tenant_from_files(tenant)

    class Provider:
        async def get_engine(self, org_id, revision=None):
            return base

    class Session:
        async def get(self, *_args):
            return None

    kernel = SimpleNamespace(
        engine_provider=Provider(),
        session=Session(),
        org_id=tenant,
        context=SimpleNamespace(revision=1),
        rate_limiter=None,
    )
    agent = SimpleNamespace(id=uuid4(), unit_id=uuid4(), owner_id=None)
    first = await Kernel.build_engine(kernel, agent, "", [])
    second = await Kernel.build_engine(kernel, agent, "", [])

    screener = first.output_classifier  # raised "A TypeSafe API key is required" before
    assert isinstance(screener.semantic, JevResultClassifier)
    assert second.output_classifier is screener is base.output_classifier


@pytest.mark.asyncio
async def test_a_result_check_that_cannot_run_records_why() -> None:
    tenant = uuid4()
    storage = MemoryBackend()
    storage.seed_tenant_from_files(tenant)

    class Broken:
        async def classify_result(self, _ctx):
            raise ValueError("A TypeSafe API key is required for the Jev classifier")

    engine = PolicyEngine(
        classifier=MockClassifier(),
        output_classifier=Broken(),
        storage_backend=storage,
        tenant_id=tenant,
    )
    ctx = ActionContext(agent_name="codex", tool_name="Bash", tool_args={})
    allowed = GovernanceDecision(
        action=ClassifiedAction(
            context=ctx, action_types=["aegis:Action"], risk_level="aegis:LowRisk"
        ),
        allowed=True,
        action_id="audit-1",
    )
    decision = await engine.evaluate_result(ctx, "ok", allowed)

    assert decision.decision == DecisionVerdict.DENY
    assert decision.violations == ["Output classification unavailable -- fail-closed"]
    assert decision.result_classification.reasoning == (
        "Cause: ValueError: A TypeSafe API key is required for the Jev classifier"
    )


def test_failure_causes_never_carry_keys() -> None:
    cause = failure_cause(
        RuntimeError("401 for sk-proj-abc123456 Bearer apik_secret_value, key sk-inval****0000.")
    )
    assert "abc123456" not in cause and "apik_secret_value" not in cause
    assert "sk-inval" not in cause
    assert cause.startswith("RuntimeError: 401 for [redacted]")
