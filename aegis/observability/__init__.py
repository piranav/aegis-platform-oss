"""OpenTelemetry tracing helpers for Aegis.

Heavy instrumentation (FastAPI/SQLAlchemy/httpx) lives in
``aegis.observability.instrumentation`` and must be imported explicitly to avoid
import cycles with ``aegis.api``.
"""

from aegis.observability.tracing import configure_tracing, get_tracer, is_tracing_enabled

__all__ = ["configure_tracing", "get_tracer", "is_tracing_enabled"]
