"""Request-scoped classifier signals, recorded with each decision in the audit trail.

Classifiers are shared per tenant, so per-request details (Jev's probabilities, the model
that answered, whether a fallback ran) cannot live on the classifier object. They go in a
context variable instead: each request runs in its own asyncio context, and the engine
reads the signals back after classification in the same request.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_SIGNALS: ContextVar[dict[str, Any] | None] = ContextVar("aegis_classifier_signals", default=None)


def reset() -> None:
    """Start a request with no signals."""
    _SIGNALS.set(None)


def record(**fields: Any) -> None:
    """Merge fields into this request's signals."""
    _SIGNALS.set({**(_SIGNALS.get() or {}), **fields})


def current() -> dict[str, Any] | None:
    return _SIGNALS.get()
