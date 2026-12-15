"""Assistant model catalog: offered models, validation, and per-conversation effort."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from aegis.api.chat_agent import conversation_effort, default_model
from aegis.api.chat_models import CHAT_MODELS, DEFAULT_CHAT_MODEL, chat_model
from aegis.api.routes import _chat_model_options, _validate_chat_model


def request_with_keys(openai=None, anthropic=None):
    settings = SimpleNamespace(openai_api_key=openai, anthropic_api_key=anthropic)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


def test_catalog_offers_three_tiers_per_provider_with_valid_defaults():
    for provider in ("openai", "anthropic"):
        models = [m for m in CHAT_MODELS if m.provider == provider]
        assert [m.tier for m in models] == ["Most capable", "Balanced", "Fastest"]
        for m in models:
            assert m.default_effort in m.efforts
        assert chat_model(provider, DEFAULT_CHAT_MODEL[provider]) is not None
        assert default_model(provider) == DEFAULT_CHAT_MODEL[provider]


async def test_options_follow_configured_keys():
    only_anthropic = await _chat_model_options(request_with_keys(anthropic="k"), None, None)
    assert {o.provider for o in only_anthropic} == {"anthropic"}
    assert [o.model for o in only_anthropic] == [
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
    ]
    both = await _chat_model_options(request_with_keys(openai="k", anthropic="k"), None, None)
    luna = next(o for o in both if o.model == "gpt-6-luna")
    assert luna.reasoning_efforts[0] == "none"
    assert luna.default_reasoning_effort == "medium"
    assert await _chat_model_options(request_with_keys(), None, None) == []


@pytest.mark.parametrize(
    ("provider", "model", "effort"),
    [
        ("openai", "gpt-6-luna", "none"),
        ("openai", None, "max"),
        ("anthropic", "claude-sonnet-5-5", "xhigh"),
        ("anthropic", "claude-haiku-5-5", None),
    ],
)
def test_validation_accepts_catalog_models_and_their_efforts(provider, model, effort):
    _validate_chat_model(provider, model, effort)


@pytest.mark.parametrize(
    ("provider", "model", "effort"),
    [
        ("openai", "gpt-4.1-nano", None),
        ("anthropic", "gpt-6-astra", None),
        ("openai", "gpt-6-astra", "none"),
        ("anthropic", "claude-opus-5-5", "minimal"),
    ],
)
def test_validation_rejects_unknown_models_and_unsupported_efforts(provider, model, effort):
    with pytest.raises(HTTPException) as raised:
        _validate_chat_model(provider, model, effort)
    assert raised.value.status_code == 400


def test_conversation_effort_only_returns_levels_the_model_supports():
    def conversation(model, effort):
        return SimpleNamespace(
            provider="openai", model=model, metadata_={"reasoning_effort": effort}
        )

    assert conversation_effort(conversation("gpt-6-luna", "none")) == "none"
    assert conversation_effort(conversation("gpt-6-astra", "none")) is None
    assert conversation_effort(conversation("gpt-5.5", "high")) is None
    assert (
        conversation_effort(SimpleNamespace(provider="openai", model="gpt-6-luna", metadata_=None))
        is None
    )
