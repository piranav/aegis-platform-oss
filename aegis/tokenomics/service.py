"""Recompute a session's token attribution when its telemetry changes."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from uuid import UUID

from aegis.inventory.components import ComponentKind, ComponentPath, InvalidComponentPathError
from aegis.inventory.resolution import ToolCall, ToolCallResolver
from aegis.tokenomics.attribution import ToolRow, attribute
from aegis.tokenomics.repository import TokenomicsRepository

logger = logging.getLogger(__name__)
UNKNOWN_TOOL = ComponentPath.of((ComponentKind.TOOL, "unidentified tool"))


class ComponentResolver:
    """A tool call's component: the client's explicit path, else the naming conventions
    the inventory uses (``mcp__server__tool``, ``Skill``, ``Task``...)."""

    def __init__(self, resolver: ToolCallResolver | None = None) -> None:
        self._resolver = resolver or ToolCallResolver()

    def __call__(self, tool: ToolRow) -> ComponentPath:
        if tool.component:
            try:
                return ComponentPath.of(*((s["kind"], s["name"]) for s in tool.component))
            except (InvalidComponentPathError, KeyError, ValueError):
                pass
        if not tool.name:
            return UNKNOWN_TOOL
        args = {"skill": tool.target, "subagent_type": tool.target} if tool.target else {}
        return self._resolver.resolve(ToolCall(tool.name, args)) or UNKNOWN_TOOL


class TokenAttributionService:
    """A telemetry ``SessionActivityListener``: keeps ``session_token_drivers`` current."""

    def __init__(self, repository: TokenomicsRepository, resolve: ComponentResolver | None = None):
        self._repository = repository
        self._resolve = resolve or ComponentResolver()

    async def on_sessions_changed(self, agent_id: UUID, session_ids: Iterable[UUID]) -> None:
        for session_id in session_ids:
            await self.recompute(session_id)

    async def recompute(self, session_id: UUID) -> None:
        calls, tools = await self._repository.session_inputs(session_id)
        await self._repository.replace_drivers(session_id, attribute(calls, tools, self._resolve))
