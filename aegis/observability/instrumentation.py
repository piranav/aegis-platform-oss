"""OpenTelemetry auto-instrumentation for FastAPI, SQLAlchemy, and httpx."""

from __future__ import annotations

import logging

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.requests import Request

from aegis.api.principal import Principal

logger = logging.getLogger(__name__)

_HTTPX_INSTRUMENTED = False
_FASTAPI_INSTRUMENTED: set[int] = set()
_SQLA_ENGINES: set[int] = set()


def _attach_gateway_sqlalchemy_tracer(async_engine: AsyncEngine) -> None:
    """Attach query/pool tracing to the gateway engine only.

    ``SQLAlchemyInstrumentor().instrument(engine=...)`` still monkey-patches
    ``Engine.connect`` globally (see OTel sqlalchemy ``_instrument``), which
    affects Alembic migrations and any other engines in the same process.
    ``EngineTracer`` registers listeners only on the given engine instance.
    """
    from opentelemetry.instrumentation._semconv import (
        _get_schema_url_for_signal_types,
        _OpenTelemetrySemanticConventionStability,
        _OpenTelemetryStabilitySignalType,
    )
    from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer
    from opentelemetry.instrumentation.sqlalchemy.version import (
        __version__ as otel_sqlalchemy_version,
    )
    from opentelemetry.metrics import get_meter
    from opentelemetry.semconv.metrics import MetricInstruments
    from opentelemetry.trace import get_tracer

    _OpenTelemetrySemanticConventionStability._initialize()
    schema_url = _get_schema_url_for_signal_types(
        [
            _OpenTelemetryStabilitySignalType.DATABASE,
            _OpenTelemetryStabilitySignalType.HTTP,
        ]
    )
    tracer = get_tracer(
        "opentelemetry.instrumentation.sqlalchemy",
        otel_sqlalchemy_version,
        schema_url=schema_url,
    )
    meter = get_meter(
        "opentelemetry.instrumentation.sqlalchemy",
        otel_sqlalchemy_version,
        schema_url=schema_url,
    )
    connections_usage = meter.create_up_down_counter(
        name=MetricInstruments.DB_CLIENT_CONNECTIONS_USAGE,
        unit="connections",
        description=(
            "The number of connections that are currently in state described "
            "by the state attribute."
        ),
    )
    EngineTracer(
        tracer,
        async_engine.sync_engine,
        connections_usage,
        enable_commenter=False,
        commenter_options=None,
        enable_attribute_commenter=False,
    )


def apply_instrumentation(
    app: FastAPI,
    *,
    sqlalchemy_async_engine: AsyncEngine | None = None,
) -> None:
    """Register framework and client instrumentation (idempotent per app/engine)."""
    global _HTTPX_INSTRUMENTED
    app_id = id(app)
    if app_id not in _FASTAPI_INSTRUMENTED:
        FastAPIInstrumentor().instrument_app(
            app,
            excluded_urls="healthz,readyz,metrics,docs,openapi.json,redoc",
        )
        _FASTAPI_INSTRUMENTED.add(app_id)

    if not _HTTPX_INSTRUMENTED:
        HTTPXClientInstrumentor().instrument()
        _HTTPX_INSTRUMENTED = True

    if sqlalchemy_async_engine is not None:
        eng_id = id(sqlalchemy_async_engine.sync_engine)
        if eng_id not in _SQLA_ENGINES:
            _attach_gateway_sqlalchemy_tracer(sqlalchemy_async_engine)
            _SQLA_ENGINES.add(eng_id)


def instrument_request_span(request: Request, principal: Principal) -> None:
    """Attach gateway identity attributes to the current HTTP server span."""
    span = trace.get_current_span()
    if span is None or not span.is_recording():
        return
    span.set_attribute("tenant_id", str(principal.organization_id))
    if principal.agent_id is not None:
        span.set_attribute("agent_id", str(principal.agent_id))
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        span.set_attribute("aegis.request_id", str(request_id))
