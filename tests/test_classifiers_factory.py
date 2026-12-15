"""Factory selection and cross-provider classification equivalence (mocked LLM)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aegis.classifiers import (
    ActionClassification,
    AnthropicActionClassifier,
    GeminiActionClassifier,
    OpenAIActionClassifier,
    create_action_classifier,
    create_action_classifier_auto,
)
from aegis.classifiers.anthropic_classifier import CLASSIFICATION_TOOL_NAME
from aegis.types import ActionContext


def _ctx() -> ActionContext:
    return ActionContext(
        agent_name="agent",
        tool_name="pay",
        tool_args={"amount": 1.0},
        user_id=None,
        timestamp=datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC),
    )


def _sample_classification() -> ActionClassification:
    return ActionClassification(
        action_types=["aegis:FinancialAction"],
        risk_level="aegis:HighRisk",
        involves_amount=1.0,
        target_entity=None,
        reasoning="test",
    )


@pytest.mark.asyncio
async def test_auto_prefers_anthropic_then_openai_then_gemini(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    c = create_action_classifier_auto()
    assert isinstance(c, AnthropicActionClassifier)

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oai")
    c = create_action_classifier_auto()
    assert isinstance(c, OpenAIActionClassifier)

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    c = create_action_classifier_auto()
    assert isinstance(c, GeminiActionClassifier)


def test_auto_raises_when_no_keys(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="No API key found"):
        create_action_classifier_auto()


def test_forced_provider_requires_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        create_action_classifier("openai")


@pytest.mark.asyncio
async def test_equivalent_classified_action_openai_anthropic_gemini():
    """Same structured payload yields the same ClassifiedAction fields."""
    ctx = _ctx()
    parsed = _sample_classification()

    with patch("aegis.classifiers.openai_classifier.AsyncOpenAI"):
        oai = OpenAIActionClassifier()
    oai._client.responses.parse = AsyncMock(
        return_value=MagicMock(output_parsed=parsed),
    )

    tool_block = MagicMock()
    tool_block.type = "tool_use"
    tool_block.name = CLASSIFICATION_TOOL_NAME
    tool_block.input = parsed.model_dump()
    msg = MagicMock()
    msg.stop_reason = "tool_use"
    msg.content = [tool_block]
    with patch("aegis.classifiers.anthropic_classifier.AsyncAnthropic"):
        ant = AnthropicActionClassifier()
    ant._client.messages.create = AsyncMock(return_value=msg)

    gem_response = MagicMock()
    gem_response.text = parsed.model_dump_json()
    fake_genai = MagicMock()
    fake_genai.aio.models.generate_content = AsyncMock(return_value=gem_response)
    with patch("aegis.classifiers.gemini_classifier.genai.Client", return_value=fake_genai):
        gem = GeminiActionClassifier()

    r_oai = await oai.classify(ctx)
    r_ant = await ant.classify(ctx)
    r_gem = await gem.classify(ctx)

    for r in (r_ant, r_gem):
        assert r.action_types == r_oai.action_types
        assert r.risk_level == r_oai.risk_level
        assert r.involves_amount == r_oai.involves_amount
        assert r.target_entity == r_oai.target_entity
        assert r.reasoning == r_oai.reasoning
