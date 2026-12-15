"""Provider-agnostic LLM action classifiers (OpenAI, Anthropic, Gemini)."""

from __future__ import annotations

import os
from typing import Literal

from aegis.classifiers.base import (
    CLASSIFIER_SYSTEM_PROMPT,
    ActionClassification,
    CacheEntry,
    CachingActionClassifier,
    build_classifier_user_prompt,
    cache_key,
    reverse_map_float,
    reverse_map_str,
)

ClassifierProvider = Literal["auto", "openai", "anthropic", "gemini", "pattern", "jev"]
DEFAULT_ANTHROPIC_CLASSIFIER_MODEL = "claude-sonnet-4-6"
DEFAULT_OPENAI_CLASSIFIER_MODEL = "gpt-6-luna"
DEFAULT_GEMINI_CLASSIFIER_MODEL = "gemini-2.5-flash"


def gemini_api_key_configured() -> bool:
    """True if the Gemini client can resolve an API key from the environment."""
    return bool(os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY"))


def create_action_classifier(
    provider: ClassifierProvider,
    *,
    classifier_model: str | None = None,
    api_key: str | None = None,
    cache_ttl: float = 3600.0,
) -> CachingActionClassifier:
    """Construct an action classifier for the given provider.

    ``auto`` picks the first available backend: Anthropic, then OpenAI, then
    Gemini, based on environment API keys.

    Raises:
        ValueError: If a specific provider is requested but its API key is missing,
            or if ``auto`` finds no configured keys.
    """
    if provider == "auto":
        return create_action_classifier_auto(
            classifier_model=classifier_model,
            api_key=api_key,
            cache_ttl=cache_ttl,
        )
    if provider == "pattern":
        from aegis.classifiers.pattern_classifier import PatternActionClassifier

        return PatternActionClassifier(cache_ttl=cache_ttl)
    if provider == "jev":
        key = api_key or os.environ.get("TYPESAFE_API_KEY")
        if not key:
            msg = "TYPESAFE_API_KEY is not set (required for classifier_provider='jev')"
            raise ValueError(msg)
        from aegis.classifiers.jev_classifier import DEFAULT_MODEL, JevActionClassifier

        fallback = _fallback_classifier(cache_ttl)
        jev = JevActionClassifier(
            key,
            model=classifier_model or os.environ.get("AEGIS_TYPESAFE_MODEL") or DEFAULT_MODEL,
            cache_ttl=cache_ttl,
            # With a fallback, give up on Jev quickly rather than stall the agent.
            **({"timeout": 3.0, "max_attempts": 2} if fallback else {}),
        )
        if fallback is None:
            return jev
        from aegis.classifiers.fallback import FallbackActionClassifier

        return FallbackActionClassifier(jev, fallback)
    if provider == "anthropic":
        if not (api_key or os.environ.get("ANTHROPIC_API_KEY")):
            msg = "ANTHROPIC_API_KEY is not set (required for classifier_provider='anthropic')"
            raise ValueError(msg)
        from aegis.classifiers.anthropic_classifier import AnthropicActionClassifier

        return AnthropicActionClassifier(
            model=classifier_model or DEFAULT_ANTHROPIC_CLASSIFIER_MODEL,
            cache_ttl=cache_ttl,
            api_key=api_key,
        )
    if provider == "openai":
        if not (api_key or os.environ.get("OPENAI_API_KEY")):
            msg = "OPENAI_API_KEY is not set (required for classifier_provider='openai')"
            raise ValueError(msg)
        from aegis.classifiers.openai_classifier import OpenAIActionClassifier

        return OpenAIActionClassifier(
            model=classifier_model or DEFAULT_OPENAI_CLASSIFIER_MODEL,
            cache_ttl=cache_ttl,
            api_key=api_key,
        )
    if provider == "gemini":
        if not gemini_api_key_configured():
            msg = (
                "GOOGLE_API_KEY or GEMINI_API_KEY is not set "
                "(required for classifier_provider='gemini')"
            )
            raise ValueError(msg)
        from aegis.classifiers.gemini_classifier import GeminiActionClassifier

        return GeminiActionClassifier(
            model=classifier_model or DEFAULT_GEMINI_CLASSIFIER_MODEL,
            cache_ttl=cache_ttl,
        )
    msg = f"Unknown classifier_provider: {provider!r}"
    raise ValueError(msg)


def _fallback_classifier(cache_ttl: float):
    """Second classifier for when the primary fails: AEGIS_CLASSIFIER_FALLBACK=openai|none.

    Defaults to OpenAI when OPENAI_API_KEY is set.
    """
    choice = os.environ.get("AEGIS_CLASSIFIER_FALLBACK", "openai").strip().lower()
    if choice in {"", "none"}:
        return None
    if choice != "openai":
        raise ValueError(f"Unsupported AEGIS_CLASSIFIER_FALLBACK: {choice!r}")
    if not os.environ.get("OPENAI_API_KEY"):
        return None
    from aegis.classifiers.openai_classifier import OpenAIActionClassifier

    return OpenAIActionClassifier(
        model=os.environ.get("AEGIS_CLASSIFIER_FALLBACK_MODEL") or DEFAULT_OPENAI_CLASSIFIER_MODEL,
        cache_ttl=cache_ttl,
        timeout=10.0,
    )


def create_action_classifier_auto(
    *,
    classifier_model: str | None = None,
    api_key: str | None = None,
    cache_ttl: float = 3600.0,
) -> CachingActionClassifier:
    """Prefer Anthropic, then OpenAI, then Gemini based on available API keys."""
    if api_key or os.environ.get("ANTHROPIC_API_KEY"):
        from aegis.classifiers.anthropic_classifier import AnthropicActionClassifier

        return AnthropicActionClassifier(
            model=classifier_model or DEFAULT_ANTHROPIC_CLASSIFIER_MODEL,
            cache_ttl=cache_ttl,
            api_key=api_key,
        )
    if os.environ.get("OPENAI_API_KEY"):
        from aegis.classifiers.openai_classifier import OpenAIActionClassifier

        return OpenAIActionClassifier(
            model=classifier_model or DEFAULT_OPENAI_CLASSIFIER_MODEL,
            cache_ttl=cache_ttl,
        )
    if gemini_api_key_configured():
        from aegis.classifiers.gemini_classifier import GeminiActionClassifier

        return GeminiActionClassifier(
            model=classifier_model or DEFAULT_GEMINI_CLASSIFIER_MODEL,
            cache_ttl=cache_ttl,
        )
    msg = (
        "No API key found for action classification. Set ANTHROPIC_API_KEY, "
        "OPENAI_API_KEY, or GOOGLE_API_KEY / GEMINI_API_KEY."
    )
    raise ValueError(msg)


def __getattr__(name: str):
    if name == "AnthropicActionClassifier":
        from aegis.classifiers.anthropic_classifier import AnthropicActionClassifier

        return AnthropicActionClassifier
    if name == "OpenAIActionClassifier":
        from aegis.classifiers.openai_classifier import OpenAIActionClassifier

        return OpenAIActionClassifier
    if name == "PatternActionClassifier":
        from aegis.classifiers.pattern_classifier import PatternActionClassifier

        return PatternActionClassifier
    if name == "JevActionClassifier":
        from aegis.classifiers.jev_classifier import JevActionClassifier

        return JevActionClassifier
    if name == "GeminiActionClassifier":
        from aegis.classifiers.gemini_classifier import GeminiActionClassifier

        return GeminiActionClassifier
    raise AttributeError(name)


__all__ = [
    "CLASSIFIER_SYSTEM_PROMPT",
    "ActionClassification",
    "AnthropicActionClassifier",
    "CacheEntry",
    "CachingActionClassifier",
    "ClassifierProvider",
    "DEFAULT_ANTHROPIC_CLASSIFIER_MODEL",
    "DEFAULT_GEMINI_CLASSIFIER_MODEL",
    "DEFAULT_OPENAI_CLASSIFIER_MODEL",
    "GeminiActionClassifier",
    "JevActionClassifier",
    "OpenAIActionClassifier",
    "PatternActionClassifier",
    "build_classifier_user_prompt",
    "cache_key",
    "create_action_classifier",
    "create_action_classifier_auto",
    "gemini_api_key_configured",
    "reverse_map_float",
    "reverse_map_str",
]
