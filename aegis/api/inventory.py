"""HTTP adapter for the agent inventory, and its wiring into other request paths.

Agents report manifests and usage with the same dashboard-issued key they use for
evaluation; people read the inventory with ``audit.read`` scoped to the units they can
see. Governed tool calls and telemetry model calls feed the inventory too, through
``record_tool_dependency`` and ``InventoryModelListener``; both are best effort and
never fail the request that carries them.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import SQLAlchemyError

from aegis.api.dependencies import get_principal
from aegis.api.kernel import get_kernel
from aegis.api.principal import Principal
from aegis.inventory.components import ComponentKind
from aegis.inventory.events import (
    InvalidManifestError,
    ManifestRequest,
    ManifestResult,
    UsageBatchRequest,
    UsageResult,
)
from aegis.inventory.queries import InvalidCursorError, InventoryQueryService, decode_cursor
from aegis.inventory.repository import (
    CatalogFilters,
    SQLAlchemyInventoryReader,
    SQLAlchemyInventoryWriter,
)
from aegis.inventory.service import InventoryService, ModelUse
from aegis.inventory.views import AgentInventory, AgentSummaries, CatalogPage, ComponentDetail
from aegis.kernel.service import Kernel

logger = logging.getLogger(__name__)
router = APIRouter(tags=["inventory"])


def inventory_service(request: Request, kernel: Kernel) -> InventoryService:
    """Build the inventory service bound to this request's tenant transaction."""

    return InventoryService(
        SQLAlchemyInventoryWriter(kernel.session, kernel.org_id),
        tenant_id=str(kernel.org_id),
        metrics=request.app.state.metrics,
    )


# ----------------------------------------------------------------------------- ingest


async def _reporting_agent(principal: Principal, kernel: Kernel) -> UUID:
    if principal.kind != "api_key" or principal.agent_id is None:
        raise HTTPException(403, "Inventory is reported with an agent API key")
    agent = await kernel.agent(principal.agent_id, "agent.evaluate")
    return agent.id


@router.put("/v1/inventory/manifest", response_model=ManifestResult)
async def put_manifest(
    manifest: ManifestRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    kernel: Kernel = Depends(get_kernel),
) -> ManifestResult:
    agent_id = await _reporting_agent(principal, kernel)
    try:
        return await inventory_service(request, kernel).apply_manifest(agent_id, manifest)
    except InvalidManifestError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/v1/inventory/usage", status_code=202, response_model=UsageResult)
async def post_usage(
    batch: UsageBatchRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    kernel: Kernel = Depends(get_kernel),
) -> UsageResult:
    agent_id = await _reporting_agent(principal, kernel)
    return await inventory_service(request, kernel).ingest_usage(agent_id, batch.usages)


# ------------------------------------------------------------------------------ reads


@router.get("/v1/agents/{agent_id}/inventory", response_model=AgentInventory)
async def agent_inventory(
    agent_id: UUID,
    include_removed: bool = False,
    kernel: Kernel = Depends(get_kernel),
) -> AgentInventory:
    await kernel.agent(agent_id, "audit.read")
    return await _query_service(kernel).agent_inventory(
        agent_id, await _readable_units(kernel), include_removed=include_removed
    )


MAX_SUMMARY_AGENTS = 500


@router.get("/v1/inventory/agent-summaries", response_model=AgentSummaries)
async def agent_summaries(
    kernel: Kernel = Depends(get_kernel),
    agent_id: list[UUID] = Query(default_factory=list),
) -> AgentSummaries:
    """Inventory counts for many agents at once; agents outside readable units are omitted."""

    if len(agent_id) > MAX_SUMMARY_AGENTS:
        raise HTTPException(422, f"At most {MAX_SUMMARY_AGENTS} agents per request")
    if not agent_id:
        return AgentSummaries(summaries=[])
    return await _query_service(kernel).agent_summaries(
        frozenset(agent_id), await _readable_units(kernel)
    )


@router.get("/v1/inventory/components", response_model=CatalogPage)
async def list_components(
    kernel: Kernel = Depends(get_kernel),
    kind: ComponentKind | None = None,
    q: str | None = Query(default=None, max_length=200),
    parent_id: UUID | None = None,
    roots_only: bool = Query(
        default=False, description="Only top-level components (servers, plugins, models...)"
    ),
    cursor: str | None = Query(default=None, max_length=1024),
    limit: int = Query(default=100, ge=1, le=500),
) -> CatalogPage:
    try:
        after = decode_cursor(cursor) if cursor else None
    except InvalidCursorError as exc:
        raise HTTPException(400, str(exc)) from exc
    filters = CatalogFilters(
        unit_ids=await _readable_units(kernel),
        kind=kind,
        search=q.strip() if q else None,
        parent_id=parent_id,
        roots_only=roots_only,
        after=after,
        limit=limit,
    )
    return await _query_service(kernel).catalog(filters)


@router.get("/v1/inventory/components/{component_id}", response_model=ComponentDetail)
async def get_component(
    component_id: UUID, kernel: Kernel = Depends(get_kernel)
) -> ComponentDetail:
    detail = await _query_service(kernel).component_detail(
        component_id, await _readable_units(kernel)
    )
    if detail is None:
        raise HTTPException(404, "Component not found")
    return detail


def _query_service(kernel: Kernel) -> InventoryQueryService:
    return InventoryQueryService(SQLAlchemyInventoryReader(kernel.session, kernel.org_id))


async def _readable_units(kernel: Kernel) -> frozenset[UUID]:
    # The inventory reports what agents did, so it shares the activity permission.
    return frozenset(await kernel.allowed_units("inventory.read"))


# ------------------------------------------------------------- feeds from other paths


async def record_tool_dependency(
    request: Request,
    kernel: Kernel,
    agent_id: UUID,
    tool_name: str,
    tool_args: Mapping[str, Any] | None,
    occurred_at: datetime,
) -> None:
    """Record what a governed tool call used. Never fails the governance decision."""

    try:
        async with kernel.session.begin_nested():
            await inventory_service(request, kernel).record_tool_call(
                agent_id, tool_name, tool_args, occurred_at
            )
    except (SQLAlchemyError, LookupError):
        logger.exception(
            "Failed to record tool dependency",
            extra={"tenant_id": str(kernel.org_id), "agent_id": str(agent_id)},
        )


class InventoryModelListener:
    """Telemetry ``LlmCallListener`` that records the models each agent calls."""

    def __init__(self, request: Request, kernel: Kernel) -> None:
        self._request = request
        self._kernel = kernel

    async def on_llm_calls(self, agent_id: UUID, calls: Sequence[Any]) -> None:
        uses = [ModelUse(call.model, call.provider, call.occurred_at) for call in calls]
        if not uses:
            return
        try:
            async with self._kernel.session.begin_nested():
                await inventory_service(self._request, self._kernel).record_model_calls(
                    agent_id, uses
                )
        except (SQLAlchemyError, LookupError):
            logger.exception(
                "Failed to record model dependencies",
                extra={"tenant_id": str(self._kernel.org_id), "agent_id": str(agent_id)},
            )
