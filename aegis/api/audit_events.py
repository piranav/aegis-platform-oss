"""Audit cache and stream fan-out infrastructure for the API gateway."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from sqlalchemy import Text, cast, desc, false, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from aegis.api.metrics import ApiMetrics
from aegis.audit import AuditEventEnvelope
from aegis.db.models import AuditLogCache
from aegis.db.session import tenant_session

logger = logging.getLogger(__name__)


class AuditEventSubscription(Protocol):
    async def next_event(self) -> dict: ...

    async def aclose(self) -> None: ...


class AuditEventBus(Protocol):
    async def connect(self) -> None: ...

    async def publish(self, event: AuditEventEnvelope) -> None: ...

    async def subscribe(self, tenant_id: UUID) -> AuditEventSubscription: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class AuditEventFilters:
    limit: int = 100
    decision: str | None = None
    agent_id: UUID | None = None
    action_type: str | None = None
    violated_shape: str | None = None
    since: object | None = None
    before: object | None = None
    unit_ids: tuple[UUID, ...] | None = None
    # Always visible to their person: their own agents' actions and actions decided by rules
    # they wrote. ``mine`` narrows the list to just those.
    own_agent_ids: tuple[UUID, ...] = ()
    own_rule_ids: tuple[UUID, ...] = ()
    mine: bool = False


class AuditEventStore(Protocol):
    async def list_events(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        filters: AuditEventFilters,
    ) -> list[AuditLogCache]: ...


class SQLAlchemyAuditEventStore:
    async def list_events(
        self,
        session: AsyncSession | None,
        org_id: UUID,
        filters: AuditEventFilters,
    ) -> list[AuditLogCache]:
        if session is None:
            raise RuntimeError("Database session is required")
        query = select(AuditLogCache).where(AuditLogCache.organization_id == org_id)
        own = _own_activity(filters)
        if filters.mine:
            query = query.where(or_(*own) if own else false())
        elif filters.unit_ids is not None:
            query = query.where(or_(AuditLogCache.unit_id.in_(filters.unit_ids), *own))
        if filters.decision is not None:
            query = query.where(AuditLogCache.decision == filters.decision)
        if filters.agent_id is not None:
            query = query.where(AuditLogCache.agent_id == filters.agent_id)
        if filters.action_type is not None:
            query = query.where(AuditLogCache.action_types.any(filters.action_type))
        if filters.violated_shape is not None:
            query = query.where(AuditLogCache.violations.any(filters.violated_shape))
        if filters.since is not None:
            query = query.where(AuditLogCache.timestamp >= filters.since)
        if filters.before is not None:
            query = query.where(AuditLogCache.timestamp < filters.before)
        query = query.order_by(desc(AuditLogCache.timestamp)).limit(
            max(1, min(filters.limit, 10000))
        )
        return list(await session.scalars(query))


def _own_activity(filters: AuditEventFilters) -> list:
    clauses = []
    if filters.own_agent_ids:
        clauses.append(AuditLogCache.agent_id.in_(filters.own_agent_ids))
    if filters.own_rule_ids:
        # Decisions name each rule that fired as urn:aegis:rule:<rule id>:v<version>:...
        ids = "|".join(str(rule_id) for rule_id in filters.own_rule_ids)
        shapes = cast(AuditLogCache.full_payload["violated_shapes"], Text)
        clauses.append(shapes.op("~")(f"urn:aegis:rule:({ids}):"))
    return clauses


class SQLAlchemyAuditCacheWriter:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession] | None) -> None:
        self._session_factory = session_factory

    async def write(self, event: AuditEventEnvelope) -> None:
        if self._session_factory is None:
            return
        async with tenant_session(self._session_factory, event.organization_id) as session:
            session.add(
                AuditLogCache(
                    id=event.id,
                    organization_id=event.organization_id,
                    agent_id=event.agent_id,
                    unit_id=UUID(event.full_payload["kernel"]["unit_id"])
                    if event.full_payload.get("kernel", {}).get("unit_id")
                    else None,
                    tool_name=event.tool_name,
                    session_key=_session_key(event.full_payload),
                    action_types=list(event.action_types),
                    risk_level=event.risk_level,
                    decision=event.decision,
                    violations=list(event.violations),
                    timestamp=event.timestamp,
                    full_payload=event.full_payload,
                )
            )


def _session_key(payload: dict) -> str | None:
    """Runtime session id carried by the decision's action context, if any."""

    context = (payload.get("action") or {}).get("context") or {}
    session_id = context.get("session_id")
    return session_id if isinstance(session_id, str) and session_id else None


class AuditFanout:
    """Best-effort fan-out from the engine into PG cache and event stream."""

    def __init__(
        self,
        *,
        cache_writer: SQLAlchemyAuditCacheWriter,
        event_bus: AuditEventBus,
        metrics: ApiMetrics,
    ) -> None:
        self._cache_writer = cache_writer
        self._event_bus = event_bus
        self._metrics = metrics

    async def publish(self, event: AuditEventEnvelope) -> None:
        try:
            await self._cache_writer.write(event)
        except Exception:
            self._metrics.record_audit_fanout_failure(
                tenant_id=str(event.organization_id),
                target="postgres",
            )
            logger.exception(
                "Failed to mirror audit event to PostgreSQL cache",
                extra={"tenant_id": str(event.organization_id), "audit_id": event.audit_id},
            )

        try:
            await self._event_bus.publish(event)
        except Exception:
            self._metrics.record_audit_fanout_failure(
                tenant_id=str(event.organization_id),
                target="nats",
            )
            logger.exception(
                "Failed to publish audit event",
                extra={"tenant_id": str(event.organization_id), "audit_id": event.audit_id},
            )


class InMemoryAuditEventBus:
    """Process-local event bus used for tests and no-NATS local development."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict]]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        return None

    async def publish(self, event: AuditEventEnvelope) -> None:
        payload = event.to_json()
        async with self._lock:
            subscribers = tuple(self._subscribers[str(event.organization_id)])
        for queue in subscribers:
            queue.put_nowait(payload)

    async def subscribe(self, tenant_id: UUID) -> AuditEventSubscription:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=1024)
        key = str(tenant_id)
        async with self._lock:
            self._subscribers[key].add(queue)
        return _InMemoryAuditSubscription(self, key, queue)

    async def _unsubscribe(self, key: str, queue: asyncio.Queue[dict]) -> None:
        async with self._lock:
            self._subscribers[key].discard(queue)
            if not self._subscribers[key]:
                self._subscribers.pop(key, None)

    async def aclose(self) -> None:
        async with self._lock:
            self._subscribers.clear()


class _InMemoryAuditSubscription:
    def __init__(
        self,
        bus: InMemoryAuditEventBus,
        key: str,
        queue: asyncio.Queue[dict],
    ) -> None:
        self._bus = bus
        self._key = key
        self._queue = queue

    async def next_event(self) -> dict:
        return await self._queue.get()

    async def aclose(self) -> None:
        await self._bus._unsubscribe(self._key, self._queue)


class NatsAuditEventBus:
    def __init__(
        self,
        *,
        url: str,
        stream_name: str,
        subject_pattern: str = "aegis.audit.*",
    ) -> None:
        self._url = url
        self._stream_name = stream_name
        self._subject_pattern = subject_pattern
        self._nc = None
        self._js = None

    async def connect(self) -> None:
        import nats

        self._nc = await nats.connect(self._url)
        self._js = self._nc.jetstream()
        try:
            await self._js.add_stream(name=self._stream_name, subjects=[self._subject_pattern])
        except Exception as exc:
            logger.debug("NATS audit stream already exists or cannot be created: %s", exc)

    async def publish(self, event: AuditEventEnvelope) -> None:
        if self._js is None:
            return
        await self._js.publish(event.subject, json.dumps(event.to_json()).encode())

    async def subscribe(self, tenant_id: UUID) -> AuditEventSubscription:
        if self._nc is None:
            raise RuntimeError("NATS audit event bus is not connected")
        subject = f"aegis.audit.{tenant_id}"
        sub = await self._nc.subscribe(subject)
        return _NatsAuditSubscription(sub)

    async def aclose(self) -> None:
        if self._nc is not None:
            await self._nc.close()
            self._nc = None
            self._js = None


class _NatsAuditSubscription:
    def __init__(self, subscription) -> None:
        self._subscription = subscription

    async def next_event(self) -> dict:
        from nats.errors import TimeoutError as NatsTimeoutError

        while True:
            try:
                msg = await self._subscription.next_msg(timeout=30)
            except NatsTimeoutError:
                continue
            return json.loads(msg.data.decode())

    async def aclose(self) -> None:
        await self._subscription.unsubscribe()
