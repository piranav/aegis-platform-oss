"""Anthropic Messages API action classifier (tool_use structured output)."""

from __future__ import annotations

from anthropic import AsyncAnthropic

from aegis.classifiers.base import (
    CLASSIFIER_SYSTEM_PROMPT,
    ActionClassification,
    CachingActionClassifier,
    build_classifier_user_prompt,
)
from aegis.types import ActionContext

DEFAULT_ANTHROPIC_CLASSIFIER_MODEL = "claude-sonnet-4-6"

CLASSIFICATION_TOOL_NAME = "submit_action_classification"


class AnthropicActionClassifier(CachingActionClassifier):
    """Classifies tool calls via Claude tool_use with a JSON-shaped schema."""

    signal_name = "anthropic"

    def __init__(
        self,
        model: str = DEFAULT_ANTHROPIC_CLASSIFIER_MODEL,
        cache_ttl: float = 3600.0,
        *,
        client: AsyncAnthropic | None = None,
        api_key: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        super().__init__(cache_ttl=cache_ttl)
        self._client = client or AsyncAnthropic(api_key=api_key)
        self._model = model
        self._max_tokens = max_tokens

    async def _call_llm(self, ctx: ActionContext) -> ActionClassification:
        user_prompt = build_classifier_user_prompt(ctx)
        schema = ActionClassification.model_json_schema()
        tools = [
            {
                "name": CLASSIFICATION_TOOL_NAME,
                "description": (
                    "Submit the governance classification for this tool call. "
                    "Always call this tool with a complete classification."
                ),
                "input_schema": schema,
            }
        ]
        message = await self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            system=CLASSIFIER_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
            tools=tools,
            tool_choice={"type": "tool", "name": CLASSIFICATION_TOOL_NAME},
        )
        if message.stop_reason != "tool_use":
            msg = f"Expected tool_use from classifier, got stop_reason={message.stop_reason!r}"
            raise RuntimeError(msg)

        for block in message.content:
            if block.type == "tool_use" and block.name == CLASSIFICATION_TOOL_NAME:
                return ActionClassification.model_validate(block.input)

        msg = f"No {CLASSIFICATION_TOOL_NAME} tool_use block in response"
        raise RuntimeError(msg)
