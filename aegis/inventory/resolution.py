"""Resolve a governed tool call to the components it used.

Every agent that calls ``/v1/evaluate`` reports usage without any SDK changes: the
tool name and arguments already say which MCP server, skill, or subagent was involved,
once you know each runtime's naming convention. Conventions are strategies tried in
order, so supporting a new runtime means adding one class, not editing the others.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from aegis.inventory.components import ComponentKind, ComponentPath, InvalidComponentPathError


@dataclass(frozen=True)
class ToolCall:
    tool_name: str
    tool_args: Mapping[str, Any] = field(default_factory=dict)


class ResolutionStrategy(Protocol):
    def resolve(self, call: ToolCall) -> ComponentPath | None:
        """Return the component path, or None if this convention does not apply."""


class McpToolNames:
    """``mcp__<server>__<tool>``: how Claude Code, the Claude Agent SDK, and Codex name
    MCP tools. Server names may contain single underscores, so split on the first
    double underscore after the prefix."""

    PREFIX = "mcp__"

    def resolve(self, call: ToolCall) -> ComponentPath | None:
        if not call.tool_name.startswith(self.PREFIX):
            return None
        server, separator, tool = call.tool_name[len(self.PREFIX) :].partition("__")
        if not separator or not server or not tool:
            return None
        return ComponentPath.of((ComponentKind.MCP_SERVER, server), (ComponentKind.TOOL, tool))


class ClaudeSkillInvocations:
    """Claude's ``Skill`` tool. Plugin skills are namespaced ``<plugin>:<skill>``."""

    TOOL_NAMES = frozenset({"Skill"})

    def resolve(self, call: ToolCall) -> ComponentPath | None:
        if call.tool_name not in self.TOOL_NAMES:
            return None
        skill = _string_arg(call.tool_args, "skill", "command", "name")
        if not skill:
            return None
        plugin, separator, name = skill.partition(":")
        if separator and plugin and name:
            return ComponentPath.of((ComponentKind.PLUGIN, plugin), (ComponentKind.SKILL, name))
        return ComponentPath.of((ComponentKind.SKILL, skill))


class ClaudeSubagentInvocations:
    """Claude's ``Task``/``Agent`` tool delegating to a named subagent."""

    TOOL_NAMES = frozenset({"Task", "Agent"})

    def resolve(self, call: ToolCall) -> ComponentPath | None:
        if call.tool_name not in self.TOOL_NAMES:
            return None
        subagent = _string_arg(call.tool_args, "subagent_type", "agent", "agent_name")
        if not subagent:
            return None
        plugin, separator, name = subagent.partition(":")
        if separator and plugin and name:
            return ComponentPath.of((ComponentKind.PLUGIN, plugin), (ComponentKind.SUBAGENT, name))
        return ComponentPath.of((ComponentKind.SUBAGENT, subagent))


class PlainTools:
    """Fallback: the call is a tool of the agent itself (a function or built-in tool)."""

    def resolve(self, call: ToolCall) -> ComponentPath | None:
        return ComponentPath.of((ComponentKind.TOOL, call.tool_name)) if call.tool_name else None


class CodexCodeMode:
    """Codex's code mode: one ``exec`` call runs model-written JavaScript that calls the
    real tools (``tools.exec_command(...)``, ``tools.mcp__docs__search(...)``) and opens
    skills by reading their ``SKILL.md``. Those nested tools and skills are what the call
    used; ``exec`` itself is only the wrapper. Only applies to calls the Aegis plugin
    marked as coming from Codex, so another agent's tool named ``exec`` is untouched."""

    TOOL_NAMES = frozenset({"exec"})
    # tools.name(...) or tools["name"](...)
    NESTED_TOOL = re.compile(
        r"\btools\s*(?:\.\s*([A-Za-z_][\w-]*)|\[\s*[\"']([^\"']+)[\"']\s*\])\s*\("
    )
    # <codex home>/plugins/cache/<marketplace>/<plugin>/<version>/skills/<skill>/SKILL.md,
    # or a standalone skill folder: .../skills/<skill>/SKILL.md.
    SKILL_FILE = re.compile(
        r"(?:plugins/cache/[^/\s\"']+/([^/\s\"']+)/[^/\s\"']+/)?skills/([^/\s\"']+)/SKILL\.md"
    )
    MAX_NESTED = 50

    def nested(self, call: ToolCall) -> list[ToolCall] | None:
        if call.tool_name not in self.TOOL_NAMES:
            return None
        marker = call.tool_args.get("_aegis")
        if not isinstance(marker, Mapping) or marker.get("tool") != "codex":
            return None
        text = "\n".join(_strings({k: v for k, v in call.tool_args.items() if k != "_aegis"}))
        found: dict[tuple[str, str], ToolCall] = {}
        for match in self.NESTED_TOOL.finditer(text):
            name = match.group(1) or match.group(2)
            found.setdefault(("tool", name), ToolCall(name))
        for match in self.SKILL_FILE.finditer(text):
            plugin, skill = match.group(1), match.group(2)
            name = f"{plugin}:{skill}" if plugin else skill
            found.setdefault(("skill", name), ToolCall("Skill", {"skill": name}))
        return list(found.values())[: self.MAX_NESTED]


DEFAULT_STRATEGIES: tuple[ResolutionStrategy, ...] = (
    McpToolNames(),
    ClaudeSkillInvocations(),
    ClaudeSubagentInvocations(),
    PlainTools(),
)


class ToolCallResolver:
    """Chain of responsibility over naming conventions; the first match wins."""

    def __init__(
        self,
        strategies: Sequence[ResolutionStrategy] = DEFAULT_STRATEGIES,
        wrappers: Sequence[CodexCodeMode] = (CodexCodeMode(),),
    ) -> None:
        self._strategies = tuple(strategies)
        self._wrappers = tuple(wrappers)

    def resolve_all(self, call: ToolCall) -> list[ComponentPath]:
        """Every component a call used: the tools and skills inside a wrapper call such as
        Codex's ``exec``, else the one component the call itself resolves to."""

        for wrapper in self._wrappers:
            nested = wrapper.nested(call)
            if nested is not None:
                paths = [self.resolve(inner) for inner in nested]
                return [path for path in paths if path is not None]
        path = self.resolve(call)
        return [path] if path is not None else []

    def resolve(self, call: ToolCall) -> ComponentPath | None:
        for strategy in self._strategies:
            try:
                path = strategy.resolve(call)
            except InvalidComponentPathError:
                # A name too long or malformed for the inventory is not a usage we can
                # record; fall through so a later convention may still classify it.
                continue
            if path is not None:
                return path
        return None


def _strings(value: Any, depth: int = 0) -> Iterator[str]:
    if depth > 4:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item, depth + 1)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item, depth + 1)


def _string_arg(args: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None
