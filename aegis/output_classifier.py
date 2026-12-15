"""LLM-based output classifier for tool result content analysis.

Scans the RETURN VALUE of a tool call for PII/PHI leakage, credential
exposure, and other policy-violating data.  Uses the same pluggable
structured-output pattern as the action classifiers but with a
result-focused system prompt and no caching (result content varies per call).
"""

from __future__ import annotations

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from aegis.types import ResultClassification, ToolResultContext

OUTPUT_CLASSIFIER_SYSTEM_PROMPT = """\
You are a data-safety classifier analyzing the RETURN VALUE of an AI agent's \
tool call.  Your job is to identify what sensitive data is present in the \
result — not what was requested.

DETECTION CATEGORIES:

1. PII (Personally Identifiable Information)
   - Full names combined with other identifiers
   - Email addresses, phone numbers
   - Physical / mailing addresses
   - Dates of birth

2. PHI (Protected Health Information)
   - Medical diagnoses, conditions, symptoms
   - Medications, prescriptions, dosages
   - Lab results, vital signs
   - Treatment plans, clinical notes
   - Insurance or provider identifiers tied to a patient

3. Credentials / Secrets / credential-like regulated identifiers
   - API keys (e.g. sk-..., AKIA..., ghp_..., xoxb-...)
   - Tokens (JWT, OAuth bearer tokens, session tokens)
   - Passwords, passphrases, private keys
   - Database connection strings with embedded passwords
   - Cloud access keys or service-account JSON
   - Government identifiers used for identity verification:
     Social Security Numbers (SSN), national IDs, passport numbers,
     driver license numbers, taxpayer IDs

4. Data categories (free-form list)
   - Tag every distinct category found, e.g. ["email", "ssn", "diagnosis"]

RULES:
1. Analyse ONLY the tool result content provided — do not speculate.
2. A single field like "name" alone is low risk; "name + SSN" or "name + email" \
is PII.
3. If credentials or credential-like regulated identifiers appear anywhere in
the result, flag contains_credentials = true.
4. PHI implies PII (if PHI is true, PII should also be true).
5. SSNs, national IDs, passport numbers, driver license numbers, and taxpayer
IDs are also PII, so flag contains_pii = true for those values.
6. Provide a brief risk_assessment summarising the exposure severity.
7. When uncertain, err on the side of flagging (conservative / safe).
"""


class OutputClassifier:
    """Classifies tool result content for sensitive data exposure."""

    def __init__(self, model: str = "gpt-4.1-nano", api_key: str | None = None):
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = model

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification:
        """Classify a tool's return value for sensitive content."""
        user_prompt = (
            f"Tool: {ctx.action_context.tool_name}\n"
            f"Agent: {ctx.action_context.agent_name}\n"
            f"Tool arguments: {ctx.action_context.tool_args}\n"
            f"--- TOOL RESULT ---\n{ctx.result}\n--- END RESULT ---"
        )

        response = await self._client.responses.parse(
            model=self._model,
            instructions=OUTPUT_CLASSIFIER_SYSTEM_PROMPT,
            input=user_prompt,
            text_format=ResultClassification,
        )
        return response.output_parsed


class AnthropicOutputClassifier:
    """Classifies tool result content with Claude tool_use structured output."""

    def __init__(
        self,
        model: str = "claude-sonnet-4-6",
        api_key: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        self._client = AsyncAnthropic(api_key=api_key)
        self._model = model
        self._max_tokens = max_tokens

    async def classify_result(self, ctx: ToolResultContext) -> ResultClassification:
        user_prompt = (
            f"Tool: {ctx.action_context.tool_name}\n"
            f"Agent: {ctx.action_context.agent_name}\n"
            f"Tool arguments: {ctx.action_context.tool_args}\n"
            f"--- TOOL RESULT ---\n{ctx.result}\n--- END RESULT ---"
        )
        tool_name = "submit_result_classification"
        message = await self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            system=OUTPUT_CLASSIFIER_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
            tools=[
                {
                    "name": tool_name,
                    "description": "Submit the result data-safety classification.",
                    "input_schema": ResultClassification.model_json_schema(),
                }
            ],
            tool_choice={"type": "tool", "name": tool_name},
        )
        if message.stop_reason != "tool_use":
            raise RuntimeError(
                f"Expected tool_use from output classifier, got {message.stop_reason!r}"
            )
        for block in message.content:
            if block.type == "tool_use" and block.name == tool_name:
                return ResultClassification.model_validate(block.input)
        raise RuntimeError(f"No {tool_name} tool_use block in response")


def create_output_classifier(
    *,
    provider: str,
    model: str | None,
    api_key: str | None,
    semantic: str = "auto",
    typesafe_api_key: str | None = None,
    typesafe_model: str = "jev-latest",
):
    """Build the layered result screener: deterministic detectors plus a semantic layer.

    ``semantic`` selects the second layer: ``llm`` (OpenAI or Anthropic, per
    ``provider``), ``typesafe`` (Jev), ``none``, or ``auto``: Jev when actions are classified
    by Jev, nothing for the offline ``pattern`` classifier, otherwise the LLM.
    """

    from aegis.result_screening import LayeredResultClassifier

    if semantic == "auto":
        semantic = {"pattern": "none", "jev": "typesafe"}.get(provider, "llm")
    if semantic == "none":
        return LayeredResultClassifier()
    if semantic == "typesafe":
        from aegis.result_screening.typesafe import JevResultClassifier

        return LayeredResultClassifier(
            semantic=JevResultClassifier(typesafe_api_key or "", model=typesafe_model)
        )
    return LayeredResultClassifier(semantic=_llm_output_classifier(provider, model, api_key))


def _llm_output_classifier(provider: str, model: str | None, api_key: str | None):
    if provider == "anthropic":
        resolved_model = model if model and not model.startswith("gpt-") else "claude-sonnet-4-6"
        return AnthropicOutputClassifier(model=resolved_model, api_key=api_key)
    return OutputClassifier(model=model or "gpt-4.1-nano", api_key=api_key)
