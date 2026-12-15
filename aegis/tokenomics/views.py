"""Read models for token drivers."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

Hint = Literal["result_heavy", "long_lived_results", "delegated", "unpriced"]


class TokenSplit(BaseModel):
    input_tokens: int = Field(description="All input, including cached and cache writes")
    cached_input_tokens: int
    cache_write_tokens: int
    output_tokens: int


class DriverRow(BaseModel):
    driver: Literal["tool_results", "delegated"]
    estimated: bool = Field(description="True when split across calls by result size")
    component_id: UUID | None = None
    component_kind: str
    component_path: str
    model: str
    provider: str | None = None
    tool_calls: int
    model_calls: int
    sessions: int
    result_tokens: int = Field(description="Size of the results themselves, before re-reads")
    avg_result_tokens: int
    tokens: TokenSplit
    cost_usd: Decimal | None = None
    share: float = Field(description="Share of the scope's cost, or of its tokens if unpriced")
    cheaper_model: str | None = None
    cheaper_cost_usd: Decimal | None = None
    hints: list[Hint] = Field(default_factory=list)


class RemainderRow(BaseModel):
    """Tokens no component drove: prompts, conversation, reasoning, tool definitions."""

    model: str
    provider: str | None = None
    tokens: TokenSplit
    cost_usd: Decimal | None = None
    share: float


class TokenDriversReport(BaseModel):
    scope: Literal["session", "agent", "kind"]
    total_tokens: TokenSplit
    total_cost_usd: Decimal | None = None
    attributed_share: float = Field(description="Share of tokens attributed to components")
    drivers: list[DriverRow]
    unattributed: list[RemainderRow]
    unpriced_models: list[str] = Field(default_factory=list)
    method: str = (
        "Tool results are estimated: each model call's input is split across the tool "
        "results then in context, by size. Subagent calls are exact. Costs use list or "
        "organization prices."
    )


class ModelPriceView(BaseModel):
    model: str
    input: Decimal
    cached_input: Decimal
    cache_write: Decimal
    output: Decimal
    source: Literal["catalog", "organization"]
