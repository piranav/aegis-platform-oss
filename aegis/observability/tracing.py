"""OpenTelemetry tracer provider setup (OTLP/HTTP → Tempo-compatible endpoint)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

if TYPE_CHECKING:
    from aegis.api.settings import ApiSettings

logger = logging.getLogger(__name__)

_CONFIGURED = False
_PROVIDER_INSTALLED = False


def is_tracing_enabled() -> bool:
    return _CONFIGURED


def get_tracer():
    """Return the global tracer (no-op when tracing was not configured)."""
    return trace.get_tracer("aegis")


def configure_tracing(settings: ApiSettings) -> TracerProvider | None:
    """Install OTLP HTTP exporter + batch processor when endpoint is set.

    Idempotent: repeated calls return the existing SDK provider without adding
    duplicate span processors. When ``OTEL_EXPORTER_OTLP_ENDPOINT`` is unset,
    leaves the default no-op provider in place.
    """
    global _CONFIGURED, _PROVIDER_INSTALLED
    endpoint = settings.otel_exporter_endpoint
    if not endpoint:
        _CONFIGURED = False
        return None

    if _PROVIDER_INSTALLED:
        prov = trace.get_tracer_provider()
        _CONFIGURED = True
        return prov if isinstance(prov, TracerProvider) else None

    resource_attrs = {
        "service.name": settings.otel_service_name,
        "service.version": "0.2.0",
        "deployment.environment": settings.otel_environment,
    }
    if settings.otel_resource_attributes:
        for part in settings.otel_resource_attributes.split(","):
            item = part.strip()
            if "=" in item:
                k, _, v = item.partition("=")
                resource_attrs[k.strip()] = v.strip()

    resource = Resource.create(resource_attrs)
    provider = TracerProvider(resource=resource)

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    except ImportError:
        logger.exception("OTLP HTTP trace exporter not available")
        return None

    base = endpoint.rstrip("/")
    traces_url = base if base.endswith("/v1/traces") else f"{base}/v1/traces"
    exporter = OTLPSpanExporter(endpoint=traces_url)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _CONFIGURED = True
    _PROVIDER_INSTALLED = True
    logger.info("OpenTelemetry tracing enabled (endpoint=%s)", traces_url)
    return provider
