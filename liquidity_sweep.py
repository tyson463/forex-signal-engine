"""Research-only liquidity sweep and rejection detector.

Detects a completed candle that trades beyond a prior range extreme and then
closes back inside that range. It does not predict a guaranteed reversal and
is not connected to order execution.
"""
from __future__ import annotations

from math import isfinite


def detect_liquidity_sweep(
    candles,
    *,
    atr,
    lookback=20,
    min_sweep_atr=0.05,
    min_reclaim_atr=0.03,
    min_wick_ratio=0.35,
):
    """Classify a completed-bar sweep/reclaim against the preceding range.

    The final candle is tested against the *previous* lookback bars only.
    All inputs must be chronological and completed; no future bars are used.
    """
    if not isinstance(candles, (list, tuple)):
        raise ValueError("candles must be a list or tuple.")
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 5:
        raise ValueError("lookback must be an integer of at least five.")
    for name, value in (
        ("atr", atr),
        ("min_sweep_atr", min_sweep_atr),
        ("min_reclaim_atr", min_reclaim_atr),
        ("min_wick_ratio", min_wick_ratio),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"{name} must be finite and numeric.")
    atr = float(atr)
    if atr <= 0 or min_sweep_atr < 0 or min_reclaim_atr < 0 or not 0 < min_wick_ratio <= 1:
        raise ValueError("ATR and sweep thresholds are invalid.")
    if len(candles) < lookback + 1:
        return _wait("INSUFFICIENT_HISTORY", candles_required=lookback + 1)

    rows = []
    previous_timestamp = None
    for candle in candles:
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise ValueError("Only completed candle dictionaries are accepted.")
        row = {}
        for key in ("timestamp", "open", "high", "low", "close"):
            value = candle.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
                raise ValueError(f"Invalid candle {key}.")
            row[key] = float(value)
        if row["timestamp"] <= 0 or (previous_timestamp is not None and row["timestamp"] <= previous_timestamp):
            raise ValueError("Candle timestamps must be strictly increasing.")
        if (min(row["open"], row["high"], row["low"], row["close"]) <= 0
                or row["high"] < max(row["open"], row["close"], row["low"])
                or row["low"] > min(row["open"], row["close"], row["high"])):
            raise ValueError("Invalid candle OHLC values.")
        previous_timestamp = row["timestamp"]
        rows.append(row)

    prior = rows[-(lookback + 1):-1]
    current = rows[-1]
    prior_high = max(row["high"] for row in prior)
    prior_low = min(row["low"] for row in prior)
    candle_range = current["high"] - current["low"]
    if candle_range <= 0:
        return _wait("ZERO_RANGE_CANDLE", prior_high=prior_high, prior_low=prior_low)

    lower_wick = min(current["open"], current["close"]) - current["low"]
    upper_wick = current["high"] - max(current["open"], current["close"])
    lower_wick_ratio = max(0.0, lower_wick) / candle_range
    upper_wick_ratio = max(0.0, upper_wick) / candle_range
    close_location = (current["close"] - current["low"]) / candle_range

    swept_low = current["low"] <= prior_low - min_sweep_atr * atr
    swept_high = current["high"] >= prior_high + min_sweep_atr * atr
    base = {
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "candle_timestamp": int(current["timestamp"]),
        "prior_high": prior_high,
        "prior_low": prior_low,
        "atr": atr,
        "range_to_atr": round(candle_range / atr, 4),
        "close_location": round(close_location, 4),
        "lower_wick_ratio": round(lower_wick_ratio, 4),
        "upper_wick_ratio": round(upper_wick_ratio, 4),
        "swept_high": swept_high,
        "swept_low": swept_low,
    }

    if swept_high and swept_low:
        return {**base, "signal": "WAIT", "setup": "AMBIGUOUS",
                "reason": "Both sides of the prior range were swept in one candle."}

    if swept_low:
        reclaim = (current["close"] - prior_low) / atr
        if (current["close"] > prior_low and reclaim >= min_reclaim_atr
                and lower_wick_ratio >= min_wick_ratio and close_location >= 0.60):
            return {**base, "signal": "BUY", "setup": "BULLISH_SWEEP_RECLAIM",
                    "sweep_atr": round((prior_low - current["low"]) / atr, 4),
                    "reclaim_atr": round(reclaim, 4),
                    "reason": "Price swept the prior low, reclaimed the range and closed with lower-wick rejection."}
        return {**base, "signal": "WAIT", "setup": "LOW_SWEEP_NOT_CONFIRMED",
                "reclaim_atr": round(reclaim, 4),
                "reason": "Low sweep lacked a sufficiently strong close back inside the prior range."}

    if swept_high:
        reclaim = (prior_high - current["close"]) / atr
        if (current["close"] < prior_high and reclaim >= min_reclaim_atr
                and upper_wick_ratio >= min_wick_ratio and close_location <= 0.40):
            return {**base, "signal": "SELL", "setup": "BEARISH_SWEEP_RECLAIM",
                    "sweep_atr": round((current["high"] - prior_high) / atr, 4),
                    "reclaim_atr": round(reclaim, 4),
                    "reason": "Price swept the prior high, fell back inside the range and closed with upper-wick rejection."}
        return {**base, "signal": "WAIT", "setup": "HIGH_SWEEP_NOT_CONFIRMED",
                "reclaim_atr": round(reclaim, 4),
                "reason": "High sweep lacked a sufficiently strong close back inside the prior range."}

    return {**base, "signal": "WAIT", "setup": "NO_SWEEP",
            "reason": "No prior range extreme was swept by the required ATR buffer."}


def _wait(reason, **extra):
    return {
        "signal": "WAIT",
        "setup": reason,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        **extra,
    }
