"""Token attribution, pricing, and report composition."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from aegis.pricing import ModelPrice, PriceBook, TokenBreakdown
from aegis.pricing.catalog import normalize
from aegis.tokenomics.attribution import DELEGATED, TOOL_RESULTS, CallRow, ToolRow, attribute
from aegis.tokenomics.queries import TokenomicsQueryService
from aegis.tokenomics.repository import DriverScope
from aegis.tokenomics.service import ComponentResolver

T0 = datetime(2026, 10, 6, 12, 0, tzinfo=UTC)


def call(n, *, inp=0, cached=0, written=0, out=0, model="claude-opus-5-5", parent=None):
    return CallRow(
        id=uuid4(),
        external_id=f"msg_{n}",
        occurred_at=T0 + timedelta(seconds=n),
        model=model,
        provider="anthropic",
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=cached,
        cache_write_tokens=written,
        parent_tool_call_id=parent,
    )


def tool(tool_id, name, *, consumed_by=None, tokens=None, target=None, component=None):
    return ToolRow(tool_id, name, target, component, None, consumed_by, tokens)


def by_path(totals):
    return {(t.driver, t.path.display, t.model): t for t in totals}


# -------------------------------------------------------------------------- attribution


def test_results_are_re_read_by_every_later_call_with_its_cache_mix():
    first = call(1, inp=500)
    second = call(2, inp=10_000, cached=8_000)
    third = call(3, inp=12_000, cached=12_000)
    tools = [
        tool("t1", "mcp__github__search_code", consumed_by=second.id, tokens=3_000),
        tool("t2", "Read", consumed_by=third.id, tokens=1_000),
    ]
    totals = by_path(attribute([first, second, third], tools, ComponentResolver()))

    github = totals[(TOOL_RESULTS, "github / search_code", "claude-opus-5-5")]
    assert github.tool_calls == 1 and github.result_tokens == 3_000
    # Read by the second call (80% cached) and again by the third (all cached).
    assert github.input_tokens == pytest.approx(6_000)
    assert github.cached_input_tokens == pytest.approx(3_000 * 0.8 + 3_000)
    read = totals[(TOOL_RESULTS, "Read", "claude-opus-5-5")]
    assert read.input_tokens == pytest.approx(1_000)
    assert len(github.calls) == 2


def test_a_session_spanning_days_is_attributed_per_day():
    first = call(1, inp=4_000)
    later = call(2, inp=4_000)
    later = CallRow(**{**later.__dict__, "occurred_at": T0 + timedelta(days=60)})
    tools = [tool("t1", "exec", consumed_by=first.id, tokens=1_000)]
    totals = attribute([first, later], tools, ComponentResolver())

    days = {t.day: t for t in totals}
    assert sorted(days) == [T0.date(), (T0 + timedelta(days=60)).date()]
    # The result entered on the first day; re-reading it later is the later day's spend.
    assert days[T0.date()].tool_calls == 1 and days[T0.date()].input_tokens == 1_000
    assert days[(T0 + timedelta(days=60)).date()].tool_calls == 0
    assert days[(T0 + timedelta(days=60)).date()].input_tokens == 1_000


def test_attribution_never_exceeds_a_calls_actual_input():
    # Compaction dropped context: 5k of results, but the call only read 2k tokens.
    second = call(2, inp=2_000)
    tools = [
        tool("a", "Read", consumed_by=second.id, tokens=4_000),
        tool("b", "Grep", consumed_by=second.id, tokens=1_000),
    ]
    totals = attribute([call(1, inp=10), second], tools, ComponentResolver())
    assert sum(t.input_tokens for t in totals) == pytest.approx(2_000)


def test_subagent_calls_are_attributed_exactly_to_the_delegating_tool():
    main = call(1, inp=1_000)
    sub_a = call(2, inp=4_000, cached=1_000, out=300, parent="task_1", model="claude-haiku-4-5")
    sub_b = call(3, inp=5_000, out=200, parent="task_1", model="claude-haiku-4-5")
    tools = [tool("task_1", "Task", target="Explore", consumed_by=None)]
    totals = by_path(attribute([main, sub_a, sub_b], tools, ComponentResolver()))
    explore = totals[(DELEGATED, "Explore", "claude-haiku-4-5")]
    assert (explore.input_tokens, explore.output_tokens, explore.tool_calls) == (9_000, 500, 1)
    assert explore.cached_input_tokens == 1_000


def test_components_resolve_from_explicit_paths_names_and_targets():
    resolve = ComponentResolver()
    explicit = tool(
        "x",
        "check_stock",
        component=[{"kind": "mcp_server", "name": "warehouse"}, {"kind": "tool", "name": "check"}],
    )
    assert resolve(explicit).display == "warehouse / check"
    assert resolve(tool("y", "Skill", target="docs:style-guide")).display == "docs / style-guide"
    assert resolve(tool("z", None)).display == "unidentified tool"


# ------------------------------------------------------------------------------ pricing


def test_catalog_prices_and_normalization():
    book = PriceBook()
    assert normalize("openai/gpt-4.1-mini-2025-04-14") == "gpt-4.1-mini"
    assert book.price("anthropic.claude-opus-5-5").cached_input == Decimal("0.20")
    cost = book.cost(
        "claude-opus-5-5",
        TokenBreakdown(
            uncached_input=Decimal(1_000_000),
            cached_input=Decimal(1_000_000),
            output=Decimal(100_000),
        ),
    )
    assert cost == Decimal("4") + Decimal("0.20") + Decimal("2")
    assert book.cheaper_tier("claude-opus-5-5") == "claude-sonnet-5-5"
    assert book.price("gpt-5.2-codex") is None  # never guessed


def test_organization_prices_override_and_extend_the_catalog():
    book = PriceBook(
        {"gpt-5.2-codex": ModelPrice(Decimal(1), Decimal("0.1"), Decimal(1), Decimal(8))}
    )
    assert book.price("gpt-5.2-codex").output == Decimal(8)
    assert book.price("gpt-5.2-codex").source == "organization"
    assert book.cheaper_tier("gpt-5.2-codex") is None


# ------------------------------------------------------------------------------ report


class FakeRepository:
    def __init__(self, drivers, totals):
        self._drivers, self._totals = drivers, totals

    async def drivers(self, scope, limit):
        return self._drivers

    async def model_totals(self, scope):
        return self._totals


async def test_report_prices_rows_suggests_a_cheaper_tier_and_keeps_the_remainder():
    from aegis.tokenomics.repository import DriverRecord, ModelTotals

    driver = DriverRecord(
        driver=TOOL_RESULTS,
        component_identity="i",
        component_kind="mcp_server",
        component_path="github",
        component_id=None,
        model="claude-opus-5-5",
        provider="anthropic",
        tool_calls=1,
        model_calls=10,
        result_tokens=5_000,  # one large result, re-read 60 times over
        sessions=1,
        input_tokens=300_000,
        cached_input_tokens=270_000,
        cache_write_tokens=0,
        output_tokens=0,
    )
    totals = [
        ModelTotals("claude-opus-5-5", "anthropic", 12, 500_000, 400_000, 0, 20_000),
        ModelTotals("gpt-5.2-codex", "openai", 3, 9_000, 0, 0, 900),
    ]
    report = await TokenomicsQueryService(FakeRepository([driver], totals), PriceBook()).report(
        DriverScope(unit_ids=frozenset()), "agent"
    )

    (row,) = report.drivers
    # 30k uncached at $4 + 270k cached at $0.20 per million.
    assert row.cost_usd == Decimal("0.174")
    assert row.cheaper_model == "claude-sonnet-5-5" and row.cheaper_cost_usd < row.cost_usd
    assert set(row.hints) == {"result_heavy", "long_lived_results"}
    remainder = {r.model: r for r in report.unattributed}
    assert remainder["claude-opus-5-5"].tokens.input_tokens == 200_000
    assert remainder["gpt-5.2-codex"].cost_usd is None
    assert report.unpriced_models == ["gpt-5.2-codex"]
    assert 0 < report.attributed_share < 1


def test_sdk_tool_links_satisfy_the_gateway_contract():
    """Run with the sibling SDK on PYTHONPATH to check both sides of the wire contract."""

    sdk = pytest.importorskip("aegis_sdk.telemetry")
    from aegis.telemetry.events import parse_events

    exporter = sdk.InMemoryTelemetryExporter()
    sdk.AegisTelemetry(exporter).record_llm_call(
        "s1",
        model="claude-opus-5-5",
        call_id="m2",
        tool_calls=[sdk.ToolCallRef(id="t2", name="Task", target="Explore")],
        tool_results=[
            sdk.ToolResultRef(
                id="t1",
                tokens=1200,
                component=[
                    {"kind": "mcp_server", "name": "github"},
                    {"kind": "tool", "name": "x"},
                ],
            )
        ],
        parent_tool_call_id=None,
    )
    batch = parse_events([event.to_payload() for event in exporter.events])
    assert batch.rejected == ()
    ((_, event),) = batch.events
    assert event.tool_results[0].tokens == 1200 and event.tool_calls[0].target == "Explore"
