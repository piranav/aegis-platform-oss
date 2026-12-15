"""Persistence for the agent inventory.

The write side is built from set-based idempotent upserts: a manifest of any size costs
one statement per tree level plus two for the edges, and usage increments are
commutative, so concurrent batches and SDK retries converge. Rows in each statement are
sorted by key so concurrent writers lock in the same order and cannot deadlock.

Reads run inside the caller's tenant-scoped transaction, so PostgreSQL RLS is the final
isolation boundary; every statement also filters ``organization_id`` explicitly and
edges are filtered by the units the reader may see.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import Select, and_, case, distinct, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.db.models import Agent
from aegis.inventory.components import ComponentKind, ComponentPath
from aegis.inventory.models import AgentDependency, InventoryComponent

# --------------------------------------------------------------------------- write side


@dataclass(frozen=True)
class ComponentSighting:
    """A component seen in a manifest or a usage report, with optional descriptive data."""

    path: ComponentPath
    seen_at: datetime
    description: str | None = None
    provider: str | None = None


@dataclass(frozen=True)
class Declaration:
    component_id: UUID
    config_hash: str
    details: dict[str, Any]


@dataclass(frozen=True)
class UsageIncrement:
    component_id: UUID
    count: int
    first_used_at: datetime
    last_used_at: datetime


class InventoryWriter(Protocol):
    async def agent_unit(self, agent_id: UUID) -> UUID: ...

    async def upsert_components(self, sightings: Sequence[ComponentSighting]) -> dict[str, UUID]:
        """Create or refresh components (ancestors included); map identity -> id."""

    async def declare(
        self,
        agent_id: UUID,
        unit_id: UUID,
        declarations: Sequence[Declaration],
        *,
        scope: str,
        declared_at: datetime,
    ) -> int:
        """Upsert declarations; return how many changed configuration."""

    async def undeclare_missing(self, agent_id: UUID, scope: str, keep: set[UUID]) -> int: ...

    async def add_usage(
        self, agent_id: UUID, unit_id: UUID, increments: Sequence[UsageIncrement]
    ) -> None: ...

    async def owning_plugins(self, agent_id: UUID, identities: Sequence[str]) -> dict[str, str]:
        """For components the agent declared as started by a plugin, that plugin's name."""


class SQLAlchemyInventoryWriter:
    def __init__(self, session: AsyncSession, organization_id: UUID) -> None:
        self._session = session
        self._org_id = organization_id

    async def agent_unit(self, agent_id: UUID) -> UUID:
        unit_id = await self._session.scalar(
            select(Agent.unit_id).where(
                Agent.organization_id == self._org_id, Agent.id == agent_id
            )
        )
        if unit_id is None:
            raise LookupError(f"Agent {agent_id} does not exist in this organization")
        return unit_id

    async def upsert_components(self, sightings: Sequence[ComponentSighting]) -> dict[str, UUID]:
        merged = _merge_sightings(sightings)
        ids: dict[str, UUID] = {}
        by_depth: dict[int, list[ComponentSighting]] = defaultdict(list)
        for sighting in merged.values():
            by_depth[sighting.path.depth].append(sighting)
        # Parents first: each level needs the ids of the level above for parent_id.
        for depth in sorted(by_depth):
            level = sorted(by_depth[depth], key=lambda s: s.path.identity)
            statement = insert(InventoryComponent).values(
                [self._component_row(sighting, ids) for sighting in level]
            )
            statement = statement.on_conflict_do_update(
                constraint="uq_inventory_components_identity",
                set_={
                    "last_seen_at": func.greatest(
                        InventoryComponent.last_seen_at, statement.excluded.last_seen_at
                    ),
                    "first_seen_at": func.least(
                        InventoryComponent.first_seen_at, statement.excluded.first_seen_at
                    ),
                    "description": func.coalesce(
                        statement.excluded.description, InventoryComponent.description
                    ),
                    "provider": func.coalesce(
                        statement.excluded.provider, InventoryComponent.provider
                    ),
                },
            ).returning(InventoryComponent.identity, InventoryComponent.id)
            for identity, component_id in (await self._session.execute(statement)).all():
                ids[identity] = component_id
        return ids

    async def declare(
        self,
        agent_id: UUID,
        unit_id: UUID,
        declarations: Sequence[Declaration],
        *,
        scope: str,
        declared_at: datetime,
    ) -> int:
        if not declarations:
            return 0
        rows = [
            {
                "organization_id": self._org_id,
                "agent_id": agent_id,
                "unit_id": unit_id,
                "component_id": declaration.component_id,
                "declared": True,
                "declared_scope": scope,
                "first_declared_at": declared_at,
                "last_declared_at": declared_at,
                "config_hash": declaration.config_hash,
                "details": declaration.details,
            }
            for declaration in sorted(declarations, key=lambda d: d.component_id)
        ]
        statement = insert(AgentDependency).values(rows)
        changed = and_(
            AgentDependency.config_hash.is_not(None),
            AgentDependency.config_hash != statement.excluded.config_hash,
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_agent_dependencies_edge",
            set_={
                "declared": True,
                "declared_scope": statement.excluded.declared_scope,
                "unit_id": statement.excluded.unit_id,
                "first_declared_at": func.coalesce(
                    AgentDependency.first_declared_at, statement.excluded.first_declared_at
                ),
                "last_declared_at": statement.excluded.last_declared_at,
                "config_changed_at": case(
                    (changed, statement.excluded.last_declared_at),
                    else_=AgentDependency.config_changed_at,
                ),
                "config_hash": statement.excluded.config_hash,
                "details": statement.excluded.details,
            },
        ).returning(
            (AgentDependency.config_changed_at == AgentDependency.last_declared_at).label(
                "changed"
            )
        )
        return sum(
            1 for (was_changed,) in (await self._session.execute(statement)).all() if was_changed
        )

    async def undeclare_missing(self, agent_id: UUID, scope: str, keep: set[UUID]) -> int:
        statement = update(AgentDependency).where(
            AgentDependency.organization_id == self._org_id,
            AgentDependency.agent_id == agent_id,
            AgentDependency.declared.is_(True),
            AgentDependency.declared_scope == scope,
        )
        if keep:
            statement = statement.where(AgentDependency.component_id.not_in(keep))
        result = await self._session.execute(statement.values(declared=False))
        return result.rowcount or 0

    async def add_usage(
        self, agent_id: UUID, unit_id: UUID, increments: Sequence[UsageIncrement]
    ) -> None:
        if not increments:
            return
        rows = [
            {
                "organization_id": self._org_id,
                "agent_id": agent_id,
                "unit_id": unit_id,
                "component_id": increment.component_id,
                "use_count": increment.count,
                "first_used_at": increment.first_used_at,
                "last_used_at": increment.last_used_at,
            }
            for increment in sorted(increments, key=lambda i: i.component_id)
        ]
        statement = insert(AgentDependency).values(rows)
        await self._session.execute(
            statement.on_conflict_do_update(
                constraint="uq_agent_dependencies_edge",
                set_={
                    "use_count": AgentDependency.use_count + statement.excluded.use_count,
                    # LEAST/GREATEST skip NULLs, so first use on a declared edge works.
                    "first_used_at": func.least(
                        AgentDependency.first_used_at, statement.excluded.first_used_at
                    ),
                    "last_used_at": func.greatest(
                        AgentDependency.last_used_at, statement.excluded.last_used_at
                    ),
                },
            )
        )

    async def owning_plugins(self, agent_id: UUID, identities: Sequence[str]) -> dict[str, str]:
        if not identities:
            return {}
        plugin = AgentDependency.details["attributes"]["plugin"].astext
        rows = await self._session.execute(
            select(InventoryComponent.identity, plugin.label("plugin"))
            .join(
                AgentDependency,
                and_(
                    AgentDependency.organization_id == InventoryComponent.organization_id,
                    AgentDependency.component_id == InventoryComponent.id,
                ),
            )
            .where(
                InventoryComponent.organization_id == self._org_id,
                InventoryComponent.identity.in_(list(set(identities))),
                AgentDependency.agent_id == agent_id,
                plugin.is_not(None),
            )
        )
        return {row.identity: row.plugin for row in rows if row.plugin}

    def _component_row(self, sighting: ComponentSighting, ids: dict[str, UUID]) -> dict[str, Any]:
        parent = sighting.path.parent
        return {
            "organization_id": self._org_id,
            "identity": sighting.path.identity,
            "parent_id": ids[parent.identity] if parent else None,
            "kind": sighting.path.leaf.kind.value,
            "name": sighting.path.leaf.name,
            "path": sighting.path.display,
            "depth": sighting.path.depth,
            "description": sighting.description,
            "provider": sighting.provider,
            "first_seen_at": sighting.seen_at,
            "last_seen_at": sighting.seen_at,
        }


def _merge_sightings(sightings: Sequence[ComponentSighting]) -> dict[str, ComponentSighting]:
    """One sighting per identity, ancestors added; one INSERT may not touch a row twice."""

    merged: dict[str, ComponentSighting] = {}
    for sighting in sightings:
        for ancestor in sighting.path.lineage():
            current = merged.get(ancestor.identity)
            is_leaf = ancestor == sighting.path
            candidate = sighting if is_leaf else ComponentSighting(ancestor, sighting.seen_at)
            if current is None:
                merged[ancestor.identity] = candidate
            else:
                merged[ancestor.identity] = ComponentSighting(
                    ancestor,
                    max(current.seen_at, candidate.seen_at),
                    description=candidate.description or current.description,
                    provider=candidate.provider or current.provider,
                )
    return merged


# ---------------------------------------------------------------------------- read side


@dataclass(frozen=True)
class DependencyRecord:
    component: InventoryComponent
    edge: AgentDependency


@dataclass(frozen=True)
class CatalogCursor:
    """Keyset position: the catalog is ordered by (kind, path, id)."""

    kind: str
    path: str
    id: UUID


@dataclass(frozen=True)
class CatalogFilters:
    unit_ids: frozenset[UUID]
    kind: ComponentKind | None = None
    search: str | None = None
    parent_id: UUID | None = None
    roots_only: bool = False
    after: CatalogCursor | None = None
    limit: int = 100


@dataclass(frozen=True)
class CatalogRecord:
    component: InventoryComponent
    agent_count: int
    declaring_agents: int
    use_count: int
    last_used_at: datetime | None
    config_changed_at: datetime | None


@dataclass(frozen=True)
class ComponentAgentRecord:
    agent_id: UUID
    agent_name: str
    agent_kind: str
    edge: AgentDependency


@dataclass(frozen=True)
class AgentSummaryRecord:
    agent_id: UUID
    top_level_by_kind: dict[str, int]
    by_status: dict[str, int]
    last_declared_at: datetime | None
    last_used_at: datetime | None


class InventoryReader(Protocol):
    async def agent_dependencies(
        self, agent_id: UUID, unit_ids: frozenset[UUID]
    ) -> list[DependencyRecord]: ...

    async def catalog(self, filters: CatalogFilters) -> list[CatalogRecord]: ...

    async def agent_summaries(
        self, agent_ids: frozenset[UUID], unit_ids: frozenset[UUID]
    ) -> list[AgentSummaryRecord]: ...

    async def component(
        self, component_id: UUID, unit_ids: frozenset[UUID]
    ) -> CatalogRecord | None: ...

    async def component_agents(
        self, component_id: UUID, unit_ids: frozenset[UUID], limit: int
    ) -> list[ComponentAgentRecord]: ...


class SQLAlchemyInventoryReader:
    def __init__(self, session: AsyncSession, organization_id: UUID) -> None:
        self._session = session
        self._org_id = organization_id

    async def agent_dependencies(
        self, agent_id: UUID, unit_ids: frozenset[UUID]
    ) -> list[DependencyRecord]:
        rows = await self._session.execute(
            select(InventoryComponent, AgentDependency)
            .join(AgentDependency, self._edge_join())
            .where(
                InventoryComponent.organization_id == self._org_id,
                AgentDependency.agent_id == agent_id,
                AgentDependency.unit_id.in_(unit_ids),
            )
            .order_by(InventoryComponent.depth, InventoryComponent.kind, InventoryComponent.path)
        )
        return [DependencyRecord(component, edge) for component, edge in rows.all()]

    async def agent_summaries(
        self, agent_ids: frozenset[UUID], unit_ids: frozenset[UUID]
    ) -> list[AgentSummaryRecord]:
        """Counts for many agents in one query, for list views (e.g. people's assistants)."""

        status = case(
            (
                AgentDependency.declared.is_(True),
                case((AgentDependency.use_count > 0, "in_use"), else_="unused"),
            ),
            else_="undeclared",
        )
        rows = (
            await self._session.execute(
                select(
                    AgentDependency.agent_id,
                    InventoryComponent.kind,
                    InventoryComponent.depth,
                    status.label("status"),
                    func.count().label("count"),
                    func.max(AgentDependency.last_declared_at).label("last_declared_at"),
                    func.max(AgentDependency.last_used_at).label("last_used_at"),
                )
                .join(InventoryComponent, self._edge_join())
                .where(
                    AgentDependency.organization_id == self._org_id,
                    AgentDependency.agent_id.in_(agent_ids),
                    AgentDependency.unit_id.in_(unit_ids),
                    self._live_edge(),
                )
                .group_by(
                    AgentDependency.agent_id,
                    InventoryComponent.kind,
                    InventoryComponent.depth,
                    status,
                )
            )
        ).all()
        summaries: dict[UUID, AgentSummaryRecord] = {}
        for row in rows:
            summary = summaries.setdefault(
                row.agent_id, AgentSummaryRecord(row.agent_id, {}, {}, None, None)
            )
            if row.depth == 1:
                kinds = summary.top_level_by_kind
                kinds[row.kind] = kinds.get(row.kind, 0) + row.count
            summary.by_status[row.status] = summary.by_status.get(row.status, 0) + row.count
            summaries[row.agent_id] = AgentSummaryRecord(
                row.agent_id,
                summary.top_level_by_kind,
                summary.by_status,
                _latest(summary.last_declared_at, row.last_declared_at),
                _latest(summary.last_used_at, row.last_used_at),
            )
        return list(summaries.values())

    async def catalog(self, filters: CatalogFilters) -> list[CatalogRecord]:
        query = self._catalog_query(filters.unit_ids)
        if filters.kind is not None:
            query = query.where(InventoryComponent.kind == filters.kind.value)
        if filters.parent_id is not None:
            query = query.where(InventoryComponent.parent_id == filters.parent_id)
        elif filters.roots_only:
            query = query.where(InventoryComponent.parent_id.is_(None))
        if filters.search:
            escaped = filters.search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            query = query.where(InventoryComponent.path.ilike(f"%{escaped}%", escape="\\"))
        if filters.after is not None:
            query = query.where(
                tuple_(InventoryComponent.kind, InventoryComponent.path, InventoryComponent.id)
                > tuple_(filters.after.kind, filters.after.path, filters.after.id)
            )
        query = query.order_by(
            InventoryComponent.kind, InventoryComponent.path, InventoryComponent.id
        ).limit(filters.limit)
        return [self._catalog_record(row) for row in (await self._session.execute(query)).all()]

    async def component(
        self, component_id: UUID, unit_ids: frozenset[UUID]
    ) -> CatalogRecord | None:
        query = self._catalog_query(unit_ids).where(InventoryComponent.id == component_id)
        row = (await self._session.execute(query)).first()
        return self._catalog_record(row) if row else None

    async def component_agents(
        self, component_id: UUID, unit_ids: frozenset[UUID], limit: int
    ) -> list[ComponentAgentRecord]:
        rows = await self._session.execute(
            select(Agent.id, Agent.name, Agent.kind, AgentDependency)
            .join(
                AgentDependency,
                and_(
                    AgentDependency.organization_id == Agent.organization_id,
                    AgentDependency.agent_id == Agent.id,
                ),
            )
            .where(
                Agent.organization_id == self._org_id,
                AgentDependency.component_id == component_id,
                AgentDependency.unit_id.in_(unit_ids),
                self._live_edge(),
            )
            .order_by(AgentDependency.last_used_at.desc().nulls_last(), Agent.name)
            .limit(limit)
        )
        return [
            ComponentAgentRecord(agent_id, name, kind, edge)
            for agent_id, name, kind, edge in rows.all()
        ]

    def _catalog_query(self, unit_ids: frozenset[UUID]) -> Select:
        # Only components with at least one edge the reader can see are listed, so a
        # team never learns what another team's agents depend on.
        return (
            select(
                InventoryComponent,
                func.count(distinct(AgentDependency.agent_id)).label("agent_count"),
                func.count(distinct(AgentDependency.agent_id))
                .filter(AgentDependency.declared.is_(True))
                .label("declaring_agents"),
                func.coalesce(func.sum(AgentDependency.use_count), 0).label("use_count"),
                func.max(AgentDependency.last_used_at).label("last_used_at"),
                func.max(AgentDependency.config_changed_at).label("config_changed_at"),
            )
            .join(AgentDependency, self._edge_join())
            .where(
                InventoryComponent.organization_id == self._org_id,
                AgentDependency.unit_id.in_(unit_ids),
                self._live_edge(),
            )
            .group_by(InventoryComponent.id)
        )

    @staticmethod
    def _live_edge() -> Any:
        """Edges that still say something: declared now, or used at some point.

        An edge that was declared, then undeclared without ever being used, is history
        for the agent view (``include_removed``), not a current dependency.
        """

        return or_(AgentDependency.declared.is_(True), AgentDependency.use_count > 0)

    @staticmethod
    def _edge_join() -> Any:
        return and_(
            AgentDependency.organization_id == InventoryComponent.organization_id,
            AgentDependency.component_id == InventoryComponent.id,
        )

    @staticmethod
    def _catalog_record(row: Any) -> CatalogRecord:
        return CatalogRecord(
            component=row.InventoryComponent,
            agent_count=row.agent_count,
            declaring_agents=row.declaring_agents,
            use_count=int(row.use_count),
            last_used_at=row.last_used_at,
            config_changed_at=row.config_changed_at,
        )


def _latest(a: datetime | None, b: datetime | None) -> datetime | None:
    return max((value for value in (a, b) if value is not None), default=None)
