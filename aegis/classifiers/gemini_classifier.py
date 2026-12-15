"""Google Gemini action classifier (JSON schema structured output)."""

from __future__ import annotations

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - exercised only when optional SDK is absent.

    class _MissingGenAI:
        class Client:
            def __init__(self, *args, **kwargs):
                self.aio = None

    class _MissingTypes:
        class GenerateContentConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

    genai = _MissingGenAI()
    types = _MissingTypes()

from aegis.classifiers.base import (
    CLASSIFIER_SYSTEM_PROMPT,
    ActionClassification,
    CachingActionClassifier,
    build_classifier_user_prompt,
)
from aegis.types import ActionContext

DEFAULT_GEMINI_CLASSIFIER_MODEL = "gemini-2.5-flash"


class GeminiActionClassifier(CachingActionClassifier):
    """Classifies tool calls using Gemini JSON / Pydantic response_schema."""

    signal_name = "gemini"

    def __init__(
        self,
        model: str = DEFAULT_GEMINI_CLASSIFIER_MODEL,
        cache_ttl: float = 3600.0,
        *,
        client: genai.Client | None = None,
    ) -> None:
        super().__init__(cache_ttl=cache_ttl)
        self._client = client or genai.Client()
        self._model = model

    async def _call_llm(self, ctx: ActionContext) -> ActionClassification:
        user_prompt = build_classifier_user_prompt(ctx)
        config = types.GenerateContentConfig(
            system_instruction=CLASSIFIER_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=ActionClassification,
        )
        response = await self._client.aio.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=config,
        )
        text = response.text
        if not text:
            msg = "Empty response from Gemini classifier"
            raise RuntimeError(msg)
        return ActionClassification.model_validate_json(text)
