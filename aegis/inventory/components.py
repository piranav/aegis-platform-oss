"""Component identity: what a dependency is, independent of which agent uses it.

A component is identified by its path from a root component, e.g.
``mcp_server:github / tool:create_issue``. The same path reported by two agents is the
same org-wide component, which is what lets the catalog answer "which agents use the
github MCP server". Agent-specific configuration (where the server runs, its version)
lives on the dependency edge, not on the component.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum

MAX_NAME_CHARS = 200
MAX_DEPTH = 4


class ComponentKind(StrEnum):
    MODEL = "model"
    TOOL = "tool"
    MCP_SERVER = "mcp_server"
    # A remote service the model provider calls on the agent's behalf (OpenAI hosted
    # MCP and connectors). Its traffic never passes through the agent runtime, so
    # Aegis tool guardrails cannot see or gate it: worth a separate kind.
    CONNECTOR = "connector"
    SKILL = "skill"
    PLUGIN = "plugin"
    SUBAGENT = "subagent"
    # Another agent reached over a network protocol such as A2A.
    REMOTE_AGENT = "remote_agent"


# Which kinds may contain which. Servers expose tools; plugins bundle anything a
# runtime can load; subagents have their own tools, servers, skills, and model.
_CHILD_KINDS: dict[ComponentKind, frozenset[ComponentKind]] = {
    ComponentKind.MCP_SERVER: frozenset({ComponentKind.TOOL}),
    ComponentKind.CONNECTOR: frozenset({ComponentKind.TOOL}),
    ComponentKind.REMOTE_AGENT: frozenset({ComponentKind.TOOL, ComponentKind.SKILL}),
    ComponentKind.PLUGIN: frozenset(
        {
            ComponentKind.TOOL,
            ComponentKind.MCP_SERVER,
            ComponentKind.SKILL,
            ComponentKind.SUBAGENT,
        }
    ),
    ComponentKind.SUBAGENT: frozenset(set(ComponentKind) - {ComponentKind.PLUGIN}),
}


class InvalidComponentPathError(ValueError):
    """Raised when a path nests kinds that cannot contain each other."""


def can_contain(parent: ComponentKind, child: ComponentKind) -> bool:
    return child in _CHILD_KINDS.get(parent, frozenset())


@dataclass(frozen=True, slots=True)
class PathSegment:
    kind: ComponentKind
    name: str


@dataclass(frozen=True, slots=True)
class ComponentPath:
    """A validated root-to-leaf path. Immutable and hashable, so usable as a dict key."""

    segments: tuple[PathSegment, ...]

    def __post_init__(self) -> None:
        if not self.segments:
            raise InvalidComponentPathError("a component path needs at least one segment")
        if len(self.segments) > MAX_DEPTH:
            raise InvalidComponentPathError(f"component paths are at most {MAX_DEPTH} deep")
        for segment in self.segments:
            if not segment.name or len(segment.name) > MAX_NAME_CHARS:
                raise InvalidComponentPathError(
                    f"component names must be 1-{MAX_NAME_CHARS} characters"
                )
        for parent, child in zip(self.segments, self.segments[1:], strict=False):
            if not can_contain(parent.kind, child.kind):
                raise InvalidComponentPathError(f"a {parent.kind} cannot contain a {child.kind}")

    @classmethod
    def of(cls, *pairs: tuple[ComponentKind | str, str]) -> ComponentPath:
        return cls(tuple(PathSegment(ComponentKind(kind), name.strip()) for kind, name in pairs))

    @property
    def leaf(self) -> PathSegment:
        return self.segments[-1]

    @property
    def depth(self) -> int:
        return len(self.segments)

    @property
    def parent(self) -> ComponentPath | None:
        return ComponentPath(self.segments[:-1]) if len(self.segments) > 1 else None

    def child(self, kind: ComponentKind | str, name: str) -> ComponentPath:
        return ComponentPath((*self.segments, PathSegment(ComponentKind(kind), name.strip())))

    def lineage(self) -> Iterator[ComponentPath]:
        """This path and each of its ancestors, root first."""

        for end in range(1, len(self.segments) + 1):
            yield ComponentPath(self.segments[:end])

    @property
    def identity(self) -> str:
        """Stable fixed-width key; names are unbounded text, so the index holds a digest."""

        canonical = "\x1f".join(f"{s.kind}\x1e{s.name}" for s in self.segments)
        return hashlib.sha256(canonical.encode()).hexdigest()

    @property
    def display(self) -> str:
        return " / ".join(segment.name for segment in self.segments)

    def to_wire(self) -> list[dict[str, str]]:
        return [{"kind": s.kind.value, "name": s.name} for s in self.segments]


def common_lineage(paths: Sequence[ComponentPath]) -> list[ComponentPath]:
    """Every distinct path and ancestor in ``paths``, parents before children."""

    seen: dict[str, ComponentPath] = {}
    for path in paths:
        for ancestor in path.lineage():
            seen.setdefault(ancestor.identity, ancestor)
    return sorted(seen.values(), key=lambda path: path.depth)
