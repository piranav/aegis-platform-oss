"""Tool input/output guardrails for the OpenAI Agents SDK.

The guardrails intercept function-tool invocations, run them through the Aegis
governance pipeline, and either allow or reject the call/result.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from agents import (
    ToolGuardrailFunctionOutput,
    ToolInputGuardrailData,
    ToolOutputGuardrailData,
    tool_input_guardrail,
    tool_output_guardrail,
)

from aegis.types import ActionContext, GovernanceDecision, ResultClassification

if TYPE_CHECKING:
    from aegis.engine import PolicyEngine

logger = logging.getLogger(__name__)

UserIdResolver = Callable[[ToolInputGuardrailData], str | None]
_STATE_ATTR = "_aegis_guardrail_state"
_RAW_RESULT_ATTR = "_aegis_raw_tool_result"
_OUTPUT_DECISION_ATTR = "_aegis_output_decision"


def make_aegis_guardrail(
    engine: PolicyEngine,
    *,
    user_id_resolver: UserIdResolver | None = None,
):
    """Create a tool input guardrail bound to a governance engine.

    Parameters
    ----------
    engine:
        The ``PolicyEngine`` instance that runs classify -> validate -> audit.
    user_id_resolver:
        Optional callback to extract an authenticated user ID from the
        guardrail data.  Receives ``ToolInputGuardrailData`` and should
        return a user-id string or ``None``.
    """

    @tool_input_guardrail(name="aegis-governance")
    async def aegis_check(data: ToolInputGuardrailData) -> ToolGuardrailFunctionOutput:
        ctx = _build_action_context(data, user_id_resolver)
        decision = await engine.evaluate(ctx)
        _store_input_state(data.context, ctx, decision)

        info = _decision_info(decision)

        if decision.allowed:
            return ToolGuardrailFunctionOutput.allow(output_info=info)

        violation_summary = "; ".join(decision.violations[:3])

        return ToolGuardrailFunctionOutput.reject_content(
            message=f"[AEGIS] {decision.decision.value.upper()}: {violation_summary}",
            output_info=info,
        )

    return aegis_check


def make_aegis_output_guardrail(
    engine: PolicyEngine,
    *,
    user_id_resolver: UserIdResolver | None = None,
):
    """Create a tool output guardrail bound to a governance engine.

    The output guardrail is designed to be paired with
    :func:`make_aegis_guardrail`.  The input guardrail stores the approved
    action decision on the OpenAI SDK ``ToolContext``; this guardrail reads it
    after tool execution and evaluates the actual tool result.
    """

    @tool_output_guardrail(name="aegis-result-governance")
    async def aegis_output_check(
        data: ToolOutputGuardrailData,
    ) -> ToolGuardrailFunctionOutput:
        state = getattr(data.context, _STATE_ATTR, None)
        result_text = _safe_text(data.output)
        setattr(data.context, _RAW_RESULT_ATTR, result_text)

        if state is None:
            info = {
                "decision": "deny",
                "phase": "output",
                "violations": ["Missing Aegis input evaluation state -- fail-closed"],
            }
            return ToolGuardrailFunctionOutput.reject_content(
                message=(
                    "[AEGIS] DENY: Missing Aegis input evaluation state -- tool result suppressed."
                ),
                output_info=info,
            )

        ctx = state["action_context"]
        if user_id_resolver and ctx.user_id is None:
            resolved_user_id = user_id_resolver(data)
            if resolved_user_id is not None:
                ctx.user_id = resolved_user_id

        input_decision = state["input_decision"]
        output_decision = await engine.evaluate_result(
            ctx,
            result_text,
            input_decision,
            result_metadata={
                "tool_call_id": getattr(data.context, "tool_call_id", None),
                "tool_name": getattr(data.context, "tool_name", None),
            },
        )
        setattr(data.context, _OUTPUT_DECISION_ATTR, output_decision)

        info = _decision_info(output_decision)
        info["input_action_id"] = state.get("input_action_id")

        if output_decision.allowed:
            return ToolGuardrailFunctionOutput.allow(output_info=info)

        return ToolGuardrailFunctionOutput.reject_content(
            message=f"{_format_reason(output_decision)} Tool result suppressed by Aegis.",
            output_info=info,
        )

    return aegis_output_check


def _build_action_context(
    data: ToolInputGuardrailData,
    user_id_resolver: UserIdResolver | None,
) -> ActionContext:
    user_id = user_id_resolver(data) if user_id_resolver else None
    return ActionContext(
        agent_name=data.agent.name,
        tool_name=data.context.tool_name,
        tool_args=_parse_tool_args(data.context.tool_arguments),
        user_id=user_id,
    )


def _parse_tool_args(raw_args: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return {"_raw": raw_args}
    return parsed if isinstance(parsed, dict) else {"_value": parsed}


def _store_input_state(
    tool_context: Any,
    ctx: ActionContext,
    decision: GovernanceDecision,
) -> None:
    setattr(
        tool_context,
        _STATE_ATTR,
        {
            "action_context": ctx,
            "input_decision": decision,
            "input_action_id": decision.action_id,
        },
    )


def _decision_info(decision: GovernanceDecision) -> dict[str, Any]:
    info: dict[str, Any] = {
        "classification": decision.action.action_types,
        "risk": decision.action.risk_level,
        "decision": decision.decision.value,
        "phase": decision.evaluation_phase.value,
        "action_id": decision.action_id,
        "classify_ms": decision.classify_ms,
        "validate_ms": decision.validate_ms,
        "total_ms": decision.total_ms,
    }
    if decision.violations:
        info["violations"] = decision.violations
    if decision.violated_shapes:
        info["shapes"] = decision.violated_shapes
    if decision.result_classification is not None:
        info["result_classification"] = _result_classification_info(decision.result_classification)
    return info


def _result_classification_info(classification: ResultClassification) -> dict[str, Any]:
    return {
        "contains_pii": classification.contains_pii,
        "contains_phi": classification.contains_phi,
        "contains_credentials": classification.contains_credentials,
        "data_categories": classification.data_categories,
        "risk_assessment": classification.risk_assessment,
        "reasoning": classification.reasoning,
    }


def _format_reason(decision: GovernanceDecision) -> str:
    violations = "; ".join(decision.violations[:3]) or decision.decision.value
    return f"[AEGIS] {decision.decision.value.upper()}: {violations}"


def _safe_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):
        return str(value)
