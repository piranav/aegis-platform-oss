"""PolicyEngine construction and per-tenant caching."""

from __future__ import annotations

import asyncio
from uuid import UUID

from aegis.api.cache import CacheBackend
from aegis.api.settings import ApiSettings
from aegis.audit import AuditFanoutSink
from aegis.engine import PolicyEngine
from aegis.storage import MemoryBackend, StorageBackend
from aegis.storage.fuseki import FusekiBackend
from aegis.types import GovernanceDecision


class EngineProvider:
    def __init__(
        self,
        settings: ApiSettings,
        *,
        storage_backend: StorageBackend | None = None,
        audit_sink: AuditFanoutSink | None = None,
    ) -> None:
        self._settings = settings
        self._storage_backend = storage_backend or self._create_storage_backend(settings)
        self._audit_sink = audit_sink
        self._engines: dict[UUID, PolicyEngine] = {}
        self._revisions: dict[UUID, int] = {}
        self._provisioned: set[UUID] = set()
        self._lock = asyncio.Lock()

    @property
    def storage_backend(self) -> StorageBackend:
        return self._storage_backend

    async def get_engine(self, tenant_id: UUID, *, revision: int | None = None) -> PolicyEngine:
        engine = self._engines.get(tenant_id)
        if engine is not None and (revision is None or self._revisions.get(tenant_id) == revision):
            return engine
        async with self._lock:
            engine = self._engines.get(tenant_id)
            if engine is not None and (
                revision is None or self._revisions.get(tenant_id) == revision
            ):
                return engine
            if isinstance(self._storage_backend, MemoryBackend):
                self._storage_backend.seed_tenant_from_files(tenant_id)
            elif tenant_id not in self._provisioned:
                # Agents may be registered before any legacy conversational rule
                # service has touched the tenant. Provision shared graphs before
                # the kernel loads an agent's first effective-policy snapshot.
                await self._storage_backend.provision_tenant(tenant_id)
                self._provisioned.add(tenant_id)
            # Every tenant is evaluated with the platform's own model keys (OPENAI_API_KEY,
            # ANTHROPIC_API_KEY, GOOGLE_API_KEY); customers never supply provider keys.
            engine = PolicyEngine(
                classifier_provider=self._settings.classifier_provider,
                classifier_model=self._settings.classifier_model,
                output_classifier_model=self._settings.output_classifier_model,
                output_semantic_classifier=self._settings.output_semantic_classifier,
                typesafe_api_key=self._settings.typesafe_api_key,
                typesafe_model=self._settings.typesafe_model,
                storage_backend=self._storage_backend,
                tenant_id=tenant_id,
                audit_sink=self._audit_sink,
            )
            self._engines[tenant_id] = engine
            if revision is not None:
                self._revisions[tenant_id] = revision
            return engine

    async def invalidate_tenant(self, tenant_id: UUID) -> None:
        async with self._lock:
            self._engines.pop(tenant_id, None)
            self._revisions.pop(tenant_id, None)

    async def aclose(self) -> None:
        close = getattr(self._storage_backend, "aclose", None)
        if close is not None:
            await close()

    @staticmethod
    def _create_storage_backend(settings: ApiSettings) -> StorageBackend:
        if settings.fuseki_url:
            return FusekiBackend(settings.fuseki_url)
        return MemoryBackend()


async def cache_input_decision(
    cache: CacheBackend,
    settings: ApiSettings,
    org_id: UUID,
    audit_id: str,
    decision: GovernanceDecision,
) -> None:
    await cache.set_json(
        _eval_cache_key(org_id, audit_id),
        decision.model_dump(mode="json"),
        settings.eval_cache_ttl_seconds,
    )


async def load_input_decision(
    cache: CacheBackend,
    org_id: UUID,
    audit_id: str,
) -> GovernanceDecision | None:
    payload = await cache.get_json(_eval_cache_key(org_id, audit_id))
    if payload is None:
        return None
    return GovernanceDecision.model_validate(payload)


def _eval_cache_key(org_id: UUID, audit_id: str) -> str:
    return f"eval:{org_id}:{audit_id}"
