"""Price token drivers and compose the report shown on session, agent, and person pages."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Literal

from aegis.pricing import PriceBook, TokenBreakdown
from aegis.tokenomics.attribution import DELEGATED
from aegis.tokenomics.repository import (
    DriverRecord,
    DriverScope,
    ModelTotals,
    TokenomicsRepository,
)
from aegis.tokenomics.views import (
    DriverRow,
    Hint,
    RemainderRow,
    TokenDriversReport,
    TokenSplit,
)

# A result this large (about 16 KB of text) is worth trimming or summarizing.
RESULT_HEAVY_TOKENS = 4_000
# Re-read this many times over its own size, a result has outstayed its usefulness.
LONG_LIVED_REREADS = 50
# Advice is only worth showing on drivers that carry real weight in the total.
HINT_MIN_SHARE = 0.03
MAX_DRIVER_ROWS = 5_000


def _rank(row: DriverRow) -> float:
    return row.share


def _breakdown(
    input_tokens: float, cached: float, written: float, output: float
) -> TokenBreakdown:
    uncached = max(0.0, input_tokens - cached - written)
    return TokenBreakdown(
        uncached_input=Decimal(str(uncached)),
        cached_input=Decimal(str(cached)),
        cache_write=Decimal(str(written)),
        output=Decimal(str(output)),
    )


def _split(input_tokens: float, cached: float, written: float, output: float) -> TokenSplit:
    return TokenSplit(
        input_tokens=round(input_tokens),
        cached_input_tokens=round(cached),
        cache_write_tokens=round(written),
        output_tokens=round(output),
    )


class TokenomicsQueryService:
    def __init__(self, repository: TokenomicsRepository, prices: PriceBook) -> None:
        self._repository = repository
        self._prices = prices

    async def report(
        self, scope: DriverScope, kind: Literal["session", "agent", "kind"], limit: int = 50
    ) -> TokenDriversReport:
        # Every row feeds the totals and the unattributed remainder; only the top rows
        # are returned for display.
        records = await self._repository.drivers(scope, MAX_DRIVER_ROWS)
        totals = await self._repository.model_totals(scope)
        unpriced = sorted({t.model for t in totals if self._prices.price(t.model) is None})

        drivers = [self._driver(r) for r in records]
        unattributed = self._remainder(totals, records)
        total_tokens = sum(t.input_tokens + t.output_tokens for t in totals)
        costs = [
            self._prices.cost(
                t.model,
                _breakdown(
                    t.input_tokens, t.cached_input_tokens, t.cache_write_tokens, t.output_tokens
                ),
            )
            for t in totals
        ]
        known = [c for c in costs if c is not None]
        total_cost = sum(known, Decimal(0)) if known else None
        for row in [*drivers, *unattributed]:
            if total_cost and row.cost_usd is not None:
                row.share = float(row.cost_usd / total_cost)
            elif total_tokens:
                row.share = (row.tokens.input_tokens + row.tokens.output_tokens) / total_tokens
        for row in drivers:
            if row.share < HINT_MIN_SHARE:
                row.hints = [h for h in row.hints if h in ("delegated", "unpriced")]
        attributed = sum(r.tokens.input_tokens + r.tokens.output_tokens for r in drivers)
        return TokenDriversReport(
            scope=kind,
            total_tokens=_split(
                sum(t.input_tokens for t in totals),
                sum(t.cached_input_tokens for t in totals),
                sum(t.cache_write_tokens for t in totals),
                sum(t.output_tokens for t in totals),
            ),
            total_cost_usd=total_cost,
            attributed_share=attributed / total_tokens if total_tokens else 0.0,
            drivers=sorted(drivers, key=_rank, reverse=True)[:limit],
            unattributed=unattributed,
            unpriced_models=unpriced,
        )

    def _driver(self, record: DriverRecord) -> DriverRow:
        breakdown = _breakdown(
            record.input_tokens,
            record.cached_input_tokens,
            record.cache_write_tokens,
            record.output_tokens,
        )
        cost = self._prices.cost(record.model, breakdown)
        cheaper = self._prices.cheaper_tier(record.model)
        cheaper_cost = self._prices.cost(cheaper, breakdown) if cheaper else None
        avg_result = record.result_tokens // record.tool_calls if record.tool_calls else 0
        hints: list[Hint] = []
        if record.driver == DELEGATED:
            hints.append("delegated")
        if avg_result >= RESULT_HEAVY_TOKENS:
            hints.append("result_heavy")
        if (
            record.result_tokens
            and record.input_tokens / record.result_tokens >= LONG_LIVED_REREADS
        ):
            hints.append("long_lived_results")
        if cost is None:
            hints.append("unpriced")
        return DriverRow(
            driver=record.driver,  # type: ignore[arg-type]
            estimated=record.driver != DELEGATED,
            component_id=record.component_id,
            component_kind=record.component_kind,
            component_path=record.component_path,
            model=record.model,
            provider=record.provider,
            tool_calls=record.tool_calls,
            model_calls=record.model_calls,
            sessions=record.sessions,
            result_tokens=record.result_tokens,
            avg_result_tokens=avg_result,
            tokens=_split(
                record.input_tokens,
                record.cached_input_tokens,
                record.cache_write_tokens,
                record.output_tokens,
            ),
            cost_usd=cost,
            share=0.0,
            cheaper_model=cheaper,
            cheaper_cost_usd=cheaper_cost,
            hints=hints,
        )

    def _remainder(
        self, totals: list[ModelTotals], records: list[DriverRecord]
    ) -> list[RemainderRow]:
        attributed: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
        for r in records:
            a = attributed[r.model]
            a[0] += r.input_tokens
            a[1] += r.cached_input_tokens
            a[2] += r.cache_write_tokens
            a[3] += r.output_tokens
        rows = []
        for t in totals:
            a = attributed[t.model]
            values = (
                max(0.0, t.input_tokens - a[0]),
                max(0.0, t.cached_input_tokens - a[1]),
                max(0.0, t.cache_write_tokens - a[2]),
                max(0.0, t.output_tokens - a[3]),
            )
            if not values[0] and not values[3]:
                continue
            rows.append(
                RemainderRow(
                    model=t.model,
                    provider=t.provider,
                    tokens=_split(*values),
                    cost_usd=self._prices.cost(t.model, _breakdown(*values)),
                    share=0.0,
                )
            )
        return rows
