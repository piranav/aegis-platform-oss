"""Tests for the OpenAI action classifier input-value cache."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aegis.classifiers import ActionClassification, CacheEntry, OpenAIActionClassifier, cache_key
from aegis.types import ActionContext


def _ctx(
    tool: str = "process_wire_transfer",
    args: dict | None = None,
    user_id: str = "user-1",
) -> ActionContext:
    return ActionContext(
        agent_name="test-agent",
        tool_name=tool,
        tool_args=args if args is not None else {"recipient": "acct-1", "amount": 5000.0},
        user_id=user_id,
        timestamp=datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC),
    )


def _make_fake_response(
    action_types: list[str] | None = None,
    risk_level: str = "aegis:HighRisk",
    involves_amount: float | None = 5000.0,
    target_entity: str | None = "acct-1",
    reasoning: str = "financial transfer",
):
    parsed = ActionClassification(
        action_types=action_types or ["aegis:FinancialAction", "aegis:MoneyTransfer"],
        risk_level=risk_level,
        involves_amount=involves_amount,
        target_entity=target_entity,
        reasoning=reasoning,
    )
    response = MagicMock()
    response.output_parsed = parsed
    return response


def _make_classifier(cache_ttl: float = 3600.0) -> OpenAIActionClassifier:
    """Build OpenAIActionClassifier with a mocked OpenAI client (no API key needed)."""
    with patch("aegis.classifiers.openai_classifier.AsyncOpenAI"):
        return OpenAIActionClassifier(cache_ttl=cache_ttl)


# ── Cache key generation ───────────────────────────────────────────────


class TestCacheKey:
    def test_same_keys_different_order(self):
        ctx1 = _ctx(args={"amount": 100, "recipient": "a"})
        ctx2 = _ctx(args={"recipient": "a", "amount": 100})
        assert cache_key(ctx1) == cache_key(ctx2)

    def test_different_tools_different_keys(self):
        ctx1 = _ctx(tool="tool_a", args={"x": 1})
        ctx2 = _ctx(tool="tool_b", args={"x": 1})
        assert cache_key(ctx1) != cache_key(ctx2)

    def test_different_arg_keys_different_cache_keys(self):
        ctx1 = _ctx(args={"amount": 100})
        ctx2 = _ctx(args={"total": 100})
        assert cache_key(ctx1) != cache_key(ctx2)

    def test_values_affect_key(self):
        ctx1 = _ctx(args={"amount": 100, "recipient": "alice"})
        ctx2 = _ctx(args={"amount": 99999, "recipient": "bob"})
        assert cache_key(ctx1) != cache_key(ctx2)


# ── Cache hit / miss behaviour ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_cache_hit_skips_llm():
    classifier = _make_classifier()
    fake_response = _make_fake_response()
    classifier._client.responses.parse = AsyncMock(return_value=fake_response)

    ctx1 = _ctx(args={"recipient": "alice", "amount": 5000.0})
    result1 = await classifier.classify(ctx1)
    assert classifier._client.responses.parse.call_count == 1

    ctx2 = _ctx(args={"amount": 5000.0, "recipient": "alice"})
    result2 = await classifier.classify(ctx2)

    assert classifier._client.responses.parse.call_count == 1
    assert result1.action_types == result2.action_types
    assert result1.risk_level == result2.risk_level


@pytest.mark.asyncio
async def test_changed_values_reclassify():
    classifier = _make_classifier()
    classifier._client.responses.parse = AsyncMock(
        side_effect=[
            _make_fake_response(involves_amount=5000.0, target_entity="acct-1"),
            _make_fake_response(involves_amount=25000.0, target_entity="acct-99"),
        ]
    )

    ctx1 = _ctx(args={"recipient": "acct-1", "amount": 5000.0}, user_id="user-1")
    await classifier.classify(ctx1)

    ctx2 = _ctx(args={"recipient": "acct-99", "amount": 25000.0}, user_id="user-2")
    result2 = await classifier.classify(ctx2)

    assert classifier._client.responses.parse.call_count == 2
    assert result2.context.user_id == "user-2"
    assert result2.involves_amount == 25000.0
    assert result2.target_entity == "acct-99"


@pytest.mark.asyncio
async def test_different_signatures_produce_different_entries():
    classifier = _make_classifier()
    fake_response = _make_fake_response()
    classifier._client.responses.parse = AsyncMock(return_value=fake_response)

    await classifier.classify(_ctx(tool="tool_a", args={"x": 1}))
    await classifier.classify(_ctx(tool="tool_b", args={"y": 2}))

    assert classifier._client.responses.parse.call_count == 2
    assert classifier.cache_stats["size"] == 2


# ── TTL expiry ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_cache_ttl_expiry():
    classifier = _make_classifier(cache_ttl=0.0)
    fake_response = _make_fake_response()
    classifier._client.responses.parse = AsyncMock(return_value=fake_response)

    ctx = _ctx()
    await classifier.classify(ctx)
    await classifier.classify(ctx)

    assert classifier._client.responses.parse.call_count == 2
    stats = classifier.cache_stats
    assert stats["misses"] == 2
    assert stats["hits"] == 0


# ── Cache stats ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_cache_stats_accuracy():
    classifier = _make_classifier()
    fake_response = _make_fake_response()
    classifier._client.responses.parse = AsyncMock(return_value=fake_response)

    ctx = _ctx()
    await classifier.classify(ctx)  # miss
    await classifier.classify(ctx)  # hit
    await classifier.classify(ctx)  # hit

    stats = classifier.cache_stats
    assert stats == {"hits": 2, "misses": 1, "size": 1}


def test_cache_entry_exported_for_typing():
    """CacheEntry remains a stable dataclass name for callers."""
    e = CacheEntry(
        action_types=("aegis:Action",),
        risk_level="aegis:LowRisk",
        reasoning="r",
        amount_arg=None,
        entity_arg=None,
        created_at=0.0,
    )
    assert e.risk_level == "aegis:LowRisk"
