"""Action classifier providers (OpenAI, Anthropic, Gemini).

Demonstrates :class:`~aegis.engine.PolicyEngine` options for **input**
classification: ``classifier_provider``, ``classifier_model``, and
``output_classifier_model`` (the output stage still uses the OpenAI
:class:`~aegis.output_classifier.OutputClassifier` by default).

**Auto-selection** (``classifier_provider="auto"``, the default) picks the first
backend whose API key is set:

1. ``ANTHROPIC_API_KEY`` → Anthropic (``claude-sonnet-4-6`` by default)
2. else ``OPENAI_API_KEY`` → OpenAI (``gpt-4.1-nano`` by default)
3. else ``GOOGLE_API_KEY`` or ``GEMINI_API_KEY`` → Gemini (``gemini-2.5-flash`` by default)

If both ``GOOGLE_API_KEY`` and ``GEMINI_API_KEY`` are set, the Google GenAI
client prefers ``GOOGLE_API_KEY``.

Usage (auto, with only OpenAI configured)::

    export OPENAI_API_KEY=sk-...
    python examples/06_action_classifiers.py

Force Anthropic::

    export ANTHROPIC_API_KEY=sk-ant-...
    # optional: unset other keys so auto picks Anthropic
    python examples/06_action_classifiers.py

Optional environment overrides::

    export AEGIS_CLASSIFIER_PROVIDER=gemini   # auto | openai | anthropic | gemini
    export AEGIS_CLASSIFIER_MODEL=gemini-2.0-flash   # optional; omit for provider default
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from typing import Literal

from _storage import engine_kwargs, prepare_storage

from aegis import ActionContext, PolicyEngine
from aegis.classifiers import gemini_api_key_configured

ClassifierProvider = Literal["auto", "openai", "anthropic", "gemini"]


def _has_action_classifier_key() -> bool:
    return bool(
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or gemini_api_key_configured(),
    )


def _parse_provider() -> ClassifierProvider:
    raw = os.environ.get("AEGIS_CLASSIFIER_PROVIDER", "auto").strip().lower()
    mapping: dict[str, ClassifierProvider] = {
        "auto": "auto",
        "openai": "openai",
        "anthropic": "anthropic",
        "gemini": "gemini",
    }
    if raw not in mapping:
        print(
            f"AEGIS_CLASSIFIER_PROVIDER must be one of {sorted(mapping)}, got {raw!r}",
            file=sys.stderr,
        )
        sys.exit(2)
    return mapping[raw]


def _parse_classifier_model() -> str | None:
    v = os.environ.get("AEGIS_CLASSIFIER_MODEL")
    if v is None or not str(v).strip():
        return None
    return str(v).strip()


async def main() -> None:
    if not _has_action_classifier_key():
        print(
            "No action classifier API key found. Set one of:\n"
            "  ANTHROPIC_API_KEY\n"
            "  OPENAI_API_KEY\n"
            "  GOOGLE_API_KEY or GEMINI_API_KEY\n",
            file=sys.stderr,
        )
        sys.exit(1)

    provider = _parse_provider()
    model = _parse_classifier_model()

    engine = PolicyEngine(
        classifier_provider=provider,
        classifier_model=model,
        **engine_kwargs(),
    )
    await prepare_storage(engine.storage_backend)

    ctx = ActionContext(
        agent_name="demo-agent",
        tool_name="transfer_funds",
        tool_args={"from_account": "A1", "to_account": "A2", "amount": 2500.0},
        user_id="user-7",
        timestamp=datetime.now(tz=UTC),
    )

    decision = await engine.evaluate(ctx)
    clf = engine.classifier

    print("classifier_provider:", provider)
    print("classifier type    :", type(clf).__name__)
    print("decision           :", decision.decision.value)
    print("allowed            :", decision.allowed)
    print("action types       :", decision.action.action_types)
    print("risk level         :", decision.action.risk_level)
    print("reasoning          :", decision.action.reasoning)
    print("cache_stats        :", clf.cache_stats)


if __name__ == "__main__":
    asyncio.run(main())
