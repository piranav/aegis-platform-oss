"""Load an organization's effective prices. Prices come from the AEGIS catalog; earlier
organization overrides are still applied but can no longer be set."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aegis.pricing.catalog import ModelPrice
from aegis.pricing.models import ModelPriceOverride
from aegis.pricing.pricebook import PriceBook


class PriceStore:
    def __init__(self, session: AsyncSession, organization_id: UUID) -> None:
        self._session = session
        self._org_id = organization_id

    async def pricebook(self) -> PriceBook:
        return PriceBook(await self.overrides())

    async def overrides(self) -> dict[str, ModelPrice]:
        rows = await self._session.scalars(
            select(ModelPriceOverride).where(ModelPriceOverride.organization_id == self._org_id)
        )
        return {
            row.model: ModelPrice(
                input=row.input_price,
                cached_input=row.cached_input_price,
                cache_write=row.cache_write_price,
                output=row.output_price,
                source="organization",
            )
            for row in rows
        }
