"""Read models returned by the session telemetry API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from aegis.telemetry.events import TokenTotals


class SessionSummary(BaseModel):
    id: UUID
    external_id: str
    agent_id: UUID
    agent_name: str
    agent_kind: str = Field(default="custom", description="custom agent or subscription")
    owner_id: UUID | None = Field(default=None, description="The person a subscription is for")
    tool: str | None = Field(default=None, description="Coding assistant, for subscriptions")
    customer_id: str | None = None
    end_user_id: str | None = None
    framework: str | None = None
    status: str = Field(
        description="active, completed, failed, interrupted, or idle: active but no events "
        "for 30 minutes (its end was never reported)"
    )
    input_preview: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    last_event_at: datetime
    duration_ms: int | None = Field(
        default=None, description="Wall time for ended or idle sessions; None while active"
    )
    llm_call_count: int
    tool_call_count: int
    usage: TokenTotals
    reported_cost_usd: Decimal | None = None


class SessionPage(BaseModel):
    sessions: list[SessionSummary]
    next_cursor: str | None = Field(default=None, description="Pass as ?cursor= for more")


class LlmCallEntry(BaseModel):
    kind: Literal["llm_call"] = "llm_call"
    id: UUID
    call_id: str
    occurred_at: datetime
    started_at: datetime | None = None
    agent_name: str | None = None
    provider: str | None = None
    model: str
    response_model: str | None = None
    usage: TokenTotals
    latency_ms: int | None = None
    finish_reason: str | None = None
    error_type: str | None = None
    reported_cost_usd: Decimal | None = None


class ToolDecisionEntry(BaseModel):
    kind: Literal["tool_decision"] = "tool_decision"
    id: UUID
    occurred_at: datetime
    tool_name: str
    decision: str
    phase: str | None = Field(default=None, description="input (call) or output (result)")
    risk_level: str | None = None
    action_types: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)


TimelineEntry = Annotated[LlmCallEntry | ToolDecisionEntry, Field(discriminator="kind")]


class SessionDetail(SessionSummary):
    output_preview: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    models: list[str] = Field(default_factory=list)
    timeline: list[TimelineEntry] = Field(default_factory=list)
    timeline_truncated: bool = False


class UsageRow(BaseModel):
    key: str | None = Field(description="Group value; None means unattributed")
    label: str | None = None
    sessions: int
    llm_calls: int
    usage: TokenTotals


class UsageReport(BaseModel):
    group_by: str
    since: datetime
    before: datetime
    totals: UsageRow
    rows: list[UsageRow]
