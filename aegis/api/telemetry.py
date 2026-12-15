"""HTTP adapter for session and LLM-call telemetry.

Agents report telemetry with the same dashboard-issued key they use for evaluation;
people read it with ``audit.read`` scoped to the units they can see.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from aegis.api.dependencies import get_principal
from aegis.api.inventory import InventoryModelListener
from aegis.api.kernel import get_kernel
from aegis.api.principal import Principal
from aegis.api.tokenomics import TokenAttributionListener
from aegis.kernel.models import Subscription
from aegis.kernel.service import Kernel
from aegis.telemetry.events import TelemetryBatchRequest, TelemetryIngestResult
from aegis.telemetry.ingest import TelemetryIngestService
from aegis.telemetry.queries import InvalidCursorError, TelemetryQueryService, decode_cursor
from aegis.telemetry.repository import (
    AgentKind,
    SessionFilters,
    SQLAlchemyTelemetryReader,
    SQLAlchemyTelemetryWriter,
    UsageDimension,
    UsageFilters,
)
from aegis.telemetry.views import SessionDetail, SessionPage, UsageReport

router = APIRouter(tags=["telemetry"])

SessionStatus = Literal["active", "idle", "completed", "failed", "interrupted"]
DEFAULT_USAGE_WINDOW = timedelta(days=30)
MAX_USAGE_WINDOW = timedelta(days=400)


def ingest_service(request: Request, kernel: Kernel) -> TelemetryIngestService:
    """Build the ingest service bound to this request's tenant transaction."""

    return TelemetryIngestService(
        SQLAlchemyTelemetryWriter(kernel.session, kernel.org_id),
        tenant_id=str(kernel.org_id),
        metrics=request.app.state.metrics,
        listeners=(InventoryModelListener(request, kernel),),
        session_listeners=(TokenAttributionListener(kernel),),
    )


@router.post("/v1/telemetry/events", status_code=202, response_model=TelemetryIngestResult)
async def ingest_events(
    batch: TelemetryBatchRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    kernel: Kernel = Depends(get_kernel),
) -> TelemetryIngestResult:
    if principal.kind != "api_key" or principal.agent_id is None:
        raise HTTPException(403, "Telemetry is reported with an agent API key")
    agent = await kernel.agent(principal.agent_id, "agent.evaluate")
    return await ingest_service(request, kernel).ingest(
        agent.id, batch.events, not_before=await _tracked_since(kernel, agent)
    )


async def _tracked_since(kernel: Kernel, agent) -> datetime | None:
    """A coding assistant is tracked from when it first connected, never before."""
    if agent.kind != "subscription":
        return None
    return await kernel.session.scalar(
        select(Subscription.first_connected_at).where(
            Subscription.organization_id == kernel.org_id, Subscription.agent_id == agent.id
        )
    )


@router.get("/v1/sessions", response_model=SessionPage)
async def list_sessions(
    kernel: Kernel = Depends(get_kernel),
    agent_id: UUID | None = None,
    agent_kind: AgentKind | None = Query(
        default=None, description="custom agents, or coding-assistant subscriptions"
    ),
    customer_id: str | None = Query(default=None, max_length=256),
    tool: str | None = Query(default=None, max_length=64, description="Coding assistant"),
    owner_id: UUID | None = Query(default=None, description="Whose subscriptions"),
    status: SessionStatus | None = None,
    include_empty: bool = Query(
        default=True, description="Include sessions that made no model or tool calls"
    ),
    since: datetime | None = None,
    before: datetime | None = None,
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> SessionPage:
    try:
        after = decode_cursor(cursor) if cursor else None
    except InvalidCursorError as exc:
        raise HTTPException(400, str(exc)) from exc
    filters = SessionFilters(
        unit_ids=await _readable_units(kernel),
        own_agent_ids=await kernel.own_agent_ids(),
        agent_id=agent_id,
        agent_kind=agent_kind,
        customer_id=customer_id,
        tool=tool,
        owner_id=owner_id,
        status=status,
        include_empty=include_empty,
        since=since,
        before=before,
        after=after,
        limit=limit,
    )
    return await _query_service(kernel).list_sessions(filters)


@router.get("/v1/sessions/{session_id}", response_model=SessionDetail)
async def get_session(session_id: UUID, kernel: Kernel = Depends(get_kernel)) -> SessionDetail:
    detail = await _query_service(kernel).session_detail(
        session_id, await _readable_units(kernel), await kernel.own_agent_ids()
    )
    if detail is None:
        raise HTTPException(404, "Session not found")
    return detail


@router.get("/v1/telemetry/usage", response_model=UsageReport)
async def usage_report(
    kernel: Kernel = Depends(get_kernel),
    group_by: UsageDimension = "model",
    since: datetime | None = None,
    before: datetime | None = None,
    agent_id: UUID | None = None,
    agent_kind: AgentKind | None = Query(
        default=None, description="custom agents, or coding-assistant subscriptions"
    ),
    customer_id: str | None = Query(default=None, max_length=256),
    tool: str | None = Query(default=None, max_length=64, description="Coding assistant"),
    owner_id: UUID | None = Query(default=None, description="Whose subscriptions"),
    limit: int = Query(default=50, ge=1, le=500),
) -> UsageReport:
    before = before or datetime.now(UTC)
    since = since or before - DEFAULT_USAGE_WINDOW
    if since >= before:
        raise HTTPException(422, "since must be earlier than before")
    if before - since > MAX_USAGE_WINDOW:
        raise HTTPException(422, f"Usage windows are limited to {MAX_USAGE_WINDOW.days} days")
    filters = UsageFilters(
        unit_ids=await _readable_units(kernel),
        own_agent_ids=await kernel.own_agent_ids(),
        since=since,
        before=before,
        agent_id=agent_id,
        agent_kind=agent_kind,
        customer_id=customer_id,
        tool=tool,
        owner_id=owner_id,
    )
    return await _query_service(kernel).usage_report(filters, group_by, limit)


def _query_service(kernel: Kernel) -> TelemetryQueryService:
    return TelemetryQueryService(SQLAlchemyTelemetryReader(kernel.session, kernel.org_id))


async def _readable_units(kernel: Kernel) -> frozenset[UUID]:
    # Telemetry describes what agents did, so it shares the activity permission.
    return frozenset(await kernel.allowed_units("sessions.read"))
