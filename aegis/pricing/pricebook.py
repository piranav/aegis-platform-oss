"""Effective prices for one organization: its overrides on top of the catalog."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal

from aegis.pricing.catalog import CATALOG, CHEAPER_TIER, ModelPrice, TokenBreakdown, normalize


class PriceBook:
    def __init__(self, overrides: Mapping[str, ModelPrice] | None = None) -> None:
        self._overrides = {
            normalize(k): replace(v, source="organization") for k, v in (overrides or {}).items()
        }

    def price(self, model: str) -> ModelPrice | None:
        key = normalize(model)
        return self._overrides.get(key) or CATALOG.get(key)

    def cost(self, model: str, tokens: TokenBreakdown) -> Decimal | None:
        price = self.price(model)
        return tokens.cost(price) if price else None

    def cheaper_tier(self, model: str) -> str | None:
        """The next tier down, if both it and ``model`` have prices to compare."""

        alternative = CHEAPER_TIER.get(normalize(model))
        if alternative and self.price(alternative) and self.price(model):
            return alternative
        return None

    def known_models(self) -> dict[str, ModelPrice]:
        return {**CATALOG, **self._overrides}
