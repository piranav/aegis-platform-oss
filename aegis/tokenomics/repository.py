"""Load a session's calls for attribution, store the result, and read it back."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import Date, and_, cast, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.db.models import Agent
from aegis.inventory.models import InventoryComponent
from aegis.telemetry.models import AgentSession, LlmCall, LlmToolCall
from aegis.tokenomics.attribution import CallRow, DriverTotals, ToolRow, call_day
from aegis.tokenomics.models import SessionTokenDriver


@dataclass(frozen=True)
class DriverRecord:
    driver: str
    component_identity: str
    component_kind: str
    component_path: str
    component_id: UUID | None
    model: str
    provider: str | None
    tool_calls: int
    model_calls: int
    result_tokens: int
    sessions: int
    input_tokens: float
    cached_input_tokens: float
    cache_write_tokens: float
    output_tokens: float


@dataclass(frozen=True)
class ModelTotals:
    model: str
    provider: str | None
    model_calls: int
    input_tokens: int
    cached_input_tokens: int
    cache_write_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class DriverScope:
    """Which sessions to read: one session, or a window of an agent's (or a kind's)."""

    unit_ids: frozenset[UUID]
    session_id: UUID | None = None
    agent_id: UUID | None = None
    agent_kind: str | None = None
    since: datetime | None = None
    before: datetime | None = None


class TokenomicsRepository:
    def __init__(self, session: AsyncSession, organization_id: UUID) -> None:
        self._session = session
        self._org_id = organization_id

    # ------------------------------------------------------------------------ write

    async def session_inputs(self, session_id: UUID) -> tuple[list[CallRow], list[ToolRow]]:
        calls = await self._session.execute(
            select(LlmCall).where(
                LlmCall.organization_id == self._org_id, LlmCall.session_id == session_id
            )
        )
        tools = await self._session.scalars(
            select(LlmToolCall).where(
                LlmToolCall.organization_id == self._org_id, LlmToolCall.session_id == session_id
            )
        )
        return (
            [
                CallRow(
                    id=c.id,
                    external_id=c.external_id,
                    occurred_at=c.occurred_at,
                    model=c.model,
                    provider=c.provider,
                    input_tokens=c.input_tokens,
                    output_tokens=c.output_tokens,
                    cache_read_tokens=c.cache_read_tokens,
                    cache_write_tokens=c.cache_write_tokens,
                    parent_tool_call_id=c.parent_tool_call_id,
                )
                for (c,) in calls.all()
            ],
            [
                ToolRow(
                    external_id=t.external_id,
                    name=t.name,
                    target=t.target,
                    component=t.component,
                    requested_by=t.requested_by,
                    consumed_by=t.consumed_by,
                    result_tokens=t.result_tokens,
                )
                for t in tools
            ],
        )

    async def replace_drivers(self, session_id: UUID, totals: Sequence[DriverTotals]) -> None:
        owner = (
            await self._session.execute(
                select(AgentSession.agent_id, AgentSession.unit_id).where(
                    AgentSession.organization_id == self._org_id, AgentSession.id == session_id
                )
            )
        ).first()
        await self._session.execute(
            delete(SessionTokenDriver).where(
                SessionTokenDriver.organization_id == self._org_id,
                SessionTokenDriver.session_id == session_id,
            )
        )
        if owner is None or not totals:
            return
        await self._session.execute(
            insert(SessionTokenDriver).values(
                [
                    {
                        "organization_id": self._org_id,
                        "session_id": session_id,
                        "agent_id": owner.agent_id,
                        "unit_id": owner.unit_id,
                        "driver": t.driver,
                        "component_identity": t.path.identity,
                        "component_kind": t.path.leaf.kind.value,
                        "component_path": t.path.display,
                        "model": t.model,
                        "day": t.day,
                        "provider": t.provider,
                        "tool_calls": t.tool_calls,
                        "model_calls": len(t.calls),
                        "result_tokens": t.result_tokens,
                        "input_tokens": t.input_tokens,
                        "cached_input_tokens": t.cached_input_tokens,
                        "cache_write_tokens": t.cache_write_tokens,
                        "output_tokens": t.output_tokens,
                    }
                    for t in totals
                ]
            )
        )

    # ------------------------------------------------------------------------- read

    async def drivers(self, scope: DriverScope, limit: int) -> list[DriverRecord]:
        d = SessionTokenDriver
        query = (
            select(
                d.driver,
                d.component_identity,
                d.component_kind,
                d.component_path,
                d.model,
                func.max(d.provider).label("provider"),
                func.sum(d.tool_calls).label("tool_calls"),
                func.sum(d.model_calls).label("model_calls"),
                func.sum(d.result_tokens).label("result_tokens"),
                func.count(func.distinct(d.session_id)).label("sessions"),
                func.sum(d.input_tokens).label("input_tokens"),
                func.sum(d.cached_input_tokens).label("cached_input_tokens"),
                func.sum(d.cache_write_tokens).label("cache_write_tokens"),
                func.sum(d.output_tokens).label("output_tokens"),
                InventoryComponent.id.label("component_id"),
            )
            # Links the row to the inventory component page when one exists.
            .outerjoin(
                InventoryComponent,
                and_(
                    InventoryComponent.organization_id == d.organization_id,
                    InventoryComponent.identity == d.component_identity,
                ),
            )
            .where(d.organization_id == self._org_id, d.unit_id.in_(scope.unit_ids))
            .group_by(
                d.driver,
                d.component_identity,
                d.component_kind,
                d.component_path,
                d.model,
                InventoryComponent.id,
            )
            .order_by(func.sum(d.input_tokens + d.output_tokens).desc())
            .limit(limit)
        )
        query = self._scoped(query, d.session_id, d.agent_id, d.day, scope)
        rows = (await self._session.execute(query)).all()
        return [
            DriverRecord(
                driver=r.driver,
                component_identity=r.component_identity,
                component_kind=r.component_kind,
                component_path=r.component_path,
                component_id=r.component_id,
                model=r.model,
                provider=r.provider,
                tool_calls=int(r.tool_calls or 0),
                model_calls=int(r.model_calls or 0),
                result_tokens=int(r.result_tokens or 0),
                sessions=int(r.sessions or 0),
                input_tokens=float(r.input_tokens or 0),
                cached_input_tokens=float(r.cached_input_tokens or 0),
                cache_write_tokens=float(r.cache_write_tokens or 0),
                output_tokens=float(r.output_tokens or 0),
            )
            for r in rows
        ]

    async def model_totals(self, scope: DriverScope) -> list[ModelTotals]:
        """All model-call tokens in scope by model: the denominator attribution is part of."""

        query = (
            select(
                LlmCall.model,
                func.max(LlmCall.provider).label("provider"),
                func.count(LlmCall.id).label("model_calls"),
                func.coalesce(func.sum(LlmCall.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(LlmCall.cache_read_tokens), 0).label("cached"),
                func.coalesce(func.sum(LlmCall.cache_write_tokens), 0).label("written"),
                func.coalesce(func.sum(LlmCall.output_tokens), 0).label("output_tokens"),
            )
            .join(
                AgentSession,
                and_(
                    AgentSession.organization_id == LlmCall.organization_id,
                    AgentSession.id == LlmCall.session_id,
                ),
            )
            .where(
                LlmCall.organization_id == self._org_id,
                AgentSession.unit_id.in_(scope.unit_ids),
            )
            .group_by(LlmCall.model)
        )
        day = cast(func.timezone("UTC", LlmCall.occurred_at), Date)
        query = self._scoped(query, LlmCall.session_id, LlmCall.agent_id, day, scope)
        return [
            ModelTotals(
                model=r.model,
                provider=r.provider,
                model_calls=int(r.model_calls),
                input_tokens=int(r.input_tokens),
                cached_input_tokens=int(r.cached),
                cache_write_tokens=int(r.written),
                output_tokens=int(r.output_tokens),
            )
            for r in (await self._session.execute(query)).all()
        ]

    def _scoped(self, query, session_column, agent_column, day_column, scope: DriverScope):
        if scope.session_id is not None:
            return query.where(session_column == scope.session_id)
        if scope.agent_id is not None:
            query = query.where(agent_column == scope.agent_id)
        if scope.agent_kind is not None:
            query = query.where(
                agent_column.in_(
                    select(Agent.id).where(
                        Agent.organization_id == self._org_id, Agent.kind == scope.agent_kind
                    )
                )
            )
        # Windows count model calls by the UTC day they happened, so a session resumed
        # today doesn't bring its earlier weeks into "the last 30 days". Drivers are
        # stored per day, so both sides of the report use the same day boundaries.
        if scope.since is not None:
            query = query.where(day_column >= call_day(scope.since))
        if scope.before is not None:
            query = query.where(day_column <= call_day(scope.before))
        return query
