"""Models the Assistant offers: the latest three tiers from each provider.

Each model lists the reasoning-effort levels its API accepts (OpenAI's were checked
against the API on 2026-10-08; Anthropic's are from its model reference) and the level
the API uses when none is sent. To change the lineup, edit CHAT_MODELS only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ChatProvider = Literal["openai", "anthropic"]

_EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class ChatModelSpec:
    provider: ChatProvider
    model: str
    label: str
    tier: str
    efforts: tuple[str, ...]
    default_effort: str


CHAT_MODELS: tuple[ChatModelSpec, ...] = (
    ChatModelSpec(
        "anthropic", "claude-opus-5-5", "Claude Opus 5.5", "Most capable", _EFFORTS, "medium"
    ),
    ChatModelSpec(
        "anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5", "Balanced", _EFFORTS, "high"
    ),
    ChatModelSpec(
        "anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", "Fastest", _EFFORTS, "medium"
    ),
    ChatModelSpec("openai", "gpt-6-astra", "GPT-6 Astra", "Most capable", _EFFORTS, "medium"),
    ChatModelSpec("openai", "gpt-6.1-sol", "GPT-6.1 Sol", "Balanced", _EFFORTS, "medium"),
    ChatModelSpec("openai", "gpt-6-luna", "GPT-6 Luna", "Fastest", ("none", *_EFFORTS), "medium"),
)

# Writing governance rules is the Assistant's hardest job, so each provider defaults to
# its most capable model.
DEFAULT_CHAT_MODEL: dict[str, str] = {"anthropic": "claude-opus-5-5", "openai": "gpt-6-astra"}


def chat_model(provider: str, model: str) -> ChatModelSpec | None:
    return next((m for m in CHAT_MODELS if m.provider == provider and m.model == model), None)
