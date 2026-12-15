"""Published list prices per million tokens (USD), standard tier.

Sources, read 2026-10-06:
- Anthropic: Claude API model table. Cache reads are 0.1x input (Opus 5.5 and Sonnet 5.5:
  $0.20) and 5-minute cache writes 1.25x input.
- OpenAI: developers.openai.com/api/docs/pricing (standard tier). OpenAI has no separate
  cache-write price; writes bill as input.

Models not listed here have no price until AEGIS adds one. Prices are never guessed from a
model's name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

PRICED_AT = "2026-10-06"
MILLION = Decimal(1_000_000)
MICRO_DOLLAR = Decimal("0.000001")


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens."""

    input: Decimal
    cached_input: Decimal
    cache_write: Decimal
    output: Decimal
    source: str = "catalog"


@dataclass(frozen=True)
class TokenBreakdown:
    """Tokens by billing class. ``uncached_input`` excludes cache reads and writes."""

    uncached_input: Decimal = Decimal(0)
    cached_input: Decimal = Decimal(0)
    cache_write: Decimal = Decimal(0)
    output: Decimal = Decimal(0)

    def cost(self, price: ModelPrice) -> Decimal:
        total = (
            self.uncached_input * price.input
            + self.cached_input * price.cached_input
            + self.cache_write * price.cache_write
            + self.output * price.output
        ) / MILLION
        return total.quantize(MICRO_DOLLAR)


def _anthropic(inp: str, out: str, cached: str | None = None) -> ModelPrice:
    i = Decimal(inp)
    return ModelPrice(
        input=i,
        cached_input=Decimal(cached) if cached else i / 10,
        cache_write=i * Decimal("1.25"),
        output=Decimal(out),
    )


def _openai(inp: str, cached: str | None, out: str) -> ModelPrice:
    i = Decimal(inp)
    return ModelPrice(
        input=i,
        cached_input=Decimal(cached) if cached is not None else i,
        cache_write=i,
        output=Decimal(out),
    )


CATALOG: dict[str, ModelPrice] = {
    # Anthropic
    "claude-fable-5-1": _anthropic("10", "50", "0.25"),
    "claude-fable-5": _anthropic("10", "50"),
    "claude-opus-5-5": _anthropic("4", "20", "0.20"),
    "claude-opus-5": _anthropic("5", "25"),
    "claude-opus-4-8": _anthropic("5", "25"),
    "claude-opus-4-7": _anthropic("5", "25"),
    "claude-opus-4-6": _anthropic("5", "25"),
    "claude-sonnet-5-5": _anthropic("2", "10", "0.20"),
    "claude-sonnet-5": _anthropic("2", "10"),
    "claude-sonnet-4-6": _anthropic("3", "15"),
    "claude-haiku-4-5": _anthropic("1", "5"),
    # OpenAI
    "gpt-6-astra": _openai("10", "1", "50"),
    "gpt-6.1-sol": _openai("2", "0.10", "10"),
    "gpt-6-sol": _openai("2", "0.20", "10"),
    "gpt-6-luna": _openai("0.10", "0.01", "0.50"),
    "gpt-5.6-sol": _openai("4", "0.40", "20"),
    "gpt-5.6-terra": _openai("2", "0.20", "12"),
    "gpt-5.6-luna": _openai("0.20", "0.02", "1.20"),
    "gpt-5.5": _openai("5", "0.50", "30"),
    "gpt-5.5-pro": _openai("30", None, "180"),
    "gpt-5.4": _openai("2.50", "0.25", "15"),
    "gpt-5.4-mini": _openai("0.75", "0.075", "4.50"),
    "gpt-5.4-nano": _openai("0.20", "0.02", "1.25"),
    "gpt-5.4-pro": _openai("30", None, "180"),
    "gpt-5.2": _openai("1.75", "0.175", "14"),
    "gpt-5.2-pro": _openai("21", None, "168"),
    "gpt-5.1": _openai("1.25", "0.125", "10"),
    "gpt-5": _openai("1.25", "0.125", "10"),
    "gpt-5-mini": _openai("0.25", "0.025", "2"),
    "gpt-5-nano": _openai("0.05", "0.005", "0.40"),
    "gpt-5-pro": _openai("15", None, "120"),
    "gpt-4.1": _openai("2", "0.50", "8"),
    "gpt-4.1-mini": _openai("0.40", "0.10", "1.60"),
    "gpt-4.1-nano": _openai("0.10", "0.025", "0.40"),
}

# The next tier down in the same family: the model to try first when a tool's usage
# is costly. A suggestion of something to evaluate, never a claim of equal quality.
CHEAPER_TIER: dict[str, str] = {
    "claude-fable-5-1": "claude-opus-5-5",
    "claude-fable-5": "claude-opus-5-5",
    "claude-opus-5-5": "claude-sonnet-5-5",
    "claude-opus-5": "claude-sonnet-5-5",
    "claude-opus-4-8": "claude-sonnet-5-5",
    "claude-opus-4-7": "claude-sonnet-5-5",
    "claude-opus-4-6": "claude-sonnet-5-5",
    "claude-sonnet-5-5": "claude-haiku-4-5",
    "claude-sonnet-5": "claude-haiku-4-5",
    "claude-sonnet-4-6": "claude-haiku-4-5",
    "gpt-6-astra": "gpt-6.1-sol",
    "gpt-6.1-sol": "gpt-6-luna",
    "gpt-6-sol": "gpt-6-luna",
    "gpt-5.6-sol": "gpt-5.6-terra",
    "gpt-5.6-terra": "gpt-5.6-luna",
    "gpt-5.5": "gpt-5.4",
    "gpt-5.4": "gpt-5.4-mini",
    "gpt-5.4-mini": "gpt-5.4-nano",
    "gpt-5.2": "gpt-5-mini",
    "gpt-5.1": "gpt-5-mini",
    "gpt-5": "gpt-5-mini",
    "gpt-5-mini": "gpt-5-nano",
    "gpt-4.1": "gpt-4.1-mini",
    "gpt-4.1-mini": "gpt-4.1-nano",
}

_DATE_SUFFIX = re.compile(r"(?:-\d{4}-\d{2}-\d{2}|-\d{8}|@\d{8})$")


def normalize(model: str) -> str:
    """``openai/gpt-4.1-mini-2025-04-14`` and ``anthropic.claude-opus-5-5`` → catalog ids."""

    name = model.strip().lower()
    for prefix in ("anthropic/", "openai/", "anthropic.", "us.anthropic."):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    return _DATE_SUFFIX.sub("", name)
