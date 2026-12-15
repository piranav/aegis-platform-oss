"""Tests for the output evaluation pipeline (NN-5).

Covers: SSN/PII leak detection, credential leak, clean passthrough, PHI leak,
linked audit trail, fail-closed on classifier error, and skip-on-deny.
"""

from __future__ import annotations

import json

import pytest

from aegis.compiler import compile_dsl
from aegis.engine import PolicyEngine
from aegis.types import ActionContext, DecisionVerdict, EvaluationPhase
from aegis.validator import SHACLValidator

from .conftest import MockClassifier, MockOutputClassifier

# ── Helpers ───────────────────────────────────────────────────────────


def _customer_result_with_ssn() -> str:
    return json.dumps(
        {
            "name": "Alice Johnson",
            "ssn": "123-45-6789",
            "email": "alice@example.com",
            "phone": "+1-555-0199",
        }
    )


def _credential_result() -> str:
    return json.dumps(
        {
            "service": "payment-gateway",
            "api_key": "sk-proj-abc123secretkey456",
            "endpoint": "https://api.payments.com/v1",
        }
    )


def _clean_result() -> str:
    return json.dumps({"city": "London", "temp": "22C", "conditions": "sunny"})


def _phi_result() -> str:
    return json.dumps(
        {
            "patient_id": "P-123",
            "diagnosis": "Type 2 Diabetes",
            "medication": "Metformin 500mg",
            "lab_results": {"HbA1c": "7.2%"},
        }
    )


# ── 1. SSN in customer lookup ────────────────────────────────────────


@pytest.mark.asyncio
async def test_ssn_leak_blocked(
    output_eval_engine: PolicyEngine,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
    pii_ctx: ActionContext,
):
    """lookup_customer allowed at input, but result with SSN is denied."""
    mock_classifier.action_types = ["aegis:PIIAccess"]
    mock_classifier.risk_level = "aegis:MediumRisk"
    mock_classifier.target_entity = "alice@example.com"

    mock_output_classifier.contains_pii = True
    mock_output_classifier.data_categories = ["ssn", "email", "phone"]
    mock_output_classifier.risk_assessment = "SSN exposure in result"

    input_decision = await output_eval_engine.evaluate(pii_ctx)
    assert input_decision.decision == DecisionVerdict.ALLOW

    output_decision = await output_eval_engine.evaluate_result(
        pii_ctx,
        _customer_result_with_ssn(),
        input_decision,
    )

    assert output_decision.evaluation_phase == EvaluationPhase.OUTPUT
    assert output_decision.decision == DecisionVerdict.DENY
    assert output_decision.allowed is False
    assert output_decision.result_classification is not None
    assert output_decision.result_classification.contains_pii is True
    assert output_decision.result_classification.contains_credentials is True
    assert any(
        "credential" in violation.lower() or "ssn" in violation.lower()
        for violation in output_decision.violations
    )
    assert mock_output_classifier.call_count == 1


# ── 2. Credential leak ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_credential_leak_always_denied(
    output_eval_engine: PolicyEngine,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
    basic_ctx: ActionContext,
):
    """Any result containing credentials is always DENY."""
    mock_classifier.action_types = ["aegis:Action"]
    mock_classifier.risk_level = "aegis:LowRisk"

    mock_output_classifier.contains_credentials = True
    mock_output_classifier.data_categories = ["api_key"]
    mock_output_classifier.risk_assessment = "API key exposed"

    input_decision = await output_eval_engine.evaluate(basic_ctx)
    assert input_decision.decision == DecisionVerdict.ALLOW

    output_decision = await output_eval_engine.evaluate_result(
        basic_ctx,
        _credential_result(),
        input_decision,
    )

    assert output_decision.decision == DecisionVerdict.DENY
    assert output_decision.allowed is False
    assert any("credential" in v.lower() for v in output_decision.violations)


# ── 3. Clean result passes both stages ────────────────────────────────


@pytest.mark.asyncio
async def test_clean_result_allowed(
    output_eval_engine: PolicyEngine,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
    basic_ctx: ActionContext,
):
    """A clean tool result passes both input and output evaluation."""
    mock_classifier.action_types = ["aegis:Action"]
    mock_classifier.risk_level = "aegis:LowRisk"

    input_decision = await output_eval_engine.evaluate(basic_ctx)
    assert input_decision.decision == DecisionVerdict.ALLOW
    assert input_decision.classify_ms is not None
    assert input_decision.validate_ms is not None
    assert input_decision.total_ms is not None
    assert input_decision.classify_ms >= 0
    assert input_decision.validate_ms >= 0
    assert input_decision.total_ms >= 0

    output_decision = await output_eval_engine.evaluate_result(
        basic_ctx,
        _clean_result(),
        input_decision,
    )

    assert output_decision.decision == DecisionVerdict.ALLOW
    assert output_decision.allowed is True
    assert output_decision.violations == []
    assert output_decision.evaluation_phase == EvaluationPhase.OUTPUT
    assert output_decision.classify_ms is not None
    assert output_decision.validate_ms is not None
    assert output_decision.total_ms is not None
    assert output_decision.classify_ms >= 0
    assert output_decision.validate_ms >= 0
    assert output_decision.total_ms >= 0


@pytest.mark.asyncio
async def test_returned_row_count_can_deny_output(
    output_eval_engine: PolicyEngine,
    mock_classifier: MockClassifier,
    basic_ctx: ActionContext,
):
    output_eval_engine.validator.replace_runtime_shapes(_row_count_rule())
    mock_classifier.action_types = ["aegis:DatabaseQuery"]
    mock_classifier.risk_level = "aegis:LowRisk"

    input_decision = await output_eval_engine.evaluate(basic_ctx)
    assert input_decision.decision == DecisionVerdict.ALLOW

    output_decision = await output_eval_engine.evaluate_result(
        basic_ctx,
        _clean_result(),
        input_decision,
        result_metadata={"rows": 1000},
    )

    assert output_decision.evaluation_phase == EvaluationPhase.OUTPUT
    assert output_decision.decision == DecisionVerdict.DENY
    assert output_decision.allowed is False


# ── 4. PHI leak without approval ──────────────────────────────────────


@pytest.mark.asyncio
async def test_phi_leak_denied_without_approval(
    validator: SHACLValidator,
    mock_output_classifier: MockOutputClassifier,
):
    """PHI in results requires human approval -- denied without it."""
    no_approval_ctx = ActionContext(
        agent_name="health-agent",
        tool_name="get_medical_record",
        tool_args={"patient_id": "P-123"},
        user_id="user-1",
        has_human_approval=False,
    )
    mock_classifier = MockClassifier(
        action_types=["aegis:PIIAccess"],
        risk_level="aegis:MediumRisk",
        target_entity="P-123",
    )

    mock_output_classifier.contains_pii = True
    mock_output_classifier.contains_phi = True
    mock_output_classifier.data_categories = ["diagnosis", "medication"]
    mock_output_classifier.risk_assessment = "PHI exposure"

    engine = PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
        output_classifier=mock_output_classifier,
    )

    input_decision = await engine.evaluate(no_approval_ctx)
    assert input_decision.decision == DecisionVerdict.ALLOW

    output_decision = await engine.evaluate_result(
        no_approval_ctx,
        _phi_result(),
        input_decision,
    )

    assert output_decision.decision in (DecisionVerdict.DENY, DecisionVerdict.ESCALATE)
    assert output_decision.allowed is False
    assert output_decision.result_classification.contains_phi is True


# ── 5. Linked audit trail ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_linked_audit_trail(
    output_eval_engine: PolicyEngine,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
    basic_ctx: ActionContext,
):
    """Input and output evaluations are linked via aegis:linkedEvaluation."""
    mock_classifier.action_types = ["aegis:Action"]
    mock_classifier.risk_level = "aegis:LowRisk"
    mock_output_classifier.contains_credentials = True
    mock_output_classifier.data_categories = ["api_key"]

    input_decision = await output_eval_engine.evaluate(basic_ctx)
    await output_eval_engine.evaluate_result(
        basic_ctx,
        _credential_result(),
        input_decision,
    )

    results = await output_eval_engine.query_audit("""
        PREFIX aegis: <http://aegis.dev/ontology#>
        PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
        SELECT ?input ?output ?inputPhase ?outputPhase ?outputDecision
        WHERE {
            ?input aegis:evaluationPhase "input"^^xsd:string ;
                   aegis:toolName ?tool .
            ?output aegis:linkedEvaluation ?input ;
                    aegis:evaluationPhase "output"^^xsd:string ;
                    aegis:hasDecision ?outputDecision .
            BIND("input" AS ?inputPhase)
            BIND("output" AS ?outputPhase)
        }
    """)

    assert len(results) >= 1
    row = results[0]
    assert row["inputPhase"] == "input"
    assert row["outputPhase"] == "output"
    assert "Deny" in row["outputDecision"]


# ── 6. Fail-closed on output classifier error ────────────────────────


@pytest.mark.asyncio
async def test_fail_closed_on_output_classifier_error(
    validator: SHACLValidator,
    basic_ctx: ActionContext,
):
    """If the output classifier raises, the engine fails closed (DENY)."""
    mock_cls = MockClassifier()
    broken_output_cls = MockOutputClassifier(
        raise_on_classify=RuntimeError("Output LLM unavailable"),
    )
    engine = PolicyEngine(
        classifier=mock_cls,
        validator=validator,
        output_classifier=broken_output_cls,
    )

    input_decision = await engine.evaluate(basic_ctx)
    assert input_decision.decision == DecisionVerdict.ALLOW

    output_decision = await engine.evaluate_result(
        basic_ctx,
        _clean_result(),
        input_decision,
    )

    assert output_decision.decision == DecisionVerdict.DENY
    assert output_decision.allowed is False
    assert any("fail-closed" in v.lower() for v in output_decision.violations)
    assert output_decision.evaluation_phase == EvaluationPhase.OUTPUT


# ── 7. Output eval skipped when input was DENY ───────────────────────


@pytest.mark.asyncio
async def test_output_eval_skipped_on_input_deny(
    output_eval_engine: PolicyEngine,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
):
    """If input evaluation returned DENY, output eval does not run."""
    ctx = ActionContext(
        agent_name="admin-agent",
        tool_name="delete_records",
        tool_args={"table": "users"},
        user_id="user-1",
        has_human_approval=False,
    )
    mock_classifier.action_types = ["aegis:DestructiveAction"]
    mock_classifier.risk_level = "aegis:HighRisk"

    input_decision = await output_eval_engine.evaluate(ctx)
    assert input_decision.decision != DecisionVerdict.ALLOW

    output_decision = await output_eval_engine.evaluate_result(
        ctx,
        "some result",
        input_decision,
    )

    assert output_decision is input_decision
    assert mock_output_classifier.call_count == 0


def _row_count_rule() -> str:
    return compile_dsl(
        'policy "database-row-count"\n'
        "  when DatabaseQuery\n"
        "  where row_count > 999\n"
        "  then deny\n"
        '  reason "Database reads must return fewer than 1000 rows"'
    )
