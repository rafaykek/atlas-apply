"""Claude pricing (USD per 1M tokens) for cost accounting. Update when prices change.

Source: Anthropic first-party API price list (cached 2026-11). Cache writes (5-minute TTL) cost
1.25x input; cache reads are listed explicitly where published.
"""

from __future__ import annotations

from dataclasses import dataclass

WEB_SEARCH_USD_PER_REQUEST = 10.0 / 1000  # $10 per 1,000 searches


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        return self.input * 1.25


PRICES: dict[str, Price] = {
    "claude-fable-5-2": Price(8.00, 40.00, 0.20),
    "claude-fable-5-1": Price(10.00, 50.00, 1.00),
    "claude-fable-5": Price(10.00, 50.00, 1.00),
    "claude-opus-5-5": Price(4.00, 20.00, 0.20),
    "claude-opus-5": Price(5.00, 25.00, 0.50),
    "claude-opus-4-8": Price(5.00, 25.00, 0.50),
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.10),
    "claude-sonnet-5": Price(2.00, 10.00, 0.20),
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01),
}

# Models offered in Settings → Models (id, label, note)
MODEL_CHOICES = [
    ("claude-opus-5-5", "Claude Opus 5.5", "Default. Best quality for writing and judgement. $4 / $20 per MTok"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5", "Faster, half the price of Opus. $2 / $10 per MTok"),
    ("claude-haiku-5-5", "Claude Haiku 5.5", "Cheapest; fine for bulk extraction/classification. $0.10 / $0.50 per MTok"),
    ("claude-fable-5-2", "Claude Fable 5.2", "Most capable, most expensive. $8 / $40 per MTok"),
]

# Models that support server-side refusal fallbacks (`fallbacks: "default"`).
FALLBACK_CAPABLE = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read: int = 0,
    cache_write: int = 0,
    web_searches: int = 0,
) -> float:
    price = PRICES.get(model) or PRICES["claude-opus-5-5"]
    total = (
        input_tokens * price.input
        + output_tokens * price.output
        + cache_read * price.cache_read
        + cache_write * price.cache_write
    ) / 1_000_000
    return round(total + web_searches * WEB_SEARCH_USD_PER_REQUEST, 6)
