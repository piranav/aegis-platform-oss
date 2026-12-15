"""Persisted session and LLM-call telemetry. Every row is tenant scoped under RLS."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aegis.db.models import Base
from aegis.kernel.models import TenantRow

SESSION_STATUSES = ("active", "completed", "failed", "interrupted")


class TokenCounters:
    """Token columns shared by a single LLM call and a session rollup."""

    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    cache_write_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default=text("0")
    )
    reasoning_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))


class AgentSession(TokenCounters, TenantRow, Base):
    """One run of an agent, from the first prompt to the final answer.

    ``external_id`` is the runtime's own session identifier (a Claude session id, or
    an id the SDK generates per OpenAI run). Token and call counters are rollups
    maintained on ingest so list views never aggregate the call table.
    """

    __tablename__ = "telemetry_sessions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_telemetry_sessions_org_id"),
        UniqueConstraint(
            "organization_id", "agent_id", "external_id", name="uq_telemetry_sessions_external"
        ),
        ForeignKeyConstraint(
            ["organization_id", "agent_id"],
            ["agents.organization_id", "agents.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "unit_id"],
            ["organizational_units.organization_id", "organizational_units.id"],
        ),
        CheckConstraint(
            "status IN ('active', 'completed', 'failed', 'interrupted')",
            name="ck_telemetry_sessions_status",
        ),
        Index("ix_telemetry_sessions_org_started", "organization_id", text("started_at DESC")),
        Index(
            "ix_telemetry_sessions_agent_started",
            "organization_id",
            "agent_id",
            text("started_at DESC"),
        ),
        Index(
            "ix_telemetry_sessions_unit_started",
            "organization_id",
            "unit_id",
            text("started_at DESC"),
        ),
        Index(
            "ix_telemetry_sessions_customer_started",
            "organization_id",
            "customer_id",
            text("started_at DESC"),
            postgresql_where=text("customer_id IS NOT NULL"),
        ),
    )

    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    unit_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Attribution supplied by the agent runtime; descriptive, never used for authorization.
    customer_id: Mapped[str | None] = mapped_column(Text)
    end_user_id: Mapped[str | None] = mapped_column(Text)
    framework: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    input_preview: Mapped[str | None] = mapped_column(Text)
    output_preview: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Start of the latest turn. Multi-turn runtimes reuse one session id, so an end
    # event only applies if it happened after the turn it would close began.
    turn_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    llm_call_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    tool_call_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Cost as reported by the runtime (e.g. Claude's running total). Aegis-computed
    # pricing belongs to the tokenomics layer, not to raw telemetry.
    reported_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class LlmCall(TokenCounters, TenantRow, Base):
    """A single model invocation inside a session."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "session_id", "external_id", name="uq_llm_calls_external"
        ),
        ForeignKeyConstraint(
            ["organization_id", "session_id"],
            ["telemetry_sessions.organization_id", "telemetry_sessions.id"],
            ondelete="CASCADE",
        ),
        Index("ix_llm_calls_org_occurred", "organization_id", text("occurred_at DESC")),
        Index(
            "ix_llm_calls_agent_occurred",
            "organization_id",
            "agent_id",
            text("occurred_at DESC"),
        ),
        Index("ix_llm_calls_model_occurred", "organization_id", "model", "occurred_at"),
    )

    session_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    # Denormalized from the session so usage queries group without a join.
    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    agent_name: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    response_model: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finish_reason: Mapped[str | None] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
    reported_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # Set on a subagent's calls: the external id of the tool call that delegated to it.
    parent_tool_call_id: Mapped[str | None] = mapped_column(Text)


class LlmToolCall(TenantRow, Base):
    """One tool call within a session, linked to the model calls around it.

    ``requested_by`` is the model call that asked for it; ``consumed_by`` the call whose
    input first included its result, sized by ``result_tokens`` (a client estimate: the
    result text never leaves the agent). Either side may arrive first, in any batch.
    """

    __tablename__ = "llm_tool_calls"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "session_id", "external_id", name="uq_llm_tool_calls_external"
        ),
        ForeignKeyConstraint(
            ["organization_id", "session_id"],
            ["telemetry_sessions.organization_id", "telemetry_sessions.id"],
            ondelete="CASCADE",
        ),
        Index("ix_llm_tool_calls_session", "organization_id", "session_id"),
    )

    session_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str | None] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text)
    component: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB)
    requested_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    consumed_by: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    result_tokens: Mapped[int | None] = mapped_column(BigInteger)
