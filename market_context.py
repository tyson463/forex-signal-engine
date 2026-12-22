"""Research-only volatility, trend-quality and multi-timeframe context.

This module describes completed-candle market conditions. It does not generate
BUY/SELL orders, size trades, or alter the production execution pipeline.
Thresholds are initial hypotheses and require out-of-sample calibration.
"""
from __future__ import annotations

from math import isfinite
from statistics import median


def _validated_rows(candles, *, minimum, label):
    if not isinstance(candles, (list, tuple)) or len(candles) < minimum:
        raise ValueError(f"{label} requires at least {minimum} completed candles.")
    rows = []
    previous = None
    for candle in candles:
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise ValueError(f"{label} accepts completed candles only.")
        row = {}
        for key in ("timestamp", "open", "high", "low", "close"):
            value = candle.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
                raise ValueError(f"{label} contains an invalid {key}.")
            row[key] = float(value)
        if row["timestamp"] <= 0 or (previous is not None and row["timestamp"] <= previous):
            raise ValueError(f"{label} timestamps must be strictly increasing.")
        if (min(row["open"], row["high"], row["low"], row["close"]) <= 0
                or row["high"] < max(row["open"], row["close"], row["low"])
                or row["low"] > min(row["open"], row["close"], row["high"])):
            raise ValueError(f"{label} contains invalid OHLC values.")
        previous = row["timestamp"]
        rows.append(row)
    return rows


def _true_ranges(rows):
    values = []
    previous_close = None
    for row in rows:
        high, low = row["high"], row["low"]
        values.append(
            max(high - low, abs(high - previous_close), abs(low - previous_close))
            if previous_close is not None else high - low
        )
        previous_close = row["close"]
    return values


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _trend_snapshot(rows):
    closes = [row["close"] for row in rows]
    fast, slow = _ema(closes, 20), _ema(closes, 50)
    changes = [abs(closes[i] - closes[i - 1]) for i in range(len(closes) - 20, len(closes))]
    path = sum(changes)
    efficiency = abs(closes[-1] - closes[-21]) / path if path > 0 else 0.0
    if efficiency >= 0.35 and fast > slow:
        direction, state = "UP", "TRENDING"
    elif efficiency >= 0.35 and fast < slow:
        direction, state = "DOWN", "TRENDING"
    elif efficiency <= 0.20:
        direction, state = "NEUTRAL", "RANGE"
    else:
        direction, state = "NEUTRAL", "TRANSITION"
    return {
        "state": state,
        "direction": direction,
        "ema20": round(fast, 8),
        "ema50": round(slow, 8),
        "efficiency_ratio20": round(efficiency, 4),
    }


def assess_market_context(
    candles,
    *,
    higher_timeframe_candles=None,
    atr_period=14,
    volatility_lookback=40,
):
    """Describe volatility, trend quality, impulse exhaustion and HTF alignment.

    Both series must be chronological, completed bars. The higher-timeframe
    series must contain only bars already closed at the decision timestamp.
    """
    if isinstance(atr_period, bool) or not isinstance(atr_period, int) or atr_period < 5:
        raise ValueError("atr_period must be an integer of at least five.")
    if (isinstance(volatility_lookback, bool) or not isinstance(volatility_lookback, int)
            or volatility_lookback < 10):
        raise ValueError("volatility_lookback must be an integer of at least ten.")
    minimum = 50 + atr_period + volatility_lookback
    rows = _validated_rows(candles, minimum=minimum, label="lower timeframe")
    ranges = _true_ranges(rows)
    rolling_atrs = [
        sum(ranges[end - atr_period:end]) / atr_period
        for end in range(atr_period, len(ranges) + 1)
    ]
    current_atr = rolling_atrs[-1]
    baseline = median(rolling_atrs[-(volatility_lookback + 1):-1])
    if current_atr <= 0 or baseline <= 0:
        raise ValueError("ATR history must contain positive volatility.")
    volatility_ratio = current_atr / baseline
    if volatility_ratio <= 0.75:
        volatility_state = "COMPRESSION"
    elif volatility_ratio >= 1.35:
        volatility_state = "EXPANSION"
    else:
        volatility_state = "NORMAL"

    trend = _trend_snapshot(rows)
    last = rows[-1]
    candle_range = last["high"] - last["low"]
    range_to_atr = candle_range / current_atr if current_atr else 0.0
    close_location = (last["close"] - last["low"]) / candle_range if candle_range > 0 else 0.5
    bullish_impulse = last["close"] > last["open"] and close_location >= 0.90
    bearish_impulse = last["close"] < last["open"] and close_location <= 0.10
    extended_impulse = range_to_atr >= 1.50 and (bullish_impulse or bearish_impulse)
    exhaustion = {
        "warning": extended_impulse,
        "side": "BUY" if bullish_impulse else ("SELL" if bearish_impulse else "NEUTRAL"),
        "range_to_atr": round(range_to_atr, 4),
        "close_location": round(close_location, 4),
    }

    higher = None
    alignment = "NOT_AVAILABLE"
    if higher_timeframe_candles is not None:
        higher_rows = _validated_rows(
            higher_timeframe_candles, minimum=50, label="higher timeframe"
        )
        higher = _trend_snapshot(higher_rows)
        if trend["direction"] in {"UP", "DOWN"} and higher["direction"] == trend["direction"]:
            alignment = "ALIGNED"
        elif trend["direction"] in {"UP", "DOWN"} and higher["direction"] in {"UP", "DOWN"}:
            alignment = "OPPOSED"
        else:
            alignment = "MIXED_OR_UNCLEAR"

    return {
        "status": "ASSESSED",
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "candle_timestamp": int(last["timestamp"]),
        "volatility": {
            "state": volatility_state,
            "atr": round(current_atr, 8),
            "baseline_atr": round(baseline, 8),
            "atr_vs_baseline": round(volatility_ratio, 4),
            "hypothesis_thresholds": {"compression_max": 0.75, "expansion_min": 1.35},
        },
        "trend": trend,
        "higher_timeframe": higher,
        "timeframe_alignment": alignment,
        "impulse_exhaustion": exhaustion,
        "interpretation": {
            "continuation_context": (
                "POTENTIALLY_FAVOURABLE"
                if trend["state"] == "TRENDING" and alignment in {"ALIGNED", "NOT_AVAILABLE"}
                and not exhaustion["warning"] else "UNPROVEN_OR_MIXED"
            ),
            "breakout_context": (
                "VOLATILITY_EXPANDING" if volatility_state == "EXPANSION"
                else "VOLATILITY_COMPRESSED" if volatility_state == "COMPRESSION"
                else "NO_CLEAR_VOLATILITY_TRANSITION"
            ),
        },
    }
