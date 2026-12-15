"""How much of a rule's limit earlier calls used.

A rule with ``limit 5 per 1 hour`` counts the calls that matched its conditions and went
ahead (allowed, or approved by a person); with ``limit 50000 amount per 1 day`` it adds
up their amounts instead. Counters are keyed by the rule and by what it counts per (an
agent, a person, or the whole organization). The validator asks for a counter's total
before deciding a call and adds the call once it is allowed.

The API keeps counters in Postgres (:class:`aegis.kernel.rule_counters.PostgresRuleCounters`),
so every worker sees them and they survive restarts; :class:`MemoryRuleCounters` is for
one process (development, the SDK's local engine, tests).
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable
from time import monotonic
from typing import Protocol


class RuleCounters(Protocol):
    async def total(self, key: str, window_seconds: int) -> float:
        """What calls added to ``key`` within the last ``window_seconds``."""

    async def add(self, key: str, value: float, window_seconds: int) -> None:
        """Add one call's ``value`` to ``key``; older entries may be dropped."""


class MemoryRuleCounters:
    """Counters held in this process."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or monotonic
        self._entries: defaultdict[str, deque[tuple[float, float]]] = defaultdict(deque)

    async def total(self, key: str, window_seconds: int) -> float:
        return sum(value for _, value in self._recent(key, window_seconds))

    async def add(self, key: str, value: float, window_seconds: int) -> None:
        self._recent(key, window_seconds).append((self._clock(), value))

    def _recent(self, key: str, window_seconds: int) -> deque[tuple[float, float]]:
        entries = self._entries[key]
        cutoff = self._clock() - window_seconds
        while entries and entries[0][0] <= cutoff:
            entries.popleft()
        return entries
