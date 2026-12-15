"""Application service that turns runtime telemetry batches into session state."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from aegis.telemetry.events import (
    LlmCallEvent,
    RejectedEvent,
    SessionEndEvent,
    SessionStartEvent,
    SessionTurnEvent,
    TelemetryEvent,
    TelemetryIngestResult,
    TokenUsage,
    parse_events,
)
from aegis.telemetry.repository import (
    NewLlmCall,
    RecordedLlmCall,
    SessionRollup,
    TelemetryWriter,
    ToolCallLink,
)

logger = logging.getLogger(__name__)

MAX_SESSION_KEY_CHARS = 256
BEFORE_CONNECTION = "occurred_at: before this assistant connected to Aegis; not tracked"

# Ordered: the first matching prefix wins, so more specific prefixes come first.
_PROVIDER_PREFIXES: tuple[tuple[str, str], ...] = (
    ("claude", "anthropic"),
    ("gpt-", "openai"),
    ("chatgpt", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("text-embedding", "openai"),
    ("gemini", "google"),
    ("mistral", "mistral"),
    ("mixtral", "mistral"),
    ("codestral", "mistral"),
    ("command", "cohere"),
    ("llama", "meta"),
    ("deepseek", "deepseek"),
    ("grok", "xai"),
)


def infer_provider(model: str) -> str | None:
    """Best-effort provider for a model name, e.g. ``anthropic/claude-x`` or ``gpt-4.1``."""

    name = model.strip().lower()
    if "/" in name:
        return name.split("/", 1)[0] or None
    return next(
        (provider for prefix, provider in _PROVIDER_PREFIXES if name.startswith(prefix)), None
    )


class TelemetryMetrics(Protocol):
    def record_telemetry_events(
        self, *, tenant_id: str, event_type: str, outcome: str, count: int
    ) -> None: ...

    def record_llm_usage(
        self, *, tenant_id: str, provider: str | None, model: str, usage: TokenUsage
    ) -> None: ...


class LlmCallListener(Protocol):
    """Notified of newly stored LLM calls (never retried duplicates) after ingest.

    Lets other modules (the agent inventory, future cost accounting) react to model
    usage without telemetry depending on them.
    """

    async def on_llm_calls(self, agent_id: UUID, calls: Sequence[RecordedLlmCall]) -> None: ...


class SessionActivityListener(Protocol):
    """Notified of sessions whose model calls or tool links changed in a batch."""

    async def on_sessions_changed(self, agent_id: UUID, session_ids: set[UUID]) -> None: ...


class TelemetryIngestService:
    """Apply a batch of events for one agent inside the caller's transaction.

    Ingest is idempotent: sessions are upserted, LLM calls are keyed by their
    provider call id, and session rollups only count calls that were newly stored,
    so an SDK can safely retry a batch after a timeout.
    """

    def __init__(
        self,
        writer: TelemetryWriter,
        *,
        tenant_id: str,
        metrics: TelemetryMetrics | None = None,
        listeners: Sequence[LlmCallListener] = (),
        session_listeners: Sequence[SessionActivityListener] = (),
    ) -> None:
        self._writer = writer
        self._tenant_id = tenant_id
        self._metrics = metrics
        self._listeners = tuple(listeners)
        self._session_listeners = tuple(session_listeners)

    async def ingest(
        self,
        agent_id: UUID,
        raw_events: Sequence[Mapping[str, Any]],
        *,
        not_before: datetime | None = None,
    ) -> TelemetryIngestResult:
        """``not_before``: model calls made earlier are refused, e.g. a coding assistant's
        calls from before it connected (a resumed session holds its whole history)."""

        batch = parse_events(raw_events)
        rejected = list(batch.rejected)
        events = []
        for index, event in batch.events:
            if (
                not_before is not None
                and isinstance(event, LlmCallEvent)
                and event.occurred_at < not_before
            ):
                rejected.append(RejectedEvent(index=index, reason=BEFORE_CONNECTION))
                continue
            events.append(event)
        session_ids = await self._ensure_sessions(agent_id, events)

        llm_events = [event for event in events if isinstance(event, LlmCallEvent)]
        recorded = await self._writer.insert_llm_calls(
            [
                self._new_llm_call(agent_id, session_ids[event.session_id], event)
                for event in llm_events
            ]
        )

        # Lifecycle events are applied in batch order: a multi-turn runtime can end
        # one turn and start the next within a single batch.
        for event in events:
            if isinstance(event, SessionStartEvent):
                await self._writer.apply_session_start(session_ids[event.session_id], event)
            elif isinstance(event, SessionEndEvent):
                await self._writer.apply_session_end(session_ids[event.session_id], event)
            elif isinstance(event, SessionTurnEvent):
                await self._writer.apply_session_turn(session_ids[event.session_id], event)

        rollups: dict[UUID, SessionRollup] = defaultdict(SessionRollup)
        for call in recorded:
            rollups[call.session_id].add_call(call)
        for session_id, rollup in rollups.items():
            await self._writer.add_to_rollup(session_id, rollup)
        if recorded:
            for listener in self._listeners:
                await listener.on_llm_calls(agent_id, recorded)
        await self._link_tool_calls(agent_id, session_ids, llm_events)
        if llm_events and self._session_listeners:
            touched = {session_ids[event.session_id] for event in llm_events}
            for session_listener in self._session_listeners:
                await session_listener.on_sessions_changed(agent_id, touched)

        duplicates = len(llm_events) - len(recorded)
        self._record_metrics(events, recorded, duplicates, len(rejected))
        if rejected:
            logger.info(
                "Rejected telemetry events",
                extra={"tenant_id": self._tenant_id, "rejected": len(rejected)},
            )
        return TelemetryIngestResult(
            accepted=len(events) - duplicates,
            duplicates=duplicates,
            rejected=sorted(rejected, key=lambda r: r.index),
        )

    async def record_tool_call(
        self, agent_id: UUID, session_key: str, occurred_at: datetime
    ) -> None:
        """Count a governed tool call against its session, creating the session if needed."""

        if not session_key or len(session_key) > MAX_SESSION_KEY_CHARS:
            return
        session_id = await self._writer.ensure_session(
            agent_id, session_key, occurred_at, occurred_at
        )
        rollup = SessionRollup(tool_calls=1)
        rollup.observe(occurred_at)
        await self._writer.add_to_rollup(session_id, rollup)

    async def _link_tool_calls(
        self, agent_id: UUID, session_ids: Mapping[str, UUID], events: Sequence[LlmCallEvent]
    ) -> None:
        """Store which tool calls each model call requested and whose results it read.

        Runs for duplicates too: a retried batch may carry links an earlier one lacked,
        and the upsert keeps whatever is already known.
        """

        linked = [e for e in events if e.tool_calls or e.tool_results]
        if not linked:
            return
        ids = await self._writer.llm_call_ids(
            [(session_ids[e.session_id], e.call_id) for e in linked]
        )
        links: dict[tuple[UUID, str], ToolCallLink] = {}

        def add(link: ToolCallLink) -> None:
            key = (link.session_id, link.external_id)
            if key in links:
                links[key].merge(link)
            else:
                links[key] = link

        for event in linked:
            session_id = session_ids[event.session_id]
            call_id = ids.get((session_id, event.call_id))
            for ref in event.tool_calls:
                add(
                    ToolCallLink(
                        session_id,
                        agent_id,
                        ref.id,
                        ref.name,
                        ref.target,
                        _component(ref.component),
                        requested_by=call_id,
                    )
                )
            for ref in event.tool_results:
                add(
                    ToolCallLink(
                        session_id,
                        agent_id,
                        ref.id,
                        ref.name,
                        ref.target,
                        _component(ref.component),
                        consumed_by=call_id,
                        result_tokens=ref.tokens,
                    )
                )
        await self._writer.upsert_tool_calls(list(links.values()))

    async def _ensure_sessions(
        self, agent_id: UUID, events: Iterable[TelemetryEvent]
    ) -> dict[str, UUID]:
        windows: dict[str, tuple[datetime, datetime]] = {}
        for event in events:
            first, last = windows.get(event.session_id, (event.occurred_at, event.occurred_at))
            windows[event.session_id] = (
                min(first, event.occurred_at),
                max(last, event.occurred_at),
            )
        return {
            key: await self._writer.ensure_session(agent_id, key, first, last)
            for key, (first, last) in windows.items()
        }

    @staticmethod
    def _new_llm_call(agent_id: UUID, session_id: UUID, event: LlmCallEvent) -> NewLlmCall:
        return NewLlmCall(
            session_id=session_id,
            agent_id=agent_id,
            external_id=event.call_id,
            model=event.model,
            provider=event.provider or infer_provider(event.model),
            response_model=event.response_model,
            agent_name=event.agent_name,
            usage=event.usage,
            started_at=event.started_at,
            occurred_at=event.occurred_at,
            latency_ms=event.latency_ms,
            finish_reason=event.finish_reason,
            error_type=event.error_type,
            reported_cost_usd=event.cost_usd,
            attributes=event.attributes,
            parent_tool_call_id=event.parent_tool_call_id,
        )

    def _record_metrics(
        self,
        events: Sequence[TelemetryEvent],
        recorded: Sequence[RecordedLlmCall],
        duplicates: int,
        rejected: int,
    ) -> None:
        if self._metrics is None:
            return
        outcomes = Counter(
            (event.type, "accepted") for event in events if not isinstance(event, LlmCallEvent)
        )
        outcomes[("llm.call", "accepted")] += len(recorded)
        outcomes[("llm.call", "duplicate")] += duplicates
        outcomes[("unknown", "rejected")] += rejected
        for (event_type, outcome), count in outcomes.items():
            if count:
                self._metrics.record_telemetry_events(
                    tenant_id=self._tenant_id,
                    event_type=event_type,
                    outcome=outcome,
                    count=count,
                )
        for call in recorded:
            self._metrics.record_llm_usage(
                tenant_id=self._tenant_id,
                provider=call.provider,
                model=call.model,
                usage=call.usage,
            )


def _component(segments) -> list[dict[str, str]] | None:
    return [{"kind": s.kind, "name": s.name} for s in segments] if segments else None
