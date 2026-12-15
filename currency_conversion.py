"""Conservative, freshness-checked currency conversion for DEMO risk calculations.

Rates are built only from broker-provided conversion-chain symbols and live
bid/ask quotes. No external or guessed FX rates are accepted.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import isfinite


class CurrencyConversionError(ValueError):
    """Raised when a safe broker conversion rate cannot be established."""


@dataclass(frozen=True)
class ConversionQuote:
    symbol_id: int
    base_asset_id: int
    quote_asset_id: int
    bid: float
    ask: float
    age_seconds: float


def _positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CurrencyConversionError(f"{name} must be a finite positive number.")
    if not isfinite(value) or value <= 0:
        raise CurrencyConversionError(f"{name} must be a finite positive number.")
    return float(value)


def conversion_rate(*, source_asset_id: int, target_asset_id: int,
                     quotes, max_quote_age_seconds: float = 30.0) -> float:
    """Return a conservative source-to-target conversion rate.

    Base->quote uses bid; quote->base uses 1/ask. For a multi-leg route, the
    returned rate is the product of those conservative executable-side rates.
    """
    if any(isinstance(x, bool) or not isinstance(x, int) or x <= 0
           for x in (source_asset_id, target_asset_id)):
        raise CurrencyConversionError("Asset IDs must be positive integers.")
    if source_asset_id == target_asset_id:
        return 1.0
    max_age = _positive(max_quote_age_seconds, "maximum quote age")

    graph = {}
    seen_symbols = set()
    for quote in quotes:
        try:
            sid = quote.symbol_id
            base = quote.base_asset_id
            counter = quote.quote_asset_id
            bid = _positive(quote.bid, "bid")
            ask = _positive(quote.ask, "ask")
            age = quote.age_seconds
        except AttributeError as exc:
            raise CurrencyConversionError("Conversion quote is incomplete.") from exc
        if any(isinstance(x, bool) or not isinstance(x, int) or x <= 0
               for x in (sid, base, counter)) or base == counter:
            raise CurrencyConversionError("Conversion symbol metadata is invalid.")
        if sid in seen_symbols:
            raise CurrencyConversionError("Duplicate conversion symbol was supplied.")
        seen_symbols.add(sid)
        if not isinstance(age, (int, float)) or isinstance(age, bool) or not isfinite(age) or age < 0 or age > max_age:
            raise CurrencyConversionError("Conversion quote is stale or has an invalid age.")
        if ask < bid:
            raise CurrencyConversionError("Conversion quote is crossed.")
        graph.setdefault(base, []).append((counter, bid))
        graph.setdefault(counter, []).append((base, 1.0 / ask))

    queue = deque([(source_asset_id, 1.0)])
    visited = {source_asset_id}
    while queue:
        asset, rate = queue.popleft()
        for next_asset, leg_rate in graph.get(asset, ()):
            if next_asset in visited:
                continue
            combined = rate * leg_rate
            if next_asset == target_asset_id:
                if not isfinite(combined) or combined <= 0:
                    raise CurrencyConversionError("Calculated conversion rate is invalid.")
                return combined
            visited.add(next_asset)
            queue.append((next_asset, combined))
    raise CurrencyConversionError("No fresh broker conversion path connects the required assets.")
