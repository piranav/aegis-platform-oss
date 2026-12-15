"""Query service composing inventory read models from the reader port."""

from __future__ import annotations

import base64
import binascii
import json
from collections import Counter
from dataclasses import replace
from uuid import UUID

from aegis.inventory.models import AgentDependency, InventoryComponent
from aegis.inventory.repository import (
    CatalogCursor,
    CatalogFilters,
    CatalogRecord,
    DependencyRecord,
    InventoryReader,
)
from aegis.inventory.views import (
    AgentInventory,
    AgentInventorySummary,
    AgentSummaries,
    CatalogEntry,
    CatalogPage,
    ComponentAgent,
    ComponentDetail,
    DependencyNode,
    DependencyStatus,
    InventorySummary,
)

COMPONENT_AGENTS_LIMIT = 200
COMPONENT_CHILDREN_LIMIT = 500


class InvalidCursorError(ValueError):
    """Raised when a pagination cursor was not issued by this service."""


def encode_cursor(cursor: CatalogCursor) -> str:
    raw = json.dumps({"k": cursor.kind, "p": cursor.path, "i": str(cursor.id)})
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(value: str) -> CatalogCursor:
    try:
        padded = value + "=" * (-len(value) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        return CatalogCursor(kind=str(data["k"]), path=str(data["p"]), id=UUID(data["i"]))
    except (binascii.Error, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise InvalidCursorError("Invalid pagination cursor") from exc


def dependency_status(edge: AgentDependency) -> DependencyStatus:
    if edge.declared:
        return "in_use" if edge.use_count else "unused"
    return "undeclared" if edge.use_count else "removed"


class InventoryQueryService:
    def __init__(self, reader: InventoryReader) -> None:
        self._reader = reader

    async def agent_inventory(
        self, agent_id: UUID, unit_ids: frozenset[UUID], *, include_removed: bool = False
    ) -> AgentInventory:
        records = await self._reader.agent_dependencies(agent_id, unit_ids)
        if not include_removed:
            records = [r for r in records if dependency_status(r.edge) != "removed"]
        roots = _build_tree(records)
        statuses = Counter(dependency_status(r.edge) for r in records)
        kinds = Counter(r.component.kind for r in records)
        return AgentInventory(
            agent_id=agent_id,
            summary=InventorySummary(
                components=len(records),
                by_kind=dict(kinds),
                by_status=dict(statuses),
                last_declared_at=max(
                    (r.edge.last_declared_at for r in records if r.edge.last_declared_at),
                    default=None,
                ),
                last_used_at=max(
                    (r.edge.last_used_at for r in records if r.edge.last_used_at), default=None
                ),
            ),
            dependencies=roots,
        )

    async def agent_summaries(
        self, agent_ids: frozenset[UUID], unit_ids: frozenset[UUID]
    ) -> AgentSummaries:
        records = await self._reader.agent_summaries(agent_ids, unit_ids)
        return AgentSummaries(
            summaries=[
                AgentInventorySummary(
                    agent_id=r.agent_id,
                    top_level_by_kind=r.top_level_by_kind,
                    by_status=r.by_status,
                    last_declared_at=r.last_declared_at,
                    last_used_at=r.last_used_at,
                )
                for r in records
            ]
        )

    async def catalog(self, filters: CatalogFilters) -> CatalogPage:
        # Fetch one extra row to learn whether another page exists without a COUNT.
        records = await self._reader.catalog(replace(filters, limit=filters.limit + 1))
        page, more = records[: filters.limit], len(records) > filters.limit
        next_cursor = None
        if more and page:
            last = page[-1].component
            next_cursor = encode_cursor(CatalogCursor(last.kind, last.path, last.id))
        return CatalogPage(components=[_catalog_entry(r) for r in page], next_cursor=next_cursor)

    async def component_detail(
        self, component_id: UUID, unit_ids: frozenset[UUID]
    ) -> ComponentDetail | None:
        record = await self._reader.component(component_id, unit_ids)
        if record is None:
            return None
        children = await self._reader.catalog(
            CatalogFilters(
                unit_ids=unit_ids, parent_id=component_id, limit=COMPONENT_CHILDREN_LIMIT
            )
        )
        agents = await self._reader.component_agents(
            component_id, unit_ids, COMPONENT_AGENTS_LIMIT + 1
        )
        return ComponentDetail(
            **_catalog_entry(record).model_dump(),
            children=[_catalog_entry(child) for child in children],
            agents=[
                ComponentAgent(
                    agent_id=agent.agent_id,
                    agent_name=agent.agent_name,
                    agent_kind=agent.agent_kind,
                    status=dependency_status(agent.edge),
                    declared=agent.edge.declared,
                    use_count=agent.edge.use_count,
                    last_used_at=agent.edge.last_used_at,
                    config_changed_at=agent.edge.config_changed_at,
                    details=agent.edge.details or {},
                )
                for agent in agents[:COMPONENT_AGENTS_LIMIT]
            ],
            agents_truncated=len(agents) > COMPONENT_AGENTS_LIMIT,
        )


def _build_tree(records: list[DependencyRecord]) -> list[DependencyNode]:
    """Nest edges under their parent component. Records arrive parents first."""

    nodes: dict[UUID, DependencyNode] = {}
    roots: list[DependencyNode] = []
    for record in records:
        node = _dependency_node(record)
        nodes[record.component.id] = node
        parent = nodes.get(record.component.parent_id) if record.component.parent_id else None
        # A child whose parent edge is filtered out still shows, at the top level.
        (parent.children if parent else roots).append(node)
    return roots


def _dependency_node(record: DependencyRecord) -> DependencyNode:
    component: InventoryComponent = record.component
    edge = record.edge
    return DependencyNode(
        component_id=component.id,
        kind=component.kind,
        name=component.name,
        path=component.path,
        description=component.description,
        provider=component.provider,
        status=dependency_status(edge),
        declared=edge.declared,
        declared_scope=edge.declared_scope,
        use_count=edge.use_count,
        first_used_at=edge.first_used_at,
        last_used_at=edge.last_used_at,
        first_declared_at=edge.first_declared_at,
        last_declared_at=edge.last_declared_at,
        config_changed_at=edge.config_changed_at,
        details=edge.details or {},
    )


def _catalog_entry(record: CatalogRecord) -> CatalogEntry:
    component = record.component
    return CatalogEntry(
        id=component.id,
        kind=component.kind,
        name=component.name,
        path=component.path,
        parent_id=component.parent_id,
        depth=component.depth,
        description=component.description,
        provider=component.provider,
        agent_count=record.agent_count,
        declaring_agents=record.declaring_agents,
        use_count=record.use_count,
        first_seen_at=component.first_seen_at,
        last_seen_at=component.last_seen_at,
        last_used_at=record.last_used_at,
        config_changed_at=record.config_changed_at,
    )
