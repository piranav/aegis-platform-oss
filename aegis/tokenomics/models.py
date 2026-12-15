"""Per-session token totals by component, model, and driver. Tenant scoped under RLS."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aegis.db.models import Base
from aegis.kernel.models import TenantRow


class SessionTokenDriver(TenantRow, Base):
    """Tokens one component drove in one session, on one model, by one mechanism, on
    one UTC day of the model calls (so a usage window counts a long session's calls by
    when they happened, not by when the session was last active).

    Rows are replaced as a set whenever the session's telemetry changes, so they are
    always the attribution of everything reported so far. Costs are not stored: prices
    are applied when read.
    """

    __tablename__ = "session_token_drivers"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "session_id",
            "driver",
            "component_identity",
            "model",
            "day",
            name="uq_session_token_drivers_row",
        ),
        ForeignKeyConstraint(
            ["organization_id", "session_id"],
            ["telemetry_sessions.organization_id", "telemetry_sessions.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("driver IN ('tool_results', 'delegated')", name="ck_token_driver"),
        Index("ix_session_token_drivers_session", "organization_id", "session_id"),
        Index("ix_session_token_drivers_agent", "organization_id", "agent_id"),
    )

    session_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    unit_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    driver: Mapped[str] = mapped_column(Text, nullable=False)
    component_identity: Mapped[str] = mapped_column(Text, nullable=False)
    component_kind: Mapped[str] = mapped_column(Text, nullable=False)
    component_path: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    provider: Mapped[str | None] = mapped_column(Text)
    tool_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # Estimates are fractional while being split across calls; stored as floats.
    input_tokens: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    cached_input_tokens: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    cache_write_tokens: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    output_tokens: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
