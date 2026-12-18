"""Causal M1 candle aggregation from timestamped cTrader bid ticks.

This module is pure and side-effect free. It does not connect to cTrader or
submit orders. A candle is emitted only after the first tick of a later minute.
Missing minutes are never fabricated.
"""
from __future__ import annotations

from math import isfinite


class M1BidCandleBuilder:
    """Build completed one-minute bid OHLC candles from ordered spot events."""

    def __init__(self):
        self._current = {}
        self._last_tick_ms = {}

    @staticmethod
    def _valid_tick(timestamp_ms, bid):
        if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, int) or timestamp_ms <= 0:
            raise ValueError("tick timestamp must be a positive UTC millisecond integer")
        if isinstance(bid, bool) or not isinstance(bid, (int, float)):
            raise ValueError("bid must be numeric")
        bid = float(bid)
        if not isfinite(bid) or bid <= 0:
            raise ValueError("bid must be finite and positive")
        return timestamp_ms // 60000 * 60, bid

    def update(self, symbol, *, timestamp_ms, bid):
        """Add one bid tick; return a completed candle or None.

        Any tick older than the last accepted tick for that symbol is ignored,
        including out-of-order ticks within the same minute. On a minute
        boundary, the prior candle is emitted and the new minute is started.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol is required")
        minute_start, price = self._valid_tick(timestamp_ms, bid)
        key = symbol.strip().upper()

        if timestamp_ms < self._last_tick_ms.get(key, 0):
            return None

        current = self._current.get(key)
        if current is None:
            self._current[key] = self._new_candle(minute_start, price)
            self._last_tick_ms[key] = timestamp_ms
            return None

        if minute_start < current["timestamp"]:
            return None

        self._last_tick_ms[key] = timestamp_ms
        if minute_start == current["timestamp"]:
            current["high"] = max(current["high"], price)
            current["low"] = min(current["low"], price)
            current["close"] = price
            return None

        completed = {**current, "complete": True, "source": "ctrader_spot_bid"}
        self._current[key] = self._new_candle(minute_start, price)
        return completed

    @staticmethod
    def _new_candle(timestamp, price):
        return {
            "timestamp": timestamp,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "complete": False,
        }

    def reset(self, symbol=None):
        """Reset one symbol, or all symbols, after a feed disconnect."""
        if symbol is None:
            self._current.clear()
            self._last_tick_ms.clear()
        else:
            key = str(symbol).strip().upper()
            self._current.pop(key, None)
            self._last_tick_ms.pop(key, None)
