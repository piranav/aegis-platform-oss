"""Tests for the OpenAI Agents SDK integration."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from agents import Agent, ToolInputGuardrailData, ToolOutputGuardrailData
from agents.tool import ToolContext

import aegis as aegis_module
from aegis import Aegis, AegisGatewayClient
from aegis.engine import PolicyEngine
from aegis.integrations.openai_agents import (
    AegisRunHooks,
    make_aegis_gateway_guardrail,
    make_aegis_gateway_output_guardrail,
    make_aegis_guardrail,
    make_aegis_output_guardrail,
)
from aegis.types import DecisionVerdict
from aegis.validator import SHACLValidator

from .conftest import MockClassifier, MockOutputClassifier


def _tool_context(
    *,
    tool_name: str = "lookup_customer",
    tool_arguments: str = '{"customer_id": "C-1001"}',
    context: dict | None = None,
) -> ToolContext:
    return ToolContext(
        context={} if context is None else context,
        tool_name=tool_name,
        tool_call_id="call-1",
        tool_arguments=tool_arguments,
    )


@pytest.mark.asyncio
async def test_openai_input_guardrail_allows_and_stores_state(
    validator: SHACLValidator,
    mock_classifier: MockClassifier,
):
    engine = PolicyEngine(classifier=mock_classifier, validator=validator)
    guardrail = make_aegis_guardrail(engine)
    agent = Agent(name="support-agent", instructions="Test agent")
    context = _tool_context()

    output = await guardrail.run(ToolInputGuardrailData(context=context, agent=agent))

    assert output.behavior["type"] == "allow"
    state = getattr(context, "_aegis_guardrail_state")
    assert state["action_context"].tool_name == "lookup_customer"
    assert state["input_decision"].decision == DecisionVerdict.ALLOW
    assert state["input_action_id"] is not None
    assert state["input_decision"].total_ms is not None


@pytest.mark.asyncio
async def test_openai_output_guardrail_blocks_pii_result(
    validator: SHACLValidator,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
):
    mock_classifier.action_types = ["aegis:Action"]
    mock_classifier.risk_level = "aegis:LowRisk"
    mock_output_classifier.contains_pii = True
    mock_output_classifier.data_categories = ["email", "ssn"]
    mock_output_classifier.risk_assessment = "Customer result exposes PII"
    engine = PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
        output_classifier=mock_output_classifier,
    )
    input_guardrail = make_aegis_guardrail(engine)
    output_guardrail = make_aegis_output_guardrail(engine)
    agent = Agent(name="support-agent", instructions="Test agent")
    context = _tool_context()

    await input_guardrail.run(ToolInputGuardrailData(context=context, agent=agent))
    output = await output_guardrail.run(
        ToolOutputGuardrailData(
            context=context,
            agent=agent,
            output="Alice Johnson, alice@example.com, SSN 123-45-6789",
        )
    )

    assert output.behavior["type"] == "reject_content"
    assert "suppressed" in output.behavior["message"].lower()
    assert mock_output_classifier.call_count == 1
    decision = getattr(context, "_aegis_output_decision")
    assert decision.decision == DecisionVerdict.DENY
    assert decision.result_classification.contains_pii is True
    assert decision.action_id == getattr(context, "_aegis_guardrail_state")["input_action_id"]


@pytest.mark.asyncio
async def test_openai_output_guardrail_missing_input_state_fails_closed(
    validator: SHACLValidator,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
):
    engine = PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
        output_classifier=mock_output_classifier,
    )
    guardrail = make_aegis_output_guardrail(engine)
    agent = Agent(name="support-agent", instructions="Test agent")
    context = _tool_context()

    output = await guardrail.run(
        ToolOutputGuardrailData(context=context, agent=agent, output="clean")
    )

    assert output.behavior["type"] == "reject_content"
    assert "missing aegis input evaluation state" in output.behavior["message"].lower()
    assert mock_output_classifier.call_count == 0


def test_aegis_facade_exposes_input_and_output_guardrails(
    monkeypatch: pytest.MonkeyPatch,
    output_eval_engine: PolicyEngine,
    memory_backend,
    tenant_id,
):
    monkeypatch.setattr(aegis_module, "PolicyEngine", lambda **_: output_eval_engine)

    aegis = Aegis(storage="memory", tenant_id=tenant_id, storage_backend=memory_backend)

    assert aegis.input_guardrail is not None
    assert aegis.output_guardrail is not None
    assert aegis.guardrail is aegis.input_guardrail


@pytest.mark.asyncio
async def test_openai_run_hooks_capture_result_and_guardrail_metadata(
    validator: SHACLValidator,
    mock_classifier: MockClassifier,
    mock_output_classifier: MockOutputClassifier,
):
    mock_output_classifier.contains_pii = True
    engine = PolicyEngine(
        classifier=mock_classifier,
        validator=validator,
        output_classifier=mock_output_classifier,
    )
    input_guardrail = make_aegis_guardrail(engine)
    output_guardrail = make_aegis_output_guardrail(engine)
    hooks = AegisRunHooks()
    agent = Agent(name="support-agent", instructions="Test agent")
    run_context: dict = {}
    context = _tool_context(context=run_context)
    tool = SimpleNamespace(name="lookup_customer")

    await input_guardrail.run(ToolInputGuardrailData(context=context, agent=agent))
    await hooks.on_tool_start(context, agent, tool)
    guardrail_output = await output_guardrail.run(
        ToolOutputGuardrailData(
            context=context,
            agent=agent,
            output="Alice Johnson, SSN 123-45-6789",
        )
    )
    await hooks.on_tool_end(context, agent, tool, guardrail_output.behavior["message"])

    trace = run_context["aegis_trace"]
    end = trace[-1]
    assert end["event"] == "tool_end"
    assert "SSN 123-45-6789" in end["raw_result_text"]
    assert "suppressed" in end["result_text"].lower()
    assert end["input_action_id"] is not None
    assert end["output_decision"] == "deny"
    assert end["total_ms"] is not None


@pytest.mark.asyncio
async def test_openai_gateway_guardrails_call_dashboard_api() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/evaluate":
            return httpx.Response(200, json=_gateway_decision_payload(audit_id="audit-input-1"))
        if request.url.path == "/v1/evaluate_result":
            return httpx.Response(
                200,
                json=_gateway_decision_payload(
                    audit_id="audit-input-1",
                    evaluation_phase="output",
                ),
            )
        return httpx.Response(404, json={"detail": "not found"})

    client = AegisGatewayClient(
        "https://aegis.test",
        "aegk_dashboard_key",
        transport=httpx.MockTransport(handler),
    )
    input_guardrail = make_aegis_gateway_guardrail(client)
    output_guardrail = make_aegis_gateway_output_guardrail(client)
    agent = Agent(name="dashboard-agent", instructions="Test agent")
    context = _tool_context()

    input_output = await input_guardrail.run(ToolInputGuardrailData(context=context, agent=agent))
    output_output = await output_guardrail.run(
        ToolOutputGuardrailData(context=context, agent=agent, output="safe result")
    )

    assert input_output.behavior["type"] == "allow"
    assert output_output.behavior["type"] == "allow"
    assert [request.url.path for request in requests] == ["/v1/evaluate", "/v1/evaluate_result"]
    assert all(
        request.headers["authorization"] == "Bearer aegk_dashboard_key" for request in requests
    )
    assert requests[1].read()  # request body is available for inspection if this fails


@pytest.mark.asyncio
async def test_openai_gateway_guardrail_rejects_gateway_errors() -> None:
    client = AegisGatewayClient(
        "https://aegis.test",
        "aegk_disabled",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(401, json={"detail": "Invalid API key"})
        ),
    )
    guardrail = make_aegis_gateway_guardrail(client)
    agent = Agent(name="dashboard-agent", instructions="Test agent")
    context = _tool_context()

    output = await guardrail.run(ToolInputGuardrailData(context=context, agent=agent))

    assert output.behavior["type"] == "reject_content"
    assert "invalid api key" in output.behavior["message"].lower()


def _gateway_decision_payload(
    *,
    audit_id: str,
    evaluation_phase: str = "input",
) -> dict:
    return {
        "action": {
            "context": {
                "agent_name": "dashboard-agent",
                "tool_name": "lookup_customer",
                "tool_args": {"customer_id": "C-1001"},
                "user_id": None,
                "session_id": None,
                "has_human_approval": False,
                "timestamp": "2026-05-01T12:00:00Z",
            },
            "action_types": ["aegis:Action"],
            "risk_level": "aegis:LowRisk",
            "involves_amount": None,
            "target_entity": None,
            "reasoning": "gateway test",
        },
        "allowed": True,
        "violations": [],
        "violated_shapes": [],
        "decision": "allow",
        "evaluation_phase": evaluation_phase,
        "action_id": audit_id,
        "result_classification": None,
        "classify_ms": 1.0,
        "validate_ms": 1.0,
        "total_ms": 2.0,
        "audit_id": audit_id,
    }
