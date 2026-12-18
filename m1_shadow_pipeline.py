"""Pure tick-to-M1-to-shadow-decision pipeline for cTrader DEMO market data.

Transport, credentials, persistence and order execution are intentionally outside
this module. It consumes timestamped bid/ask updates and emits research-only
decisions for completed M1 candles.
"""
from __future__ import annotations

from collections import defaultdict, deque
from math import isfinite

from candle_shadow_evaluator import CandleShadowEvaluator
from m1_candle_builder import M1BidCandleBuilder


class M1ShadowPipeline:
    """Join fresh bid/ask ticks, build M1 bars, and shadow-evaluate each close."""

    def __init__(self, *, atr_period=14, history_size=120, evaluator=None):
        if isinstance(history_size, bool) or not isinstance(history_size, int) or history_size < atr_period + 1:
            raise ValueError("history_size must be at least atr_period + 1")
        self.atr_period = atr_period
        self.history_size = history_size
        self.builder = M1BidCandleBuilder()
        self.evaluator = evaluator or CandleShadowEvaluator(atr_period=atr_period)
        self._quotes = {}
        self._history = defaultdict(lambda: deque(maxlen=history_size))

    def process_tick(self, symbol, *, timestamp_ms, bid=None, ask=None, pip_size, now_timestamp):
        """Consume one partial or complete spot update.

        cTrader event timestamps are UTC milliseconds; evaluator timestamps are
        UTC seconds. Bid and ask freshness are tracked independently. Only bid
        updates build OHLC because the M1 candle source is explicitly bid-side.
        """
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol is required")
        if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, int) or timestamp_ms <= 0:
            raise ValueError("timestamp_ms must be a positive integer")
        if isinstance(now_timestamp, bool) or not isinstance(now_timestamp, (int, float)) or not isfinite(float(now_timestamp)):
            raise ValueError("now_timestamp must be finite")
        if isinstance(pip_size, bool) or not isinstance(pip_size, (int, float)) or not isfinite(float(pip_size)) or pip_size <= 0:
            raise ValueError("pip_size must be finite and positive")
        key = symbol.strip().upper()
        quote = dict(self._quotes.get(key, {}))

        for side, value in (("bid", bid), ("ask", ask)):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)) or value <= 0:
                raise ValueError(f"{side} must be finite and positive")
            old_stamp = quote.get(f"{side}_timestamp_ms", 0)
            if timestamp_ms < old_stamp:
                continue
            quote[side] = float(value)
            quote[f"{side}_timestamp_ms"] = timestamp_ms

        self._quotes[key] = quote
        completed = None
        if bid is not None and quote.get("bid_timestamp_ms") == timestamp_ms:
            completed = self.builder.update(key, timestamp_ms=timestamp_ms, bid=quote["bid"])

        if completed is None:
            return None

        history = self._history[key]
        history.append(completed)
        if "bid" not in quote or "ask" not in quote:
            return {
                "symbol": key, "candle_timestamp": completed["timestamp"],
                "signal": "WAIT", "reason": "Bid/ask quote is incomplete.",
                "research_only": True, "execution_enabled": False,
                "orders_submitted": False,
            }

        quote_seconds = {
            "bid": quote["bid"], "ask": quote["ask"],
            "bid_timestamp": quote["bid_timestamp_ms"] / 1000.0,
            "ask_timestamp": quote["ask_timestamp_ms"] / 1000.0,
        }
        return self.evaluator.process(
            symbol=key, candle=completed, history=list(history), quote=quote_seconds,
            now_timestamp=float(now_timestamp), pip_size=float(pip_size),
        )

    def seed_history(self, symbol, candles):
        """Load completed broker M1 history before streaming; never seeds partial bars."""
        key = str(symbol).strip().upper()
        if not key or key not in self._history:
            if not key:
                raise ValueError("symbol is required")
        rows = list(candles)
        if len(rows) > self.history_size:
            rows = rows[-self.history_size:]
        previous = None
        for candle in rows:
            if not isinstance(candle, dict):
                raise ValueError("history candles must be dictionaries")
            if candle.get("complete") is False:
                raise ValueError("history cannot contain an unfinished candle")
            stamp = candle.get("timestamp")
            values = [candle.get(name) for name in ("open", "high", "low", "close")]
            if (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
                    or not isfinite(float(stamp)) or stamp <= 0
                    or any(isinstance(v, bool) or not isinstance(v, (int, float))
                           or not isfinite(float(v)) or v <= 0 for v in values)):
                raise ValueError("history contains invalid candle data")
            if previous is not None and stamp <= previous:
                raise ValueError("history candles must be strictly chronological")
            o, h, low, close = map(float, values)
            if h < max(o, close, low) or low > min(o, close):
                raise ValueError("history candle OHLC values are inconsistent")
            previous = stamp
        self._history[key].clear()
        self._history[key].extend(dict(row) for row in rows)
        return len(rows)

    def reset_feed(self, symbol=None, *, preserve_history=False):
        """Discard partial candles and quotes; optionally retain completed ATR history.

        A transient socket reconnect must not erase the broker-seeded warm-up
        window. Explicit worker shutdown keeps the default full reset.
        """
        if symbol is None:
            self.builder.reset()
            self._quotes.clear()
            if not preserve_history:
                self._history.clear()
        else:
            key = str(symbol).strip().upper()
            self.builder.reset(key)
            self._quotes.pop(key, None)
            if not preserve_history:
                self._history.pop(key, None)

    def history_count(self, symbol):
        return len(self._history.get(str(symbol).strip().upper(), ()))
