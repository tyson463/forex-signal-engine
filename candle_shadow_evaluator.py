"""Idempotent research-only processing for completed M1 candle opportunities.

This layer evaluates each symbol/candle timestamp at most once per process.
It records the decision in memory only and never submits or sizes orders.
"""
from __future__ import annotations

from collections import deque
from math import isfinite

from candle_opportunity import calculate_atr, evaluate_candle_opportunity


class CandleShadowEvaluator:
    """Evaluate completed candles once and expose an auditable signal record."""

    def __init__(self, *, max_seen=10000, atr_period=14, evaluator=None):
        if isinstance(max_seen, bool) or not isinstance(max_seen, int) or max_seen < 1:
            raise ValueError("max_seen must be a positive integer")
        if isinstance(atr_period, bool) or not isinstance(atr_period, int) or atr_period < 1:
            raise ValueError("atr_period must be a positive integer")
        self.max_seen = max_seen
        self.atr_period = atr_period
        self._seen = set()
        self._order = deque()
        self._evaluator = evaluator or evaluate_candle_opportunity

    def process(self, *, symbol, candle, history, quote, now_timestamp, pip_size,
                candle_period_seconds=60, max_candle_age_seconds=None,
                strategy_version="single-candle-impulse-0.1"):
        """Return a shadow decision, or a duplicate marker for a seen candle.

        history must contain chronological completed candles including candle.
        quote must contain bid/ask and their independent UTC-second timestamps.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol is required")
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise ValueError("a completed candle is required")
        timestamp = candle.get("timestamp")
        if (isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
                or not isfinite(float(timestamp)) or timestamp <= 0):
            raise ValueError("candle timestamp must be finite and positive")
        if not isinstance(quote, dict):
            raise ValueError("a quote dictionary is required")
        key = (symbol.strip().upper(), timestamp)
        if key in self._seen:
            return {
                "symbol": key[0], "candle_timestamp": timestamp,
                "duplicate": True, "signal": "SKIP",
                "research_only": True, "execution_enabled": False,
                "orders_submitted": False,
            }

        if not isinstance(history, (list, tuple)) or not history or history[-1] is not candle:
            raise ValueError("history must end with the exact candle being evaluated")
        atr = calculate_atr(history, period=self.atr_period)
        if atr is None:
            decision = {
                "strategy_version": strategy_version,
                "signal": "WAIT", "reason": "Insufficient completed candle history for ATR.",
                "research_only": True, "execution_enabled": False,
                "orders_submitted": False,
            }
        else:
            decision = self._evaluator(
                candle=candle, atr=atr,
                bid=quote.get("bid"), ask=quote.get("ask"),
                bid_timestamp=quote.get("bid_timestamp"),
                ask_timestamp=quote.get("ask_timestamp"),
                now_timestamp=now_timestamp, pip_size=pip_size,
                candle_period_seconds=candle_period_seconds,
                max_candle_age_seconds=max_candle_age_seconds or candle_period_seconds * 1.5,
            )

        self._remember(key)
        decision["strategy_version"] = strategy_version
        return {
            **decision,
            "_completed_candle": dict(candle),
            "_atr": atr,
            "symbol": key[0],
            "candle_timestamp": timestamp,
            "duplicate": False,
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
        }

    def _remember(self, key):
        self._seen.add(key)
        self._order.append(key)
        while len(self._order) > self.max_seen:
            expired = self._order.popleft()
            self._seen.discard(expired)

    def reset(self):
        """Clear in-memory deduplication after a full worker restart."""
        self._seen.clear()
        self._order.clear()
