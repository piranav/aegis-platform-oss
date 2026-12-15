"""Unit tests for the telemetry wire contract, ingest service, and query helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from aegis.api.metrics import ApiMetrics
from aegis.telemetry.events import (
    MAX_ATTRIBUTES,
    MAX_PREVIEW_CHARS,
    MAX_TOKENS_PER_CALL,
    LlmCallEvent,
    SessionEndEvent,
    SessionStartEvent,
    SessionTurnEvent,
    TokenTotals,
    TokenUsage,
    parse_events,
)
from aegis.telemetry.ingest import TelemetryIngestService, infer_provider
from aegis.telemetry.queries import InvalidCursorError, decode_cursor, encode_cursor
from aegis.telemetry.repository import NewLlmCall, RecordedLlmCall, SessionCursor, SessionRollup

T0 = datetime(2026, 10, 4, 12, 0, tzinfo=UTC)
AGENT = uuid4()


def start(session="s-1", at=T0, **extra):
    return {"type": "session.start", "session_id": session, "occurred_at": at.isoformat(), **extra}


def call(call_id="c-1", session="s-1", at=T0, model="claude-sonnet-4-5", **extra):
    return {
        "type": "llm.call",
        "session_id": session,
        "call_id": call_id,
        "model": model,
        "occurred_at": at.isoformat(),
        "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 60},
        **extra,
    }


def end(session="s-1", at=T0, **extra):
    return {"type": "session.end", "session_id": session, "occurred_at": at.isoformat(), **extra}


@dataclass
class FakeWriter:
    """In-memory TelemetryWriter that mirrors the SQL adapter's idempotency rules."""

    sessions: dict[str, UUID] = field(default_factory=dict)
    windows: dict[UUID, tuple[datetime, datetime]] = field(default_factory=dict)
    calls: dict[tuple[UUID, str], NewLlmCall] = field(default_factory=dict)
    lifecycle: list[tuple[str, UUID]] = field(default_factory=list)
    rollups: dict[UUID, SessionRollup] = field(default_factory=dict)

    async def ensure_session(self, agent_id, external_id, first_seen, last_seen):
        session_id = self.sessions.setdefault(external_id, uuid4())
        first, last = self.windows.get(session_id, (first_seen, last_seen))
        self.windows[session_id] = (min(first, first_seen), max(last, last_seen))
        return session_id

    async def insert_llm_calls(self, calls):
        recorded = []
        for new in calls:
            key = (new.session_id, new.external_id)
            if key in self.calls:
                continue
            self.calls[key] = new
            recorded.append(
                RecordedLlmCall(
                    new.session_id, new.provider, new.model, new.occurred_at, new.usage
                )
            )
        return recorded

    async def apply_session_start(self, session_id, event):
        self.lifecycle.append(("start", session_id))

    async def apply_session_end(self, session_id, event):
        self.lifecycle.append(("end", session_id))

    async def apply_session_turn(self, session_id, event):
        self.lifecycle.append(("turn", session_id))

    async def add_to_rollup(self, session_id, rollup):
        total = self.rollups.setdefault(session_id, SessionRollup())
        for name in (
            "llm_calls",
            "tool_calls",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
        ):
            setattr(total, name, getattr(total, name) + getattr(rollup, name))
        if rollup.last_event_at is not None:
            total.observe(rollup.last_event_at)


class RecordingMetrics:
    def __init__(self):
        self.events: dict[tuple[str, str], int] = {}
        self.usage: list[tuple[str | None, str, TokenUsage]] = []

    def record_telemetry_events(self, *, tenant_id, event_type, outcome, count):
        key = (event_type, outcome)
        self.events[key] = self.events.get(key, 0) + count

    def record_llm_usage(self, *, tenant_id, provider, model, usage):
        self.usage.append((provider, model, usage))


# ------------------------------------------------------------------------ wire contract


def test_parse_events_reports_partial_success_by_index():
    batch = parse_events(
        [start(), {"type": "session.pause", "session_id": "s-1"}, call(model=""), end()]
    )

    assert [type(event) for _, event in batch.events] == [SessionStartEvent, SessionEndEvent]
    assert [r.index for r in batch.rejected] == [1, 2]
    assert batch.rejected[1].reason.startswith("llm.call.model")


def test_parse_events_normalizes_timestamps_to_utc():
    naive = {**start(), "occurred_at": "2026-10-04T12:00:00"}
    offset = {**start(), "occurred_at": "2026-10-04T14:00:00+02:00"}

    times = [event.occurred_at for _, event in parse_events([naive, offset]).events]

    assert times == [T0, T0]


def test_previews_are_truncated_not_rejected():
    batch = parse_events([start(input="x" * (MAX_PREVIEW_CHARS + 50))])

    ((_, event),) = batch.events
    assert len(event.input) == MAX_PREVIEW_CHARS
    assert event.input.endswith("…")


def test_attributes_are_bounded():
    too_many = {f"k{i}": i for i in range(MAX_ATTRIBUTES + 1)}
    nested = {"customer": {"tier": "gold"}}

    batch = parse_events([start(attributes=too_many), start(attributes=nested)])

    assert len(batch.rejected) == 2


def test_unknown_fields_are_ignored_for_forward_compatibility():
    ((_, event),) = parse_events([call(sdk_feature_from_the_future=True)]).events

    assert isinstance(event, LlmCallEvent)


@pytest.mark.parametrize(
    ("model", "provider"),
    [
        ("claude-sonnet-4-5", "anthropic"),
        ("gpt-4.1-mini", "openai"),
        ("o3-mini", "openai"),
        ("gemini-2.5-pro", "google"),
        ("bedrock/anthropic.claude-v2", "bedrock"),
        ("my-finetune", None),
    ],
)
def test_infer_provider(model, provider):
    assert infer_provider(model) == provider


# ------------------------------------------------------------------------ ingest service


async def test_ingest_creates_session_and_rolls_up_new_calls():
    writer, metrics = FakeWriter(), RecordingMetrics()
    service = TelemetryIngestService(writer, tenant_id="t", metrics=metrics)

    result = await service.ingest(
        AGENT,
        [
            start(),
            call("c-1"),
            call("c-2", at=T0 + timedelta(seconds=5)),
            end(at=T0 + timedelta(seconds=6)),
        ],
    )

    session_id = writer.sessions["s-1"]
    assert (result.accepted, result.duplicates, result.rejected) == (4, 0, [])
    assert writer.windows[session_id] == (T0, T0 + timedelta(seconds=6))
    rollup = writer.rollups[session_id]
    assert (rollup.llm_calls, rollup.input_tokens, rollup.cache_read_tokens) == (2, 200, 120)
    assert writer.lifecycle == [("start", session_id), ("end", session_id)]
    assert metrics.events[("llm.call", "accepted")] == 2
    assert [provider for provider, _, _ in metrics.usage] == ["anthropic", "anthropic"]


async def test_calls_before_the_assistant_connected_are_not_tracked():
    writer = FakeWriter()
    service = TelemetryIngestService(writer, tenant_id="t")

    result = await service.ingest(
        AGENT,
        [
            start(),
            call("old", at=T0 - timedelta(days=60)),
            call("new", at=T0 + timedelta(seconds=1)),
        ],
        not_before=T0,
    )

    assert [(r.index, "before this assistant connected" in r.reason) for r in result.rejected] == [
        (1, True)
    ]
    assert result.accepted == 2
    rollup = writer.rollups[writer.sessions["s-1"]]
    assert rollup.llm_calls == 1


async def test_retried_batch_counts_duplicates_without_double_counting_tokens():
    writer = FakeWriter()
    service = TelemetryIngestService(writer, tenant_id="t")
    batch = [start(), call("c-1")]

    await service.ingest(AGENT, batch)
    retry = await service.ingest(AGENT, batch)

    assert (retry.accepted, retry.duplicates) == (1, 1)
    assert writer.rollups[writer.sessions["s-1"]].input_tokens == 100


async def test_lifecycle_events_apply_in_batch_order_across_sessions():
    writer = FakeWriter()
    service = TelemetryIngestService(writer, tenant_id="t")

    await service.ingest(AGENT, [end("a"), start("b"), start("a")])

    a, b = writer.sessions["a"], writer.sessions["b"]
    assert writer.lifecycle == [("end", a), ("start", b), ("start", a)]


def test_session_turn_carries_request_and_answer():
    turn = {
        "type": "session.turn",
        "session_id": "s-1",
        "occurred_at": T0.isoformat(),
        "input": "Fix the flaky test",
        "output": "x" * (MAX_PREVIEW_CHARS + 10),
    }

    ((_, event),) = parse_events([turn]).events

    assert isinstance(event, SessionTurnEvent)
    assert event.input == "Fix the flaky test"
    assert len(event.output) == MAX_PREVIEW_CHARS


async def test_session_turn_is_applied_in_batch_order():
    writer = FakeWriter()
    service = TelemetryIngestService(writer, tenant_id="t")
    turn = {"type": "session.turn", "session_id": "a", "occurred_at": T0.isoformat()}

    result = await service.ingest(AGENT, [start("a"), turn, end("a")])

    a = writer.sessions["a"]
    assert result.accepted == 3
    assert writer.lifecycle == [("start", a), ("turn", a), ("end", a)]


async def test_explicit_provider_wins_over_inference():
    writer = FakeWriter()
    service = TelemetryIngestService(writer, tenant_id="t")

    await service.ingest(AGENT, [call(model="claude-sonnet-4-5", provider="bedrock")])

    (stored,) = writer.calls.values()
    assert stored.provider == "bedrock"


async def test_record_tool_call_counts_against_session_and_skips_oversized_keys():
    writer = FakeWriter()
    service = TelemetryIngestService(writer, tenant_id="t")

    await service.record_tool_call(AGENT, "s-1", T0)
    await service.record_tool_call(AGENT, "x" * 300, T0)

    assert list(writer.sessions) == ["s-1"]
    assert writer.rollups[writer.sessions["s-1"]].tool_calls == 1


# ------------------------------------------------------------------------ queries/metrics


def test_session_totals_may_exceed_the_per_call_ceiling():
    # A long Codex session passed 230M tokens; listing it must not fail validation.
    big = MAX_TOKENS_PER_CALL * 3
    totals = TokenTotals(input_tokens=big, cache_read_tokens=big - 1)
    assert totals.input_tokens == big
    with pytest.raises(ValidationError):
        TokenUsage(input_tokens=big)


def test_cursor_round_trip_and_rejection():
    cursor = SessionCursor(started_at=T0, id=uuid4())

    assert decode_cursor(encode_cursor(cursor)) == cursor
    with pytest.raises(InvalidCursorError):
        decode_cursor("not-a-cursor")


def test_api_metrics_expose_token_counters_without_unbounded_labels():
    metrics = ApiMetrics()

    metrics.record_llm_usage(
        tenant_id="t",
        provider="anthropic",
        model="claude-sonnet-4-5",
        usage=TokenUsage(input_tokens=10, output_tokens=2),
    )
    metrics.record_telemetry_events(
        tenant_id="t", event_type="llm.call", outcome="accepted", count=3
    )
    labels = {"tenant_id": "t", "provider": "anthropic", "model": "claude-sonnet-4-5"}
    sample = metrics.registry.get_sample_value

    assert sample("aegis_llm_tokens_total", {**labels, "token_type": "input"}) == 10
    assert sample("aegis_llm_tokens_total", {**labels, "token_type": "cache_read"}) is None
    assert sample("aegis_llm_calls_total", labels) == 1
    assert (
        sample(
            "aegis_telemetry_events_total",
            {"tenant_id": "t", "type": "llm.call", "outcome": "accepted"},
        )
        == 3
    )


# ------------------------------------------------------------------------ SDK contract


def test_sdk_payloads_satisfy_the_gateway_contract():
    """Run with the sibling SDK on PYTHONPATH to check both sides of the wire contract."""

    sdk = pytest.importorskip("aegis_sdk.telemetry")
    exporter = sdk.InMemoryTelemetryExporter()
    recorder = sdk.AegisTelemetry(exporter, framework="custom")
    with sdk.bind_session(customer_id="acme", attributes={"plan": "gold"}):
        with recorder.session(input="hello") as session:
            session.record_llm_call(
                model="gpt-4.1-mini",
                call_id="resp_1",
                usage=sdk.TokenUsage(input_tokens=10, output_tokens=2, cache_read_tokens=4),
                latency_ms=120,
                cost_usd=0.001,
            )
            session.end(output="hi", cost_usd=0.002)

    batch = parse_events([event.to_payload() for event in exporter.events])

    assert batch.rejected == ()
    assert [event.type for _, event in batch.events] == [
        "session.start",
        "llm.call",
        "session.end",
    ]
