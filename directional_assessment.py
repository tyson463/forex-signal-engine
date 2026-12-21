"""Independent, research-only directional assessment for completed M1 candles.

This is an evidence layer, not an execution gate. It scores trend, structure,
short momentum and impulse exhaustion without changing the production signal.
"""
from __future__ import annotations

from math import isfinite


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    value = sum(values[:period]) / period
    for item in values[period:]:
        value = alpha * item + (1.0 - alpha) * value
    return value


def _atr(rows, period=14):
    ranges = []
    previous = None
    for row in rows[-(period + 1):]:
        high, low, close = (float(row[k]) for k in ("high", "low", "close"))
        ranges.append(max(high - low, abs(high - previous), abs(low - previous))
                      if previous is not None else high - low)
        previous = close
    return sum(ranges[-period:]) / period


def assess_direction(candles):
    """Return a transparent BUY/SELL/NEUTRAL evidence score from closed bars.

    At least 60 chronological completed candles are required. No future bars,
    broker orders, risk settings, or external data are accessed.
    """
    if not isinstance(candles, (list, tuple)) or len(candles) < 60:
        return {
            "preferred_side": "NEUTRAL", "score": 0,
            "status": "INSUFFICIENT_HISTORY", "research_only": True,
        }

    rows = []
    previous_stamp = None
    for row in candles:
        if not isinstance(row, dict) or row.get("complete") is not True:
            raise ValueError("Only completed candle dictionaries are accepted.")
        values = {}
        for key in ("timestamp", "open", "high", "low", "close"):
            value = row.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
                raise ValueError(f"Invalid candle {key}.")
            values[key] = float(value)
        if values["timestamp"] <= 0 or (previous_stamp is not None and values["timestamp"] <= previous_stamp):
            raise ValueError("Candle timestamps must be strictly increasing.")
        if (min(values[k] for k in ("open", "high", "low", "close")) <= 0
                or values["high"] < max(values["open"], values["close"], values["low"])
                or values["low"] > min(values["open"], values["close"], values["high"])):
            raise ValueError("Invalid candle OHLC values.")
        previous_stamp = values["timestamp"]
        rows.append(values)

    closes = [row["close"] for row in rows]
    atr = _atr(rows)
    if atr <= 0:
        return {
            "preferred_side": "NEUTRAL", "score": 0,
            "status": "NO_VOLATILITY", "research_only": True,
        }

    ema_fast, ema_slow = _ema(closes, 20), _ema(closes, 50)
    ema_component = max(-1.0, min(1.0, (ema_fast - ema_slow) / atr)) * 35.0

    prior, recent = rows[-40:-20], rows[-20:]
    prior_high = max(row["high"] for row in prior)
    prior_low = min(row["low"] for row in prior)
    recent_high = max(row["high"] for row in recent)
    recent_low = min(row["low"] for row in recent)
    if recent_high > prior_high and recent_low > prior_low:
        structure_component = 25.0
        structure = "BULLISH"
    elif recent_high < prior_high and recent_low < prior_low:
        structure_component = -25.0
        structure = "BEARISH"
    else:
        structure_component = 0.0
        structure = "RANGE_OR_MIXED"

    momentum_component = max(-1.0, min(1.0, (closes[-1] - closes[-6]) / atr)) * 20.0
    changes = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
    gains = sum(max(x, 0.0) for x in changes) / 14.0
    losses = sum(max(-x, 0.0) for x in changes) / 14.0
    rsi = 100.0 if losses == 0 and gains > 0 else (
        50.0 if losses == 0 else 100.0 - 100.0 / (1.0 + gains / losses)
    )
    rsi_component = 10.0 if rsi >= 55.0 else (-10.0 if rsi <= 45.0 else 0.0)

    last = rows[-1]
    candle_range = last["high"] - last["low"]
    close_location = ((last["close"] - last["low"]) / candle_range) if candle_range > 0 else 0.5
    range_to_atr = candle_range / atr
    exhaustion = (
        (last["close"] > last["open"] and close_location >= 0.90 and range_to_atr >= 1.50)
        or (last["close"] < last["open"] and close_location <= 0.10 and range_to_atr >= 1.50)
    )
    exhaustion_side = "BUY" if last["close"] > last["open"] else (
        "SELL" if last["close"] < last["open"] else "NEUTRAL"
    )
    exhaustion_penalty = 20.0 if exhaustion else 0.0
    raw_score = ema_component + structure_component + momentum_component + rsi_component
    # Exhaustion is a warning against chasing the just-completed impulse, not
    # an automatic reversal instruction.
    score = raw_score - (exhaustion_penalty if exhaustion_side == "BUY" else 0.0)
    score = score + (exhaustion_penalty if exhaustion_side == "SELL" else 0.0)
    score = max(-100.0, min(100.0, score))
    preferred = "BUY" if score >= 25.0 else ("SELL" if score <= -25.0 else "NEUTRAL")
    return {
        "preferred_side": preferred,
        "score": round(score, 2),
        "status": "ASSESSED",
        "components": {
            "ema_trend": round(ema_component, 2),
            "market_structure": round(structure_component, 2),
            "short_momentum": round(momentum_component, 2),
            "rsi_momentum": round(rsi_component, 2),
            "impulse_exhaustion_penalty": exhaustion_penalty,
        },
        "ema20": round(ema_fast, 8),
        "ema50": round(ema_slow, 8),
        "rsi14": round(rsi, 2),
        "atr": round(atr, 8),
        "structure": structure,
        "exhaustion_warning": exhaustion,
        "exhaustion_side": exhaustion_side,
        "research_only": True,
        "execution_enabled": False,
    }
