"""Request-scoped metrics context for cache and Fuseki (no request threading)."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from aegis.api.metrics import ApiMetrics

_metrics_ctx: ContextVar[ApiMetrics | None] = ContextVar("aegis_api_metrics", default=None)
_tenant_ctx: ContextVar[str] = ContextVar("aegis_tenant_id", default="-")


def get_metrics() -> ApiMetrics | None:
    return _metrics_ctx.get()


def get_tenant_id() -> str:
    return _tenant_ctx.get()


@contextmanager
def attach_request_metrics(metrics: ApiMetrics, tenant_id: str):
    """Attach metrics + tenant for downstream cache / storage instrumentation."""
    t_m = _metrics_ctx.set(metrics)
    t_t = _tenant_ctx.set(tenant_id)
    try:
        yield
    finally:
        _metrics_ctx.reset(t_m)
        _tenant_ctx.reset(t_t)


def cache_kind_for_key(key: str) -> str:
    if key.startswith("auth:key:"):
        return "auth"
    if key.startswith("eval:"):
        return "eval"
    return "other"


def record_cache_lookup(*, hit: bool, key: str) -> None:
    metrics = get_metrics()
    if metrics is None:
        return
    tenant = get_tenant_id()
    metrics.record_cache_lookup(
        kind=cache_kind_for_key(key),
        tenant_id=tenant,
        hit=hit,
    )


def record_fuseki_request(
    *,
    tenant_id: UUID,
    operation: str,
    elapsed_seconds: float,
) -> None:
    metrics = get_metrics()
    if metrics is None:
        return
    metrics.record_fuseki_request(
        tenant_id=str(tenant_id),
        operation=operation,
        elapsed_seconds=elapsed_seconds,
    )
