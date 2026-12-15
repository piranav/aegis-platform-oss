"""Application service that turns manifests and observations into the agent inventory."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from aegis.inventory.components import ComponentKind, ComponentPath, InvalidComponentPathError
from aegis.inventory.events import (
    InvalidManifestError,
    ManifestRequest,
    ManifestResult,
    Usage,
    UsageResult,
    flatten_manifest,
    parse_usages,
)
from aegis.inventory.repository import (
    ComponentSighting,
    Declaration,
    InventoryWriter,
    UsageIncrement,
)
from aegis.inventory.resolution import ToolCall, ToolCallResolver

logger = logging.getLogger(__name__)


class InventoryMetrics(Protocol):
    def record_inventory_report(self, *, tenant_id: str, report: str, count: int) -> None: ...


@dataclass(frozen=True)
class ModelUse:
    """A model invocation observed through session telemetry."""

    model: str
    provider: str | None
    occurred_at: datetime


class InventoryService:
    """Maintain one tenant's inventory inside the caller's transaction.

    Every write is idempotent or commutative: re-sending a manifest only refreshes
    timestamps, and usage counts add, so callers may retry freely.
    """

    def __init__(
        self,
        writer: InventoryWriter,
        *,
        tenant_id: str,
        resolver: ToolCallResolver | None = None,
        metrics: InventoryMetrics | None = None,
    ) -> None:
        self._writer = writer
        self._tenant_id = tenant_id
        self._resolver = resolver or ToolCallResolver()
        self._metrics = metrics

    async def apply_manifest(
        self, agent_id: UUID, manifest: ManifestRequest, *, received_at: datetime | None = None
    ) -> ManifestResult:
        """Replace the agent's declarations for ``manifest.scope`` with this snapshot.

        Raises ``InvalidManifestError`` for structural errors; nothing is written then.
        """

        declared = flatten_manifest(manifest)
        received_at = received_at or datetime.now(UTC)
        unit_id = await self._writer.agent_unit(agent_id)
        ids = await self._writer.upsert_components(
            [
                ComponentSighting(
                    item.path,
                    received_at,
                    description=item.node.description,
                    provider=item.node.provider,
                )
                for item in declared
            ]
        )
        declarations = [
            Declaration(ids[item.path.identity], item.config_hash, item.details())
            for item in declared
        ]
        changed = await self._writer.declare(
            agent_id, unit_id, declarations, scope=manifest.scope, declared_at=received_at
        )
        undeclared = await self._writer.undeclare_missing(
            agent_id, manifest.scope, {d.component_id for d in declarations}
        )
        self._count("manifest_component", len(declarations))
        return ManifestResult(declared=len(declarations), changed=changed, undeclared=undeclared)

    async def ingest_usage(
        self, agent_id: UUID, raw_usages: Sequence[Mapping[str, Any]]
    ) -> UsageResult:
        usages, rejected = parse_usages(raw_usages)
        await self.record_usages(agent_id, usages)
        self._count("usage", len(usages))
        if rejected:
            logger.info(
                "Rejected inventory usage items",
                extra={"tenant_id": self._tenant_id, "rejected": len(rejected)},
            )
        return UsageResult(accepted=len(usages), rejected=rejected)

    async def record_tool_call(
        self,
        agent_id: UUID,
        tool_name: str,
        tool_args: Mapping[str, Any] | None,
        occurred_at: datetime,
    ) -> ComponentPath | None:
        """Record the components a governed tool call used; return the first of them."""

        paths = self._resolver.resolve_all(ToolCall(tool_name, tool_args or {}))
        if paths:
            await self.record_usages(agent_id, [Usage(path, 1, occurred_at) for path in paths])
        return paths[0] if paths else None

    async def record_model_calls(self, agent_id: UUID, calls: Iterable[ModelUse]) -> None:
        """Record models observed in session telemetry (an ``LlmCallListener``)."""

        usages: list[Usage] = []
        providers: dict[str, str] = {}
        for call in calls:
            try:
                path = ComponentPath.of((ComponentKind.MODEL, call.model))
            except InvalidComponentPathError:
                continue
            usages.append(Usage(path, 1, call.occurred_at))
            if call.provider:
                providers[path.identity] = call.provider
        await self.record_usages(agent_id, usages, providers=providers)

    async def record_usages(
        self,
        agent_id: UUID,
        usages: Sequence[Usage],
        *,
        providers: Mapping[str, str] | None = None,
    ) -> None:
        """Count each usage against its component and every ancestor.

        A call to ``github / create_issue`` is also a use of the ``github`` server, so
        "when was this server last used" never needs a tree walk at read time.
        """

        if not usages:
            return
        usages = [*usages, *await self._plugin_usages(agent_id, usages)]
        totals: dict[str, _Tally] = {}
        sightings: list[ComponentSighting] = []
        for usage in usages:
            sightings.append(
                ComponentSighting(
                    usage.path,
                    usage.occurred_at,
                    provider=(providers or {}).get(usage.path.identity),
                )
            )
            for ancestor in usage.path.lineage():
                tally = totals.setdefault(ancestor.identity, _Tally())
                tally.add(usage.count, usage.occurred_at)
        unit_id = await self._writer.agent_unit(agent_id)
        ids = await self._writer.upsert_components(sightings)
        await self._writer.add_usage(
            agent_id,
            unit_id,
            [
                UsageIncrement(ids[identity], tally.count, tally.first, tally.last)
                for identity, tally in totals.items()
            ],
        )

    async def _plugin_usages(self, agent_id: UUID, usages: Sequence[Usage]) -> list[Usage]:
        """A use of an MCP server a plugin starts is also a use of that plugin.

        Assistants name plugin servers at the top level (``mcp__plugin_<p>_<s>__...`` in
        Claude Code, the server's own name in Codex), so the path alone never reaches the
        plugin; the manifest records which plugin declared each server.
        """

        roots = {
            usage.path.segments[0]: ComponentPath(usage.path.segments[:1])
            for usage in usages
            if usage.path.segments[0].kind == ComponentKind.MCP_SERVER
        }
        if not roots:
            return []
        owners = await self._writer.owning_plugins(
            agent_id, [root.identity for root in roots.values()]
        )
        found: list[Usage] = []
        for usage in usages:
            root = roots.get(usage.path.segments[0])
            plugin = owners.get(root.identity) if root else None
            if plugin:
                try:
                    path = ComponentPath.of((ComponentKind.PLUGIN, plugin))
                except InvalidComponentPathError:
                    continue
                found.append(Usage(path, usage.count, usage.occurred_at))
        return found

    def _count(self, report: str, count: int) -> None:
        if self._metrics is not None and count:
            self._metrics.record_inventory_report(
                tenant_id=self._tenant_id, report=report, count=count
            )


class _Tally:
    __slots__ = ("count", "first", "last")

    def __init__(self) -> None:
        self.count = 0
        self.first: datetime | None = None
        self.last: datetime | None = None

    def add(self, count: int, at: datetime) -> None:
        self.count += count
        self.first = at if self.first is None or at < self.first else self.first
        self.last = at if self.last is None or at > self.last else self.last


__all__ = ["InvalidManifestError", "InventoryService", "ModelUse"]
