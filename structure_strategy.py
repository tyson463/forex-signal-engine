"""Structure-led breakout research strategy.

Uses only completed OHLC candles. Swing points are confirmed with bars on both
sides; the current close can break the latest confirmed swing without requiring
a candle pattern. This module is diagnostic only and never places orders.
"""
from math import isfinite

VERSION = "structure-breakout-0.1"
PIVOT_LEFT = 2
PIVOT_RIGHT = 2
ATR_PERIOD = 14
MAX_SPREAD_TO_ATR = 0.20
MAX_BREAKOUT_EXTENSION_ATR = 0.50


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{label} must be a finite number.")
    return float(value)


def _validate(candles):
    if not isinstance(candles, (list, tuple)) or len(candles) < 40:
        raise ValueError("At least 40 completed candles are required.")
    rows = []
    previous = None
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise ValueError(f"Candle {index} must be a completed mapping.")
        stamp = _finite(candle.get("timestamp"), f"candle {index} timestamp")
        if stamp <= 0 or (previous is not None and stamp <= previous):
            raise ValueError("Candle timestamps must be positive and strictly increasing.")
        previous = stamp
        row = {"timestamp": stamp}
        for field in ("open", "high", "low", "close"):
            value = _finite(candle.get(field), f"candle {index} {field}")
            if value <= 0:
                raise ValueError(f"Candle {index} {field} must be positive.")
            row[field] = value
        if row["high"] < max(row["open"], row["close"], row["low"]):
            raise ValueError(f"Candle {index} has an invalid high.")
        if row["low"] > min(row["open"], row["close"], row["high"]):
            raise ValueError(f"Candle {index} has an invalid low.")
        rows.append(row)
    return rows


def _confirmed_pivots(rows):
    highs, lows = [], []
    # A pivot at i is only knowable after PIVOT_RIGHT later bars have closed.
    for i in range(PIVOT_LEFT, len(rows) - PIVOT_RIGHT):
        left = rows[i - PIVOT_LEFT:i]
        right = rows[i + 1:i + 1 + PIVOT_RIGHT]
        high = rows[i]["high"]
        low = rows[i]["low"]
        if all(high > item["high"] for item in left + right):
            highs.append((i, high))
        if all(low < item["low"] for item in left + right):
            lows.append((i, low))
    return highs, lows


def _atr(rows):
    ranges = []
    previous_close = None
    for row in rows[-(ATR_PERIOD + 1):]:
        tr = row["high"] - row["low"]
        if previous_close is not None:
            tr = max(tr, abs(row["high"] - previous_close), abs(row["low"] - previous_close))
        ranges.append(tr)
        previous_close = row["close"]
    return sum(ranges[-ATR_PERIOD:]) / min(len(ranges), ATR_PERIOD)


def evaluate_structure_breakout(candles, *, spread_price):
    """Return BUY/SELL/WAIT from HH-HL or LH-LL plus a confirmed swing break."""
    rows = _validate(candles)
    spread = _finite(spread_price, "spread_price")
    if spread < 0:
        raise ValueError("spread_price must be non-negative.")
    atr = _atr(rows)
    if atr <= 0:
        raise ValueError("ATR must be positive.")
    cost_ratio = spread / atr
    highs, lows = _confirmed_pivots(rows)
    if len(highs) < 2 or len(lows) < 2:
        structure = "UNCONFIRMED"
        signal = "WAIT"
        broken_level = None
        extension = None
        reason = "Not enough confirmed swing highs and lows."
    else:
        hh = highs[-1][1] > highs[-2][1]
        hl = lows[-1][1] > lows[-2][1]
        lh = highs[-1][1] < highs[-2][1]
        ll = lows[-1][1] < lows[-2][1]
        structure = "BULLISH" if hh and hl else "BEARISH" if lh and ll else "RANGE"
        close = rows[-1]["close"]
        if structure == "BULLISH":
            broken_level = highs[-1][1]
            extension = (close - broken_level) / atr
            signal = "BUY" if close > broken_level and 0 <= extension <= MAX_BREAKOUT_EXTENSION_ATR else "WAIT"
        elif structure == "BEARISH":
            broken_level = lows[-1][1]
            extension = (broken_level - close) / atr
            signal = "SELL" if close < broken_level and 0 <= extension <= MAX_BREAKOUT_EXTENSION_ATR else "WAIT"
        else:
            broken_level, extension, signal = None, None, "WAIT"
        if cost_ratio > MAX_SPREAD_TO_ATR:
            signal = "WAIT"
            reason = "Spread consumes too much of ATR."
        elif signal == "BUY":
            reason = "Higher swing high and higher swing low; completed close broke the latest confirmed swing high."
        elif signal == "SELL":
            reason = "Lower swing high and lower swing low; completed close broke the latest confirmed swing low."
        elif structure == "RANGE":
            reason = "Swing sequence is mixed; no directional structure edge."
        else:
            reason = "No fresh confirmed structure break within the extension limit."

    return {
        "strategy_version": VERSION,
        "signal": signal,
        "structure": structure,
        "confirmed_swing_highs": [{"index": i, "price": p} for i, p in highs[-2:]],
        "confirmed_swing_lows": [{"index": i, "price": p} for i, p in lows[-2:]],
        "break_level": broken_level,
        "break_extension_atr": round(extension, 4) if extension is not None else None,
        "atr": round(atr, 8),
        "spread_to_atr": round(cost_ratio, 6),
        "cost_filter_passed": cost_ratio <= MAX_SPREAD_TO_ATR,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "reason": reason,
    }
