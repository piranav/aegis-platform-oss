"""Classify with a primary classifier and fall back to a second one if it fails.

The engine fails closed when classification fails, so an outage at the primary provider
would deny every agent action on every tenant. With a fallback, the request is classified
by the second provider instead; only if both fail does the engine deny.
"""

from __future__ import annotations

import logging

from aegis.classifiers import signals
from aegis.concepts import call_text, unavailable
from aegis.protocols import ClassifierProtocol
from aegis.types import ActionContext, ClassifiedAction

logger = logging.getLogger(__name__)


class FallbackActionClassifier:
    def __init__(self, primary: ClassifierProtocol, fallback: ClassifierProtocol) -> None:
        self.primary = primary
        self.fallback = fallback

    async def classify(self, ctx: ActionContext) -> ClassifiedAction:
        try:
            return await self.primary.classify(ctx)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("Primary classifier failed, using fallback: %s", error)
            failed = (signals.current() or {}).get("classifier")
            signals.reset()
            signals.record(fallback_from=failed, fallback_error=error)
            return await self.fallback.classify(ctx)

    async def classify_with_concepts(self, ctx, concepts, failure_mode="closed"):
        """Described concepts need Jev; when the primary fails they follow the failure mode."""
        with_concepts = getattr(self.primary, "classify_with_concepts", None)
        if with_concepts is None:
            return await self.classify(ctx), unavailable(
                concepts, call_text(ctx.tool_args), failure_mode
            )
        try:
            return await with_concepts(ctx, concepts, failure_mode)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("Primary classifier failed, using fallback: %s", error)
            failed = (signals.current() or {}).get("classifier")
            signals.reset()
            signals.record(fallback_from=failed, fallback_error=error)
            classified = await self.fallback.classify(ctx)
            return classified, unavailable(concepts, call_text(ctx.tool_args), failure_mode)

    @property
    def cache_stats(self) -> dict[str, int]:
        return self.primary.cache_stats

    @property
    def _last_classify_cache_hit(self) -> bool | None:
        return getattr(self.primary, "_last_classify_cache_hit", None)
