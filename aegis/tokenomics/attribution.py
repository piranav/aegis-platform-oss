"""Attribute a session's model-call tokens to the components that caused them.

Two drivers, with different certainty:

- **tool_results** (estimated). A tool result enters the context when a model call first
  reads it and is re-read by every later call in that thread, usually from the cache.
  Each call's input is split across the results then in context, in proportion to their
  size, and only up to the call's actual input (context editing or compaction can drop
  results; the split never invents tokens). Cached and cache-write shares follow the
  call's own mix.
- **delegated** (exact). A subagent's model calls (``parent_tool_call_id``) belong
  entirely to the tool call that launched it.

Everything else (system prompt, conversation, reasoning, tool definitions, and the model
writing tool arguments) stays unattributed and is reported as such by the read side.
Subagent threads are not split by their own tool results; their whole cost is the
delegating component's.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from uuid import UUID

from aegis.inventory.components import ComponentPath

TOOL_RESULTS = "tool_results"
DELEGATED = "delegated"


@dataclass(frozen=True)
class CallRow:
    id: UUID
    external_id: str
    occurred_at: datetime
    model: str
    provider: str | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    parent_tool_call_id: str | None


@dataclass(frozen=True)
class ToolRow:
    external_id: str
    name: str | None
    target: str | None
    component: list[dict[str, str]] | None
    requested_by: UUID | None
    consumed_by: UUID | None
    result_tokens: int | None


@dataclass
class DriverTotals:
    driver: str
    path: ComponentPath
    model: str
    provider: str | None
    # UTC day of the model calls these tokens were spent on.
    day: date
    tool_calls: int = 0
    result_tokens: int = 0
    input_tokens: float = 0.0
    cached_input_tokens: float = 0.0
    cache_write_tokens: float = 0.0
    output_tokens: float = 0.0
    calls: set = field(default_factory=set)
    # Delegating tool calls behind a subagent's model calls (counted as its tool calls).
    launches: set = field(default_factory=set)


Resolve = Callable[[ToolRow], ComponentPath]


def call_day(occurred_at: datetime) -> date:
    if occurred_at.tzinfo is None:
        return occurred_at.date()
    return occurred_at.astimezone(UTC).date()


def attribute(
    calls: Sequence[CallRow], tools: Sequence[ToolRow], resolve: Resolve
) -> list[DriverTotals]:
    totals: dict[tuple[str, str, str, date], DriverTotals] = {}

    def bucket(driver: str, path: ComponentPath, call: CallRow) -> DriverTotals:
        day = call_day(call.occurred_at)
        key = (driver, path.identity, call.model, day)
        if key not in totals:
            totals[key] = DriverTotals(driver, path, call.model, call.provider, day)
        return totals[key]

    by_external = {tool.external_id: tool for tool in tools}
    main = sorted(
        (c for c in calls if not c.parent_tool_call_id), key=lambda c: (c.occurred_at, str(c.id))
    )
    position = {call.id: index for index, call in enumerate(main)}

    # Results enter at the main-thread call that first read them.
    entering: dict[int, list[tuple[ToolRow, ComponentPath]]] = defaultdict(list)
    for tool in tools:
        if tool.consumed_by in position and tool.result_tokens:
            entering[position[tool.consumed_by]].append((tool, resolve(tool)))

    in_context: list[tuple[ToolRow, ComponentPath]] = []
    for index, call in enumerate(main):
        for tool, path in entering.get(index, ()):
            in_context.append((tool, path))
            target = bucket(TOOL_RESULTS, path, call)
            target.tool_calls += 1
            target.result_tokens += tool.result_tokens or 0
        context = sum(tool.result_tokens or 0 for tool, _ in in_context)
        if not context or not call.input_tokens:
            continue
        scale = min(1.0, call.input_tokens / context)
        cached_share = call.cache_read_tokens / call.input_tokens
        write_share = call.cache_write_tokens / call.input_tokens
        for tool, path in in_context:
            tokens = (tool.result_tokens or 0) * scale
            target = bucket(TOOL_RESULTS, path, call)
            target.input_tokens += tokens
            target.cached_input_tokens += tokens * cached_share
            target.cache_write_tokens += tokens * write_share
            target.calls.add(call.id)

    for call in calls:
        if not call.parent_tool_call_id:
            continue
        parent = by_external.get(call.parent_tool_call_id)
        path = resolve(parent) if parent else ComponentPath.of(("subagent", "subagent"))
        target = bucket(DELEGATED, path, call)
        target.input_tokens += call.input_tokens
        target.cached_input_tokens += call.cache_read_tokens
        target.cache_write_tokens += call.cache_write_tokens
        target.output_tokens += call.output_tokens
        target.calls.add(call.id)
        target.launches.add(call.parent_tool_call_id)
        target.tool_calls = len(target.launches)
    return list(totals.values())
