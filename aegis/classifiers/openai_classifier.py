"""OpenAI Responses API action classifier."""

from __future__ import annotations

from openai import AsyncOpenAI

from aegis.classifiers import signals
from aegis.classifiers.base import (
    CLASSIFIER_SYSTEM_PROMPT,
    ActionClassification,
    CachingActionClassifier,
    build_classifier_user_prompt,
)
from aegis.types import ActionContext

DEFAULT_OPENAI_CLASSIFIER_MODEL = "gpt-6-luna"
# Reasoning models are slow by default; a per-tool-call classifier runs without it.
DEFAULT_REASONING_EFFORT = "none"


class OpenAIActionClassifier(CachingActionClassifier):
    """Classifies tool calls using OpenAI structured output (responses.parse)."""

    signal_name = "openai"

    def __init__(
        self,
        model: str = DEFAULT_OPENAI_CLASSIFIER_MODEL,
        cache_ttl: float = 3600.0,
        *,
        client: AsyncOpenAI | None = None,
        api_key: str | None = None,
        reasoning_effort: str | None = DEFAULT_REASONING_EFFORT,
        timeout: float | None = None,
    ) -> None:
        super().__init__(cache_ttl=cache_ttl)
        self._client = client or AsyncOpenAI(api_key=api_key, timeout=timeout)
        self._model = model
        # Older chat models (gpt-4.x) reject the reasoning parameter.
        self._reasoning_effort = reasoning_effort if _is_reasoning_model(model) else None

    async def _call_llm(self, ctx: ActionContext) -> ActionClassification:
        user_prompt = build_classifier_user_prompt(ctx)
        extra = {"reasoning": {"effort": self._reasoning_effort}} if self._reasoning_effort else {}
        response = await self._client.responses.parse(
            model=self._model,
            instructions=CLASSIFIER_SYSTEM_PROMPT,
            input=user_prompt,
            text_format=ActionClassification,
            **extra,
        )
        usage = getattr(response, "usage", None)
        signals.record(
            model=self._model,
            reasoning_effort=self._reasoning_effort,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
        )
        return response.output_parsed


def _is_reasoning_model(model: str) -> bool:
    return model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))
