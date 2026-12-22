"""Research-only breakout acceptance and retest detector.

A breakout is treated as accepted only when a completed breakout candle closes
outside a prior range and the next completed candle retests the boundary and
holds beyond it. This is evidence classification, not an order signal.
"""
from __future__ import annotations

from math import isfinite


def detect_breakout_acceptance(
    candles,
    *,
    atr,
    lookback=20,
    breakout_buffer_atr=0.05,
    retest_tolerance_atr=0.10,
):
    if not isinstance(candles, (list, tuple)):
        raise ValueError("candles must be a list or tuple.")
    if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 10:
        raise ValueError("lookback must be an integer of at least ten.")
    for name, value in (
        ("atr", atr),
        ("breakout_buffer_atr", breakout_buffer_atr),
        ("retest_tolerance_atr", retest_tolerance_atr),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"{name} must be finite and numeric.")
    atr = float(atr)
    if atr <= 0 or breakout_buffer_atr < 0 or retest_tolerance_atr < 0:
        raise ValueError("ATR and breakout thresholds must be non-negative, with positive ATR.")
    required = lookback + 2
    if len(candles) < required:
        return _wait("INSUFFICIENT_HISTORY", candles_required=required)

    rows = []
    previous_stamp = None
    for candle in candles:
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise ValueError("Only completed candles are accepted.")
        row = {}
        for key in ("timestamp", "open", "high", "low", "close"):
            value = candle.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
                raise ValueError(f"Invalid candle {key}.")
            row[key] = float(value)
        if row["timestamp"] <= 0 or (previous_stamp is not None and row["timestamp"] <= previous_stamp):
            raise ValueError("Candle timestamps must be strictly increasing.")
        if (min(row["open"], row["high"], row["low"], row["close"]) <= 0
                or row["high"] < max(row["open"], row["close"], row["low"])
                or row["low"] > min(row["open"], row["close"], row["high"])):
            raise ValueError("Invalid candle OHLC values.")
        previous_stamp = row["timestamp"]
        rows.append(row)

    prior = rows[-required:-2]
    breakout, retest = rows[-2], rows[-1]
    ceiling = max(row["high"] for row in prior)
    floor = min(row["low"] for row in prior)
    buffer = breakout_buffer_atr * atr
    tolerance = retest_tolerance_atr * atr
    up_break = breakout["close"] > ceiling + buffer
    down_break = breakout["close"] < floor - buffer
    base = {
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "breakout_timestamp": int(breakout["timestamp"]),
        "confirmation_timestamp": int(retest["timestamp"]),
        "prior_high": ceiling,
        "prior_low": floor,
        "atr": atr,
        "breakout_buffer_atr": breakout_buffer_atr,
        "retest_tolerance_atr": retest_tolerance_atr,
    }

    if up_break and down_break:
        return {**base, "signal": "WAIT", "setup": "AMBIGUOUS_BREAKOUT",
                "reason": "The prior range boundaries overlap or data is inconsistent."}
    if up_break:
        if retest["close"] < ceiling - tolerance:
            return {**base, "signal": "WAIT", "setup": "FAILED_BULLISH_BREAKOUT",
                    "reason": "The follow-up candle closed back below the broken range ceiling."}
        touched = retest["low"] <= ceiling + tolerance
        held = retest["close"] > ceiling
        if touched and held:
            return {**base, "signal": "BUY", "setup": "BULLISH_BREAKOUT_ACCEPTED",
                    "retest_depth_atr": round((ceiling - retest["low"]) / atr, 4),
                    "reason": "The follow-up candle retested the broken ceiling and closed back above it."}
        return {**base, "signal": "WAIT", "setup": "BULLISH_BREAKOUT_UNCONFIRMED",
                "reason": "The breakout has not yet shown a completed retest-and-hold."}
    if down_break:
        if retest["close"] > floor + tolerance:
            return {**base, "signal": "WAIT", "setup": "FAILED_BEARISH_BREAKOUT",
                    "reason": "The follow-up candle closed back above the broken range floor."}
        touched = retest["high"] >= floor - tolerance
        held = retest["close"] < floor
        if touched and held:
            return {**base, "signal": "SELL", "setup": "BEARISH_BREAKOUT_ACCEPTED",
                    "retest_depth_atr": round((retest["high"] - floor) / atr, 4),
                    "reason": "The follow-up candle retested the broken floor and closed back below it."}
        return {**base, "signal": "WAIT", "setup": "BEARISH_BREAKOUT_UNCONFIRMED",
                "reason": "The breakout has not yet shown a completed retest-and-hold."}
    return {**base, "signal": "WAIT", "setup": "NO_CONFIRMED_BREAKOUT",
            "reason": "No completed candle closed beyond the prior range by the required ATR buffer."}


def _wait(reason, **extra):
    return {
        "signal": "WAIT",
        "setup": reason,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        **extra,
    }
