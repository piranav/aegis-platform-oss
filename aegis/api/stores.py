"""Persistence adapters used by the API layer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import case, desc, func, select, text
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from aegis.db.models import Agent, ApiKey, AuditLogCache
from aegis.db.session import set_current_org


@dataclass(frozen=True)
class ApiKeyCandidate:
    id: UUID
    organization_id: UUID
    agent_id: UUID | None
    prefix: str
    key_hash: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class AgentCreate:
    name: str
    description: str | None = None
    framework: str | None = None
    authorized_by: str | None = None
    metadata: dict | None = None
    scopes: tuple[str, ...] = ("evaluate",)
    unit_id: UUID | None = None
    owner_id: UUID | None = None


@dataclass(frozen=True)
class AgentUpdate:
    status: str


@dataclass(frozen=True)
class AgentDecisionRow:
    id: UUID
    tool_name: str
    action_types: tuple[str, ...]
    risk_level: str | None
    decision: str
    violations: tuple[str, ...]
    timestamp: datetime
    full_payload: dict


@dataclass(frozen=True)
class ViolationBreakdown:
    label: str
    count: int


@dataclass(frozen=True)
class AgentDecisionSummary:
    agent_id: UUID
    last_seen: datetime | None
    total_decisions: int
    violation_rate: float
    violation_breakdown: tuple[ViolationBreakdown, ...]
    recent_decisions: tuple[AgentDecisionRow, ...]


class ApiKeyStore(Protocol):
    async def lookup_active_by_prefix(self, prefix: str) -> list[ApiKeyCandidate]: ...

    async def touch_last_used(self, key_id: UUID, org_id: UUID) -> None: ...


class AgentStore(Protocol):
    async def list_agents(self, session: AsyncSession | None, org_id: UUID) -> list[Agent]: ...

    async def get_agent(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
    ) -> Agent | None: ...

    async def update_agent(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
        update: AgentUpdate,
    ) -> Agent | None: ...

    async def create_agent_with_key(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        create: AgentCreate,
        *,
        prefix: str,
        key_hash: str,
    ) -> tuple[Agent, ApiKey]: ...

    async def list_agent_keys(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
    ) -> list[ApiKey]: ...

    async def create_agent_key(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
        *,
        prefix: str,
        key_hash: str,
        scopes: tuple[str, ...],
    ) -> ApiKey | None: ...

    async def revoke_key(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        key_id: UUID,
    ) -> ApiKey | None: ...

    async def summarize_agent_decisions(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
        *,
        limit: int = 25,
    ) -> AgentDecisionSummary: ...


class SQLAlchemyApiKeyStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def lookup_active_by_prefix(self, prefix: str) -> list[ApiKeyCandidate]:
        async with self._session_factory() as session:
            result = await session.execute(
                text("SELECT * FROM lookup_active_api_keys(:prefix)"),
                {"prefix": prefix},
            )
            return [
                ApiKeyCandidate(
                    id=row.id,
                    organization_id=row.organization_id,
                    agent_id=row.agent_id,
                    prefix=row.prefix,
                    key_hash=row.key_hash,
                    scopes=tuple(row.scopes or ()),
                )
                for row in result
            ]

    async def touch_last_used(self, key_id: UUID, org_id: UUID) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await set_current_org(session, org_id)
                key = await session.get(ApiKey, key_id)
                if key is not None:
                    key.last_used_at = datetime.now(UTC)


class SQLAlchemyAgentStore:
    async def list_agents(self, session: AsyncSession | None, org_id: UUID) -> list[Agent]:
        if session is None:
            raise RuntimeError("Database session is required")
        result = await session.scalars(
            select(Agent)
            .where(Agent.organization_id == org_id, Agent.kind == "custom")
            .order_by(Agent.created_at.desc())
        )
        return list(result)

    async def get_agent(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
    ) -> Agent | None:
        if session is None:
            raise RuntimeError("Database session is required")
        return await session.scalar(
            select(Agent).where(Agent.id == agent_id, Agent.organization_id == org_id)
        )

    async def update_agent(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
        update: AgentUpdate,
    ) -> Agent | None:
        agent = await self.get_agent(session, org_id, agent_id)
        if agent is None:
            return None
        agent.status = update.status
        await session.flush()
        return agent

    async def create_agent_with_key(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        create: AgentCreate,
        *,
        prefix: str,
        key_hash: str,
    ) -> tuple[Agent, ApiKey]:
        if session is None:
            raise RuntimeError("Database session is required")
        agent = Agent(
            organization_id=org_id,
            unit_id=create.unit_id,
            owner_id=create.owner_id,
            name=create.name,
            description=create.description,
            framework=create.framework,
            authorized_by=create.authorized_by,
            metadata_=create.metadata or {},
        )
        session.add(agent)
        await session.flush()
        api_key = ApiKey(
            organization_id=org_id,
            agent_id=agent.id,
            prefix=prefix,
            key_hash=key_hash,
            scopes=list(create.scopes),
        )
        session.add(api_key)
        await session.flush()
        return agent, api_key

    async def list_agent_keys(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
    ) -> list[ApiKey]:
        if session is None:
            raise RuntimeError("Database session is required")
        if await self.get_agent(session, org_id, agent_id) is None:
            return []
        result = await session.scalars(
            select(ApiKey)
            .where(ApiKey.organization_id == org_id, ApiKey.agent_id == agent_id)
            .order_by(ApiKey.created_at.desc())
        )
        return list(result)

    async def create_agent_key(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        agent_id: UUID,
        *,
        prefix: str,
        key_hash: str,
        scopes: tuple[str, ...],
    ) -> ApiKey | None:
        if session is None:
            raise RuntimeError("Database session is required")
        if await self.get_agent(session, org_id, agent_id) is None:
            return None
        api_key = ApiKey(
            organization_id=org_id,
            agent_id=agent_id,
            prefix=prefix,
            key_hash=key_hash,
            scopes=list(scopes),
        )
        session.add(api_key)
        await session.flush()
        return api_key

    async def revoke_key(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        key_id: UUID,
    ) -> ApiKey | None:
        if session is None:
            raise RuntimeError("Database session is required")
        api_key = await session.scalar(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == org_id)
        )
        if api_key is None:
            return None
        api_key.revoked_at = datetime.now(UTC)
        await session.flush()
        return api_key

    async def summarize_agent_decisions(self, session, org_id, agent_id, *, limit=25):
        if session is None:
            raise RuntimeError("Database session is required")
        predicates = [AuditLogCache.organization_id == org_id, AuditLogCache.agent_id == agent_id]
        if "audit_units" in session.info:
            predicates.append(AuditLogCache.unit_id.in_(session.info["audit_units"]))
        total, violating, last_seen = (
            await session.execute(
                select(
                    func.count(),
                    func.count().filter(AuditLogCache.decision != "allow"),
                    func.max(AuditLogCache.timestamp),
                ).where(*predicates)
            )
        ).one()
        labels = (
            select(
                func.unnest(
                    case(
                        (func.cardinality(AuditLogCache.violations) > 0, AuditLogCache.violations),
                        else_=array([AuditLogCache.decision]),
                    )
                ).label("label")
            )
            .where(*predicates, AuditLogCache.decision != "allow")
            .subquery()
        )
        breakdown = (
            await session.execute(
                select(labels.c.label, func.count())
                .group_by(labels.c.label)
                .order_by(func.count().desc())
            )
        ).all()
        events = list(
            await session.scalars(
                select(AuditLogCache)
                .where(*predicates)
                .order_by(desc(AuditLogCache.timestamp))
                .limit(max(0, min(limit, 10000)))
            )
        )
        recent = _summarize_audit_rows(agent_id, events, limit=limit).recent_decisions
        return AgentDecisionSummary(
            agent_id=agent_id,
            last_seen=last_seen,
            total_decisions=total,
            violation_rate=(violating / total * 100.0) if total else 0.0,
            violation_breakdown=tuple(
                ViolationBreakdown(label=label, count=count) for label, count in breakdown
            ),
            recent_decisions=recent,
        )


def _summarize_audit_rows(
    agent_id: UUID,
    events: list[AuditLogCache],
    *,
    limit: int,
) -> AgentDecisionSummary:
    total = len(events)
    violating = sum(1 for event in events if event.decision != "allow")
    breakdown: dict[str, int] = {}
    for event in events:
        if event.decision == "allow":
            continue
        labels = list(event.violations or []) or [event.decision]
        for label in labels:
            breakdown[label] = breakdown.get(label, 0) + 1

    recent = tuple(
        AgentDecisionRow(
            id=event.id,
            tool_name=event.tool_name,
            action_types=tuple(event.action_types or ()),
            risk_level=event.risk_level,
            decision=event.decision,
            violations=tuple(event.violations or ()),
            timestamp=event.timestamp,
            full_payload=event.full_payload or {},
        )
        for event in events[:limit]
    )

    return AgentDecisionSummary(
        agent_id=agent_id,
        last_seen=events[0].timestamp if events else None,
        total_decisions=total,
        violation_rate=(violating / total * 100.0) if total else 0.0,
        violation_breakdown=tuple(
            ViolationBreakdown(label=label, count=count)
            for label, count in sorted(breakdown.items(), key=lambda item: item[1], reverse=True)
        ),
        recent_decisions=recent,
    )
