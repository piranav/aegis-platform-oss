"""Organization price overrides. Tenant scoped under RLS."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Numeric, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aegis.db.models import Base
from aegis.kernel.models import TenantRow


class ModelPriceOverride(TenantRow, Base):
    """An organization's price for a model: negotiated rates, or models the catalog
    doesn't list (e.g. Codex-specific models). USD per million tokens."""

    __tablename__ = "model_price_overrides"
    __table_args__ = (
        UniqueConstraint("organization_id", "model", name="uq_model_price_overrides_model"),
        CheckConstraint(
            "input_price >= 0 AND cached_input_price >= 0 AND cache_write_price >= 0 "
            "AND output_price >= 0",
            name="ck_model_price_overrides_non_negative",
        ),
    )

    model: Mapped[str] = mapped_column(Text, nullable=False)
    input_price: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    cached_input_price: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    cache_write_price: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    output_price: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    updated_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
