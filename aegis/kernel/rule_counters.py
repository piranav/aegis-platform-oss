"""Rule counters in Postgres, shared by every API worker and kept across restarts."""

from hashlib import sha256
from uuid import UUID

from sqlalchemy import delete, func, select

from aegis.kernel.models import RuleCounterEntry


class PostgresRuleCounters:
    """One organization's counters, in the request's session (see aegis.rule_counters)."""

    def __init__(self, session, organization_id: UUID) -> None:
        self.session = session
        self.organization_id = organization_id

    async def total(self, key: str, window_seconds: int) -> float:
        since = func.now() - func.make_interval(0, 0, 0, 0, 0, 0, window_seconds)
        found = await self.session.scalar(
            select(func.coalesce(func.sum(RuleCounterEntry.value), 0)).where(
                RuleCounterEntry.organization_id == self.organization_id,
                RuleCounterEntry.counter == _digest(key),
                RuleCounterEntry.created_at > since,
            )
        )
        return float(found or 0)

    async def add(self, key: str, value: float, window_seconds: int) -> None:
        counter = _digest(key)
        since = func.now() - func.make_interval(0, 0, 0, 0, 0, 0, window_seconds)
        # Entries this counter no longer needs go as it grows, so it stays small.
        await self.session.execute(
            delete(RuleCounterEntry).where(
                RuleCounterEntry.organization_id == self.organization_id,
                RuleCounterEntry.counter == counter,
                RuleCounterEntry.created_at <= since,
            )
        )
        self.session.add(
            RuleCounterEntry(organization_id=self.organization_id, counter=counter, value=value)
        )
        await self.session.flush()


def _digest(key: str) -> str:
    return sha256(key.encode()).hexdigest()
