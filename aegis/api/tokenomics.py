"""HTTP adapter for token drivers and model prices, and the attribution listener."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from aegis.api.kernel import get_kernel
from aegis.kernel.service import Kernel
from aegis.pricing.store import PriceStore
from aegis.telemetry.repository import SQLAlchemyTelemetryReader
from aegis.tokenomics.queries import TokenomicsQueryService
from aegis.tokenomics.repository import DriverScope, TokenomicsRepository
from aegis.tokenomics.service import TokenAttributionService
from aegis.tokenomics.views import ModelPriceView, TokenDriversReport

logger = logging.getLogger(__name__)
router = APIRouter(tags=["tokenomics"])
DEFAULT_WINDOW = timedelta(days=30)
MAX_WINDOW = timedelta(days=400)


class TokenAttributionListener:
    """Telemetry ``SessionActivityListener``. Attribution never fails an ingest."""

    def __init__(self, kernel: Kernel) -> None:
        self._kernel = kernel

    async def on_sessions_changed(self, agent_id: UUID, session_ids: Iterable[UUID]) -> None:
        service = TokenAttributionService(
            TokenomicsRepository(self._kernel.session, self._kernel.org_id)
        )
        try:
            async with self._kernel.session.begin_nested():
                await service.on_sessions_changed(agent_id, session_ids)
        except SQLAlchemyError:
            logger.exception(
                "Failed to attribute session tokens",
                extra={"tenant_id": str(self._kernel.org_id), "agent_id": str(agent_id)},
            )


@router.get("/v1/sessions/{session_id}/token-drivers", response_model=TokenDriversReport)
async def session_token_drivers(
    session_id: UUID, kernel: Kernel = Depends(get_kernel)
) -> TokenDriversReport:
    units = await _readable_units(kernel)
    reader = SQLAlchemyTelemetryReader(kernel.session, kernel.org_id)
    if await reader.get_session(session_id, units) is None:
        raise HTTPException(404, "Session not found")
    return await (await _queries(kernel)).report(
        DriverScope(unit_ids=units, session_id=session_id), "session"
    )


@router.get("/v1/telemetry/token-drivers", response_model=TokenDriversReport)
async def token_drivers(
    kernel: Kernel = Depends(get_kernel),
    agent_id: UUID | None = None,
    agent_kind: Literal["custom", "subscription"] | None = None,
    since: datetime | None = None,
    before: datetime | None = None,
    limit: int = Query(default=25, ge=1, le=200),
) -> TokenDriversReport:
    before = before or datetime.now(UTC)
    since = since or before - DEFAULT_WINDOW
    if since >= before or before - since > MAX_WINDOW:
        raise HTTPException(422, f"Use a window of up to {MAX_WINDOW.days} days")
    if agent_id is not None:
        await kernel.agent(agent_id, "audit.read")
    scope = DriverScope(
        unit_ids=await _readable_units(kernel),
        agent_id=agent_id,
        agent_kind=agent_kind,
        since=since,
        before=before,
    )
    return await (await _queries(kernel)).report(scope, "agent" if agent_id else "kind", limit)


@router.get("/v1/pricing/models", response_model=list[ModelPriceView])
async def list_prices(kernel: Kernel = Depends(get_kernel)) -> list[ModelPriceView]:
    await kernel.allowed_units("audit.read")
    book = await PriceStore(kernel.session, kernel.org_id).pricebook()
    return [
        ModelPriceView(
            model=model,
            input=p.input,
            cached_input=p.cached_input,
            cache_write=p.cache_write,
            output=p.output,
            source=p.source,  # type: ignore[arg-type]
        )
        for model, p in sorted(book.known_models().items())
    ]


async def _queries(kernel: Kernel) -> TokenomicsQueryService:
    prices = await PriceStore(kernel.session, kernel.org_id).pricebook()
    return TokenomicsQueryService(TokenomicsRepository(kernel.session, kernel.org_id), prices)


async def _readable_units(kernel: Kernel) -> frozenset[UUID]:
    return frozenset(await kernel.allowed_units("sessions.read"))
