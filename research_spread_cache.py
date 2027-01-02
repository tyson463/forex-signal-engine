"""Stable fingerprints for verified shared research market-data caches."""
from __future__ import annotations

import hashlib
import json
from math import isfinite


def candle_history_fingerprint(history_item: dict) -> str:
    """Hash the exact validated OHLC/time sequence used to price-check spread ticks."""
    if not isinstance(history_item, dict):
        raise ValueError("candle history item must be a mapping")
    candles = history_item.get("candles")
    if not isinstance(candles, list) or not candles:
        raise ValueError("candle history must be a non-empty list")

    normalized = []
    seen = set()
    for candle in candles:
        if not isinstance(candle, dict):
            raise ValueError("candle history contains a malformed row")
        timestamp = candle.get("timestamp")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
            raise ValueError("candle history contains an invalid timestamp")
        if timestamp in seen:
            raise ValueError("candle history contains duplicate timestamps")
        seen.add(timestamp)
        prices = []
        for key in ("open", "high", "low", "close"):
            value = candle.get(key)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not isfinite(float(value)) or value <= 0):
                raise ValueError(f"candle history contains an invalid {key} price")
            prices.append(float(value))
        open_price, high, low, close = prices
        if high < max(open_price, close, low) or low > min(open_price, close, high):
            raise ValueError("candle history contains inconsistent OHLC values")
        normalized.append({
            "timestamp": timestamp,
            "open": prices[0], "high": prices[1],
            "low": prices[2], "close": prices[3],
            "complete": candle.get("complete") is True,
        })

    normalized.sort(key=lambda row: row["timestamp"])
    payload = json.dumps(
        normalized, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
