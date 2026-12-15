"""Query service composing telemetry read models from the reader port."""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from aegis.telemetry.events import TokenTotals
from aegis.telemetry.models import AgentSession, LlmCall
from aegis.telemetry.repository import (
    IDLE_AFTER,
    TIMELINE_LIMIT,
    SessionCursor,
    SessionFilters,
    SessionRecord,
    TelemetryReader,
    ToolDecisionRecord,
    UsageDimension,
    UsageFilters,
    UsageRecord,
)
from aegis.telemetry.views import (
    LlmCallEntry,
    SessionDetail,
    SessionPage,
    SessionSummary,
    ToolDecisionEntry,
    UsageReport,
    UsageRow,
)


class InvalidCursorError(ValueError):
    """Raised when a pagination cursor was not issued by this service."""


def encode_cursor(cursor: SessionCursor) -> str:
    raw = json.dumps({"t": cursor.started_at.isoformat(), "i": str(cursor.id)})
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(value: str) -> SessionCursor:
    try:
        padded = value + "=" * (-len(value) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        return SessionCursor(started_at=datetime.fromisoformat(data["t"]), id=UUID(data["i"]))
    except (binascii.Error, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise InvalidCursorError("Invalid pagination cursor") from exc


class TelemetryQueryService:
    def __init__(self, reader: TelemetryReader) -> None:
        self._reader = reader

    async def list_sessions(self, filters: SessionFilters) -> SessionPage:
        # Fetch one extra row to learn whether another page exists without a COUNT.
        records = await self._reader.list_sessions(replace(filters, limit=filters.limit + 1))
        page, more = records[: filters.limit], len(records) > filters.limit
        next_cursor = None
        if more and page:
            last = page[-1].session
            next_cursor = encode_cursor(SessionCursor(last.started_at, last.id))
        return SessionPage(sessions=[_summary(record) for record in page], next_cursor=next_cursor)

    async def session_detail(
        self,
        session_id: UUID,
        unit_ids: frozenset[UUID],
        own_agent_ids: frozenset[UUID] = frozenset(),
    ) -> SessionDetail | None:
        record = await self._reader.get_session(session_id, unit_ids, own_agent_ids)
        if record is None:
            return None
        session = record.session
        calls = await self._reader.llm_calls(session.id, TIMELINE_LIMIT)
        decisions = await self._reader.tool_decisions(
            session.agent_id, session.external_id, TIMELINE_LIMIT
        )
        timeline = sorted(
            [*(_llm_entry(call) for call in calls), *(_tool_entry(d) for d in decisions)],
            key=lambda entry: entry.occurred_at,
        )
        return SessionDetail(
            **_summary(record).model_dump(),
            output_preview=session.output_preview,
            attributes=session.attributes or {},
            models=await self._reader.session_models(session.id),
            timeline=timeline,
            timeline_truncated=len(calls) >= TIMELINE_LIMIT or len(decisions) >= TIMELINE_LIMIT,
        )

    async def usage_report(
        self, filters: UsageFilters, group_by: UsageDimension, limit: int
    ) -> UsageReport:
        totals, rows = await self._reader.usage(filters, group_by, limit)
        return UsageReport(
            group_by=group_by,
            since=filters.since,
            before=filters.before,
            totals=_usage_row(totals),
            rows=[_usage_row(row) for row in rows],
        )


def _summary(record: SessionRecord, now: datetime | None = None) -> SessionSummary:
    session: AgentSession = record.session
    status, ended_at = session.status, session.ended_at
    if status == "active" and session.last_event_at < (now or datetime.now(UTC)) - IDLE_AFTER:
        # No end reported and nothing for a while: it ended when activity stopped. A new
        # event moves last_event_at and makes it active again.
        status, ended_at = "idle", session.last_event_at
    duration_ms = None
    if ended_at is not None:
        duration_ms = int((ended_at - session.started_at).total_seconds() * 1000)
    return SessionSummary(
        id=session.id,
        external_id=session.external_id,
        agent_id=session.agent_id,
        agent_name=record.agent_name,
        agent_kind=record.agent_kind,
        owner_id=record.owner_id,
        tool=record.tool,
        customer_id=session.customer_id,
        end_user_id=session.end_user_id,
        framework=session.framework,
        status=status,
        input_preview=session.input_preview,
        started_at=session.started_at,
        ended_at=session.ended_at,
        last_event_at=session.last_event_at,
        duration_ms=duration_ms,
        llm_call_count=session.llm_call_count,
        tool_call_count=session.tool_call_count,
        usage=_usage(session),
        reported_cost_usd=session.reported_cost_usd,
    )


def _llm_entry(call: LlmCall) -> LlmCallEntry:
    return LlmCallEntry(
        id=call.id,
        call_id=call.external_id,
        occurred_at=call.occurred_at,
        started_at=call.started_at,
        agent_name=call.agent_name,
        provider=call.provider,
        model=call.model,
        response_model=call.response_model,
        usage=_usage(call),
        latency_ms=call.latency_ms,
        finish_reason=call.finish_reason,
        error_type=call.error_type,
        reported_cost_usd=call.reported_cost_usd,
    )


def _tool_entry(decision: ToolDecisionRecord) -> ToolDecisionEntry:
    return ToolDecisionEntry(
        id=decision.id,
        occurred_at=decision.occurred_at,
        tool_name=decision.tool_name,
        decision=decision.decision,
        phase=decision.phase,
        risk_level=decision.risk_level,
        action_types=decision.action_types,
        violations=decision.violations,
    )


def _usage(row: AgentSession | LlmCall) -> TokenTotals:
    return TokenTotals(
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        reasoning_tokens=row.reasoning_tokens,
    )


def _usage_row(record: UsageRecord) -> UsageRow:
    return UsageRow(
        key=record.key,
        label=record.label,
        sessions=record.sessions,
        llm_calls=record.llm_calls,
        usage=record.usage,
    )
