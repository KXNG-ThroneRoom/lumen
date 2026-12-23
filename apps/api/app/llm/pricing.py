"""Per-model token prices, as data, for cost *estimates* on recorded model calls.

Source: Anthropic published pricing as bundled in the Claude API reference,
checked 2026-11-03. These are estimates for audit records, not invoices: they
ignore batch discounts, fallback attempts billed at another model's rate,
refusal billing rules and any negotiated pricing.

Prices are US dollars per million tokens. Cache writes use the 5-minute TTL
rate (1.25x input), which is what Lumen's ``ephemeral`` cache_control uses.
Cache reads are 0.1x input except where the reference lists a model-specific
rate (Claude Opus 5.5 and Sonnet 5.5: 0.05x; Claude Fable 5.2: 0.025x).
"""

from __future__ import annotations

from dataclasses import dataclass

from .types import LLMUsage

PRICING_SOURCE_DATE = "2026-11-03"
CACHE_WRITE_MULTIPLIER = 1.25
DEFAULT_CACHE_READ_MULTIPLIER = 0.1


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float
    cache_read_multiplier: float = DEFAULT_CACHE_READ_MULTIPLIER
    cache_write_multiplier: float = CACHE_WRITE_MULTIPLIER


PRICES: dict[str, ModelPrice] = {
    "claude-opus-5-5": ModelPrice(4.00, 20.00, cache_read_multiplier=0.05),
    "claude-sonnet-5-5": ModelPrice(2.00, 10.00, cache_read_multiplier=0.05),
    "claude-haiku-5-5": ModelPrice(0.10, 0.50),
    "claude-fable-5-2": ModelPrice(8.00, 40.00, cache_read_multiplier=0.025),
}

# model -> (prompt-token threshold, price applied when the prompt exceeds it)
LONG_PROMPT_PRICES: dict[str, tuple[int, ModelPrice]] = {
    "claude-haiku-5-5": (100_000, ModelPrice(0.50, 2.50)),
}


def _lookup(model: str) -> str | None:
    if model in PRICES:
        return model
    # Dated snapshot ids, e.g. "<alias>-20261101", price like their alias.
    matches = [key for key in PRICES if model.startswith(key + "-")]
    return max(matches, key=len) if matches else None


def price_for(model: str, prompt_tokens: int = 0) -> ModelPrice | None:
    key = _lookup(model)
    if key is None:
        return None
    long_tier = LONG_PROMPT_PRICES.get(key)
    if long_tier is not None and prompt_tokens > long_tier[0]:
        return long_tier[1]
    return PRICES[key]


def estimate_cost(model: str, usage: LLMUsage) -> float | None:
    """Estimated USD cost of one call, or None when the model's price is unknown."""

    prompt_tokens = usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    price = price_for(model, prompt_tokens)
    if price is None:
        return None
    dollars = (
        usage.input_tokens * price.input_per_mtok
        + usage.cache_read_input_tokens * price.input_per_mtok * price.cache_read_multiplier
        + usage.cache_creation_input_tokens * price.input_per_mtok * price.cache_write_multiplier
        + usage.output_tokens * price.output_per_mtok
    ) / 1_000_000
    return round(dollars, 8)
