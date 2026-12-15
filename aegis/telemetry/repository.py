"""Persistence for session telemetry.

Writes and reads are separate ports: ingest is a high-volume, append-mostly path built
from idempotent upserts, while reads serve dashboard pagination and aggregation. Both
run inside the caller's tenant-scoped transaction, so PostgreSQL RLS is the final
isolation boundary and every statement also filters ``organization_id`` explicitly.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol
from uuid import UUID

from sqlalchemy import Select, Text, and_, case, cast, func, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.db.models import Agent, AuditLogCache
from aegis.kernel.models import Subscription
from aegis.telemetry.events import (
    SessionEndEvent,
    SessionStartEvent,
    SessionTurnEvent,
    TokenTotals,
    TokenUsage,
)
from aegis.telemetry.models import AgentSession, LlmCall, LlmToolCall

UsageDimension = Literal["model", "provider", "agent", "customer", "day"]
# Custom agents an organization builds, or the coding-assistant subscriptions it manages.
AgentKind = Literal["custom", "subscription"]
TIMELINE_LIMIT = 1000
# An active session with no events for this long is shown as idle: runtimes such as
# Codex Desktop keep a thread open for days and never report its end.
IDLE_AFTER = timedelta(minutes=30)


# --------------------------------------------------------------------------- write side


@dataclass(frozen=True)
class NewLlmCall:
    session_id: UUID
    agent_id: UUID
    external_id: str
    model: str
    provider: str | None
    response_model: str | None
    agent_name: str | None
    usage: TokenUsage
    started_at: datetime | None
    occurred_at: datetime
    latency_ms: int | None
    finish_reason: str | None
    error_type: str | None
    reported_cost_usd: Decimal | None
    attributes: dict[str, Any]
    parent_tool_call_id: str | None = None


@dataclass
class ToolCallLink:
    """What one batch says about a tool call; merged into ``llm_tool_calls``."""

    session_id: UUID
    agent_id: UUID
    external_id: str
    name: str | None = None
    target: str | None = None
    component: list[dict[str, str]] | None = None
    requested_by: UUID | None = None
    consumed_by: UUID | None = None
    result_tokens: int | None = None

    def merge(self, other: ToolCallLink) -> None:
        self.name = self.name or other.name
        self.target = self.target or other.target
        self.component = self.component or other.component
        self.requested_by = self.requested_by or other.requested_by
        self.consumed_by = self.consumed_by or other.consumed_by
        if other.result_tokens is not None:
            self.result_tokens = other.result_tokens


@dataclass(frozen=True)
class RecordedLlmCall:
    """An LLM call that was newly stored (not a retried duplicate)."""

    session_id: UUID
    provider: str | None
    model: str
    occurred_at: datetime
    usage: TokenUsage


@dataclass
class SessionRollup:
    """Counter increments for one session, accumulated across a batch."""

    llm_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    last_event_at: datetime | None = None

    def add_call(self, call: RecordedLlmCall) -> None:
        self.llm_calls += 1
        self.input_tokens += call.usage.input_tokens
        self.output_tokens += call.usage.output_tokens
        self.cache_read_tokens += call.usage.cache_read_tokens
        self.cache_write_tokens += call.usage.cache_write_tokens
        self.reasoning_tokens += call.usage.reasoning_tokens
        self.observe(call.occurred_at)

    def observe(self, occurred_at: datetime) -> None:
        if self.last_event_at is None or occurred_at > self.last_event_at:
            self.last_event_at = occurred_at


class TelemetryWriter(Protocol):
    async def ensure_session(
        self, agent_id: UUID, external_id: str, first_seen: datetime, last_seen: datetime
    ) -> UUID: ...

    async def insert_llm_calls(self, calls: Sequence[NewLlmCall]) -> list[RecordedLlmCall]: ...

    async def apply_session_start(self, session_id: UUID, event: SessionStartEvent) -> None: ...

    async def apply_session_end(self, session_id: UUID, event: SessionEndEvent) -> None: ...

    async def apply_session_turn(self, session_id: UUID, event: SessionTurnEvent) -> None: ...

    async def add_to_rollup(self, session_id: UUID, rollup: SessionRollup) -> None: ...

    async def llm_call_ids(self, keys: Sequence[tuple[UUID, str]]) -> dict[tuple[UUID, str], UUID]:
        """Map (session id, provider call id) to stored call ids, new or not."""

    async def upsert_tool_calls(self, links: Sequence[ToolCallLink]) -> None: ...


class SQLAlchemyTelemetryWriter:
    def __init__(self, session: AsyncSession, organization_id: UUID) -> None:
        self._session = session
        self._org_id = organization_id

    async def ensure_session(
        self, agent_id: UUID, external_id: str, first_seen: datetime, last_seen: datetime
    ) -> UUID:
        """Create the session on first sight, or widen its time window; return its id.

        Events can arrive in any order (batches race, retries replay), so whichever event
        is seen first creates the session and later ones only extend it.
        """

        source = select(
            literal(self._org_id),
            Agent.id,
            Agent.unit_id,
            literal(external_id),
            literal(first_seen),
            literal(first_seen),
            literal(last_seen),
        ).where(Agent.organization_id == self._org_id, Agent.id == agent_id)
        statement = insert(AgentSession).from_select(
            [
                "organization_id",
                "agent_id",
                "unit_id",
                "external_id",
                "started_at",
                "turn_started_at",
                "last_event_at",
            ],
            source,
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_telemetry_sessions_external",
            set_={
                "started_at": func.least(AgentSession.started_at, statement.excluded.started_at),
                "last_event_at": func.greatest(
                    AgentSession.last_event_at, statement.excluded.last_event_at
                ),
            },
        ).returning(AgentSession.id)
        session_id = await self._session.scalar(statement)
        if session_id is None:
            raise LookupError(f"Agent {agent_id} does not exist in this organization")
        return session_id

    async def insert_llm_calls(self, calls: Sequence[NewLlmCall]) -> list[RecordedLlmCall]:
        if not calls:
            return []
        statement = (
            insert(LlmCall)
            .values([self._llm_call_row(call) for call in calls])
            .on_conflict_do_nothing(constraint="uq_llm_calls_external")
            .returning(
                LlmCall.session_id,
                LlmCall.provider,
                LlmCall.model,
                LlmCall.occurred_at,
                LlmCall.input_tokens,
                LlmCall.output_tokens,
                LlmCall.cache_read_tokens,
                LlmCall.cache_write_tokens,
                LlmCall.reasoning_tokens,
            )
        )
        rows = (await self._session.execute(statement)).all()
        return [
            RecordedLlmCall(
                session_id=row.session_id,
                provider=row.provider,
                model=row.model,
                occurred_at=row.occurred_at,
                usage=TokenUsage(
                    input_tokens=row.input_tokens,
                    output_tokens=row.output_tokens,
                    cache_read_tokens=row.cache_read_tokens,
                    cache_write_tokens=row.cache_write_tokens,
                    reasoning_tokens=row.reasoning_tokens,
                ),
            )
            for row in rows
        ]

    async def apply_session_start(self, session_id: UUID, event: SessionStartEvent) -> None:
        # A start after the session ended is a new turn of the same conversation
        # (multi-turn runtimes reuse one session id), so it reopens the session.
        reopens = and_(
            AgentSession.ended_at.is_not(None), AgentSession.ended_at <= event.occurred_at
        )
        # A new turn's request replaces the last one, and its answer is not in yet (unless
        # the turn's end arrived first), so the request and answer shown always match.
        new_request = and_(
            literal(event.input is not None), AgentSession.turn_started_at <= event.occurred_at
        )
        stale_answer = and_(
            new_request,
            or_(AgentSession.ended_at.is_(None), AgentSession.ended_at < event.occurred_at),
        )
        await self._session.execute(
            update(AgentSession)
            .where(*self._session_filter(session_id))
            .values(
                customer_id=func.coalesce(AgentSession.customer_id, event.customer_id),
                end_user_id=func.coalesce(AgentSession.end_user_id, event.end_user_id),
                framework=func.coalesce(AgentSession.framework, event.framework),
                input_preview=case(
                    (new_request, event.input),
                    else_=func.coalesce(AgentSession.input_preview, event.input),
                ),
                output_preview=case((stale_answer, None), else_=AgentSession.output_preview),
                attributes=AgentSession.attributes.op("||")(cast(event.attributes, JSONB)),
                turn_started_at=func.greatest(AgentSession.turn_started_at, event.occurred_at),
                status=case((reopens, "active"), else_=AgentSession.status),
                ended_at=case((reopens, None), else_=AgentSession.ended_at),
            )
        )

    async def apply_session_end(self, session_id: UUID, event: SessionEndEvent) -> None:
        # Only an end within the current turn applies, and the latest end wins: a delayed
        # end from an earlier turn, or a replayed older end, never closes the session.
        await self._session.execute(
            update(AgentSession)
            .where(
                *self._session_filter(session_id),
                AgentSession.turn_started_at <= event.occurred_at,
                or_(AgentSession.ended_at.is_(None), AgentSession.ended_at <= event.occurred_at),
            )
            .values(
                status=event.status,
                ended_at=event.occurred_at,
                output_preview=func.coalesce(event.output, AgentSession.output_preview),
                reported_cost_usd=func.coalesce(event.cost_usd, AgentSession.reported_cost_usd),
                last_event_at=func.greatest(AgentSession.last_event_at, event.occurred_at),
            )
        )

    async def apply_session_turn(self, session_id: UUID, event: SessionTurnEvent) -> None:
        # The latest turn wins; a delayed report of an earlier turn changes nothing.
        await self._session.execute(
            update(AgentSession)
            .where(
                *self._session_filter(session_id),
                AgentSession.turn_started_at <= event.occurred_at,
            )
            .values(
                input_preview=event.input,
                output_preview=event.output,
                turn_started_at=event.occurred_at,
            )
        )

    async def add_to_rollup(self, session_id: UUID, rollup: SessionRollup) -> None:
        values: dict[str, Any] = {
            "llm_call_count": AgentSession.llm_call_count + rollup.llm_calls,
            "tool_call_count": AgentSession.tool_call_count + rollup.tool_calls,
            "input_tokens": AgentSession.input_tokens + rollup.input_tokens,
            "output_tokens": AgentSession.output_tokens + rollup.output_tokens,
            "cache_read_tokens": AgentSession.cache_read_tokens + rollup.cache_read_tokens,
            "cache_write_tokens": AgentSession.cache_write_tokens + rollup.cache_write_tokens,
            "reasoning_tokens": AgentSession.reasoning_tokens + rollup.reasoning_tokens,
        }
        if rollup.last_event_at is not None:
            values["last_event_at"] = func.greatest(
                AgentSession.last_event_at, rollup.last_event_at
            )
        await self._session.execute(
            update(AgentSession).where(*self._session_filter(session_id)).values(**values)
        )

    async def llm_call_ids(self, keys: Sequence[tuple[UUID, str]]) -> dict[tuple[UUID, str], UUID]:
        if not keys:
            return {}
        rows = await self._session.execute(
            select(LlmCall.session_id, LlmCall.external_id, LlmCall.id).where(
                LlmCall.organization_id == self._org_id,
                tuple_(LlmCall.session_id, LlmCall.external_id).in_(list(set(keys))),
            )
        )
        return {(row.session_id, row.external_id): row.id for row in rows}

    async def upsert_tool_calls(self, links: Sequence[ToolCallLink]) -> None:
        if not links:
            return
        rows = [
            {
                "organization_id": self._org_id,
                "session_id": link.session_id,
                "agent_id": link.agent_id,
                "external_id": link.external_id,
                "name": link.name,
                "target": link.target,
                "component": link.component,
                "requested_by": link.requested_by,
                "consumed_by": link.consumed_by,
                "result_tokens": link.result_tokens,
            }
            for link in sorted(links, key=lambda link: (str(link.session_id), link.external_id))
        ]
        statement = insert(LlmToolCall).values(rows)

        def keep(column: str) -> Any:
            # A later batch fills gaps; it never overwrites what is already known.
            return func.coalesce(getattr(LlmToolCall, column), getattr(statement.excluded, column))

        await self._session.execute(
            statement.on_conflict_do_update(
                constraint="uq_llm_tool_calls_external",
                set_={
                    "name": keep("name"),
                    "target": keep("target"),
                    "component": keep("component"),
                    "requested_by": keep("requested_by"),
                    "consumed_by": keep("consumed_by"),
                    "result_tokens": func.coalesce(
                        statement.excluded.result_tokens, LlmToolCall.result_tokens
                    ),
                },
            )
        )

    def _session_filter(self, session_id: UUID) -> tuple:
        return (AgentSession.organization_id == self._org_id, AgentSession.id == session_id)

    def _llm_call_row(self, call: NewLlmCall) -> dict[str, Any]:
        return {
            "organization_id": self._org_id,
            "session_id": call.session_id,
            "agent_id": call.agent_id,
            "external_id": call.external_id,
            "model": call.model,
            "provider": call.provider,
            "response_model": call.response_model,
            "agent_name": call.agent_name,
            "input_tokens": call.usage.input_tokens,
            "output_tokens": call.usage.output_tokens,
            "cache_read_tokens": call.usage.cache_read_tokens,
            "cache_write_tokens": call.usage.cache_write_tokens,
            "reasoning_tokens": call.usage.reasoning_tokens,
            "started_at": call.started_at,
            "occurred_at": call.occurred_at,
            "latency_ms": call.latency_ms,
            "finish_reason": call.finish_reason,
            "error_type": call.error_type,
            "reported_cost_usd": call.reported_cost_usd,
            "attributes": call.attributes,
            "parent_tool_call_id": call.parent_tool_call_id,
        }


# ---------------------------------------------------------------------------- read side


@dataclass(frozen=True)
class SessionCursor:
    """Keyset position: sessions are listed newest first by (started_at, id)."""

    started_at: datetime
    id: UUID


@dataclass(frozen=True)
class SessionFilters:
    unit_ids: frozenset[UUID]
    # People always see their own agents' sessions, coding assistants included.
    own_agent_ids: frozenset[UUID] = frozenset()
    agent_id: UUID | None = None
    agent_kind: AgentKind | None = None
    customer_id: str | None = None
    tool: str | None = None
    owner_id: UUID | None = None
    status: str | None = None
    # Sessions that made no model or tool calls (an assistant opened and closed at once).
    include_empty: bool = True
    since: datetime | None = None
    before: datetime | None = None
    after: SessionCursor | None = None
    limit: int = 50


@dataclass(frozen=True)
class SessionRecord:
    session: AgentSession
    agent_name: str
    agent_kind: str = "custom"
    owner_id: UUID | None = None
    # The coding assistant ("claude-code", "codex") when the agent is a subscription.
    tool: str | None = None


@dataclass(frozen=True)
class ToolDecisionRecord:
    id: UUID
    tool_name: str
    decision: str
    phase: str | None
    risk_level: str | None
    action_types: list[str]
    violations: list[str]
    occurred_at: datetime


@dataclass(frozen=True)
class UsageFilters:
    unit_ids: frozenset[UUID]
    since: datetime
    before: datetime
    own_agent_ids: frozenset[UUID] = frozenset()
    agent_id: UUID | None = None
    agent_kind: AgentKind | None = None
    customer_id: str | None = None
    tool: str | None = None
    owner_id: UUID | None = None


@dataclass(frozen=True)
class UsageRecord:
    key: str | None
    label: str | None
    sessions: int
    llm_calls: int
    usage: TokenTotals = field(default_factory=TokenTotals)


class TelemetryReader(Protocol):
    async def list_sessions(self, filters: SessionFilters) -> list[SessionRecord]: ...

    async def get_session(
        self,
        session_id: UUID,
        unit_ids: frozenset[UUID],
        own_agent_ids: frozenset[UUID] = frozenset(),
    ) -> SessionRecord | None: ...

    async def session_models(self, session_id: UUID) -> list[str]: ...

    async def llm_calls(self, session_id: UUID, limit: int) -> list[LlmCall]: ...

    async def tool_decisions(
        self, agent_id: UUID, external_id: str, limit: int
    ) -> list[ToolDecisionRecord]: ...

    async def usage(
        self, filters: UsageFilters, group_by: UsageDimension, limit: int
    ) -> tuple[UsageRecord, list[UsageRecord]]: ...


class SQLAlchemyTelemetryReader:
    def __init__(self, session: AsyncSession, organization_id: UUID) -> None:
        self._session = session
        self._org_id = organization_id

    async def list_sessions(self, filters: SessionFilters) -> list[SessionRecord]:
        query = self._sessions_query().where(
            or_(
                AgentSession.unit_id.in_(filters.unit_ids),
                AgentSession.agent_id.in_(filters.own_agent_ids),
            )
        )
        if filters.agent_id is not None:
            query = query.where(AgentSession.agent_id == filters.agent_id)
        if filters.agent_kind is not None:
            query = query.where(Agent.kind == filters.agent_kind)
        if filters.customer_id is not None:
            query = query.where(AgentSession.customer_id == filters.customer_id)
        query = query.where(*self._assistant_filters(AgentSession.agent_id, filters))
        if filters.status is not None:
            idle_since = datetime.now(UTC) - IDLE_AFTER
            if filters.status == "active":
                query = query.where(
                    AgentSession.status == "active", AgentSession.last_event_at >= idle_since
                )
            elif filters.status == "idle":
                query = query.where(
                    AgentSession.status == "active", AgentSession.last_event_at < idle_since
                )
            else:
                query = query.where(AgentSession.status == filters.status)
        if not filters.include_empty:
            query = query.where(
                or_(AgentSession.llm_call_count > 0, AgentSession.tool_call_count > 0)
            )
        if filters.since is not None:
            query = query.where(AgentSession.started_at >= filters.since)
        if filters.before is not None:
            query = query.where(AgentSession.started_at < filters.before)
        if filters.after is not None:
            query = query.where(
                tuple_(AgentSession.started_at, AgentSession.id)
                < tuple_(filters.after.started_at, filters.after.id)
            )
        query = query.order_by(AgentSession.started_at.desc(), AgentSession.id.desc()).limit(
            filters.limit
        )
        return [self._session_record(row) for row in await self._rows(query)]

    async def get_session(
        self,
        session_id: UUID,
        unit_ids: frozenset[UUID],
        own_agent_ids: frozenset[UUID] = frozenset(),
    ) -> SessionRecord | None:
        query = self._sessions_query().where(
            AgentSession.id == session_id,
            or_(AgentSession.unit_id.in_(unit_ids), AgentSession.agent_id.in_(own_agent_ids)),
        )
        rows = await self._rows(query)
        return self._session_record(rows[0]) if rows else None

    async def session_models(self, session_id: UUID) -> list[str]:
        result = await self._session.scalars(
            select(LlmCall.model)
            .where(LlmCall.organization_id == self._org_id, LlmCall.session_id == session_id)
            .group_by(LlmCall.model)
            .order_by(func.count().desc())
        )
        return list(result)

    async def llm_calls(self, session_id: UUID, limit: int) -> list[LlmCall]:
        result = await self._session.scalars(
            select(LlmCall)
            .where(LlmCall.organization_id == self._org_id, LlmCall.session_id == session_id)
            .order_by(LlmCall.occurred_at, LlmCall.id)
            .limit(limit)
        )
        return list(result)

    async def tool_decisions(
        self, agent_id: UUID, external_id: str, limit: int
    ) -> list[ToolDecisionRecord]:
        phase = AuditLogCache.full_payload["evaluation_phase"].astext
        rows = await self._rows(
            select(AuditLogCache, phase.label("phase"))
            .where(
                AuditLogCache.organization_id == self._org_id,
                AuditLogCache.agent_id == agent_id,
                AuditLogCache.session_key == external_id,
            )
            .order_by(AuditLogCache.timestamp, AuditLogCache.id)
            .limit(limit)
        )
        return [
            ToolDecisionRecord(
                id=row.AuditLogCache.id,
                tool_name=row.AuditLogCache.tool_name,
                decision=row.AuditLogCache.decision,
                phase=row.phase,
                risk_level=row.AuditLogCache.risk_level,
                action_types=list(row.AuditLogCache.action_types or ()),
                violations=list(row.AuditLogCache.violations or ()),
                occurred_at=row.AuditLogCache.timestamp,
            )
            for row in rows
        ]

    async def usage(
        self, filters: UsageFilters, group_by: UsageDimension, limit: int
    ) -> tuple[UsageRecord, list[UsageRecord]]:
        key, label = self._dimension(group_by)
        base = (
            select(*self._usage_measures())
            .select_from(LlmCall)
            .join(
                AgentSession,
                and_(
                    AgentSession.organization_id == LlmCall.organization_id,
                    AgentSession.id == LlmCall.session_id,
                ),
            )
            .where(
                LlmCall.organization_id == self._org_id,
                LlmCall.occurred_at >= filters.since,
                LlmCall.occurred_at < filters.before,
                or_(
                    AgentSession.unit_id.in_(filters.unit_ids),
                    AgentSession.agent_id.in_(filters.own_agent_ids),
                ),
            )
        )
        if filters.agent_id is not None:
            base = base.where(LlmCall.agent_id == filters.agent_id)
        if filters.agent_kind is not None:
            # A subquery, not a join: grouping by agent already joins the agents table.
            base = base.where(
                LlmCall.agent_id.in_(
                    select(Agent.id).where(
                        Agent.organization_id == self._org_id, Agent.kind == filters.agent_kind
                    )
                )
            )
        if filters.customer_id is not None:
            base = base.where(AgentSession.customer_id == filters.customer_id)
        base = base.where(*self._assistant_filters(LlmCall.agent_id, filters))

        totals_row = (await self._rows(base))[0]
        grouped = base.add_columns(key.label("key"), label.label("label")).group_by(key, label)
        if group_by == "agent":
            grouped = grouped.outerjoin(
                Agent,
                and_(
                    Agent.organization_id == LlmCall.organization_id,
                    Agent.id == LlmCall.agent_id,
                ),
            )
        # Days read chronologically; every other dimension ranks by token volume.
        ordering = (
            key.asc()
            if group_by == "day"
            else func.sum(LlmCall.input_tokens + LlmCall.output_tokens).desc()
        )
        rows = await self._rows(grouped.order_by(ordering).limit(limit))
        return self._usage_record(totals_row, None, None), [
            self._usage_record(row, row.key, row.label) for row in rows
        ]

    def _assistant_filters(self, agent_column: Any, filters: Any) -> list[Any]:
        """Narrow to one coding assistant (by subscription tool) and/or one person."""

        clauses = []
        if filters.tool is not None:
            clauses.append(
                agent_column.in_(
                    select(Subscription.agent_id).where(
                        Subscription.organization_id == self._org_id,
                        Subscription.tool == filters.tool,
                    )
                )
            )
        if filters.owner_id is not None:
            clauses.append(
                agent_column.in_(
                    select(Agent.id).where(
                        Agent.organization_id == self._org_id, Agent.owner_id == filters.owner_id
                    )
                )
            )
        return clauses

    @staticmethod
    def _session_record(row: Any) -> SessionRecord:
        return SessionRecord(
            row.AgentSession, row.agent_name, row.agent_kind, row.owner_id, row.tool
        )

    def _sessions_query(self) -> Select:
        tool = (
            select(Subscription.tool)
            .where(
                Subscription.organization_id == AgentSession.organization_id,
                Subscription.agent_id == AgentSession.agent_id,
            )
            .limit(1)
            .scalar_subquery()
        )
        return (
            select(
                AgentSession,
                Agent.name.label("agent_name"),
                Agent.kind.label("agent_kind"),
                Agent.owner_id.label("owner_id"),
                tool.label("tool"),
            )
            .join(
                Agent,
                and_(
                    Agent.organization_id == AgentSession.organization_id,
                    Agent.id == AgentSession.agent_id,
                ),
            )
            .where(AgentSession.organization_id == self._org_id)
        )

    @staticmethod
    def _dimension(group_by: UsageDimension) -> tuple[Any, Any]:
        if group_by == "model":
            return LlmCall.model, LlmCall.model
        if group_by == "provider":
            return LlmCall.provider, LlmCall.provider
        if group_by == "agent":
            return cast(LlmCall.agent_id, Text), Agent.name
        if group_by == "customer":
            return AgentSession.customer_id, AgentSession.customer_id
        day = func.to_char(func.date_trunc("day", LlmCall.occurred_at), "YYYY-MM-DD")
        return day, day

    @staticmethod
    def _usage_measures() -> list[Any]:
        return [
            func.count(func.distinct(LlmCall.session_id)).label("sessions"),
            func.count(LlmCall.id).label("llm_calls"),
            func.coalesce(func.sum(LlmCall.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(LlmCall.output_tokens), 0).label("output_tokens"),
            func.coalesce(func.sum(LlmCall.cache_read_tokens), 0).label("cache_read_tokens"),
            func.coalesce(func.sum(LlmCall.cache_write_tokens), 0).label("cache_write_tokens"),
            func.coalesce(func.sum(LlmCall.reasoning_tokens), 0).label("reasoning_tokens"),
        ]

    @staticmethod
    def _usage_record(row: Any, key: str | None, label: str | None) -> UsageRecord:
        return UsageRecord(
            key=key,
            label=label,
            sessions=row.sessions,
            llm_calls=row.llm_calls,
            usage=TokenTotals(
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cache_read_tokens=row.cache_read_tokens,
                cache_write_tokens=row.cache_write_tokens,
                reasoning_tokens=row.reasoning_tokens,
            ),
        )

    async def _rows(self, query: Select) -> list[Any]:
        return list((await self._session.execute(query)).all())
