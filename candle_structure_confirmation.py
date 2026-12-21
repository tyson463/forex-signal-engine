"""Structure-confirmed candle impulse strategy (research only).

Keeps the original candle-only result visible for benchmarking, then emits a
separate hybrid signal only when the impulse agrees with confirmed HH/HL or
LH/LL swing structure. No order sizing or execution occurs here.
"""
from math import isfinite

from candle_opportunity import calculate_atr, evaluate_candle_opportunity

VERSION = "candle-plus-structure-0.1"
LEFT = 2
RIGHT = 2


def _structure(candles):
    highs, lows = [], []
    # Only pivots with both left and right confirmation bars are eligible.
    for i in range(LEFT, len(candles) - RIGHT):
        row = candles[i]
        if all(row["high"] > candles[j]["high"] for j in list(range(i-LEFT, i)) + list(range(i+1, i+RIGHT+1))):
            highs.append((i, float(row["high"])))
        if all(row["low"] < candles[j]["low"] for j in list(range(i-LEFT, i)) + list(range(i+1, i+RIGHT+1))):
            lows.append((i, float(row["low"])))
    if len(highs) < 2 or len(lows) < 2:
        return "UNCONFIRMED", highs, lows
    higher_high = highs[-1][1] > highs[-2][1]
    higher_low = lows[-1][1] > lows[-2][1]
    lower_high = highs[-1][1] < highs[-2][1]
    lower_low = lows[-1][1] < lows[-2][1]
    if higher_high and higher_low:
        return "BULLISH", highs, lows
    if lower_high and lower_low:
        return "BEARISH", highs, lows
    return "RANGE", highs, lows


def evaluate_candle_with_structure(
    *, candles, bid, ask, bid_timestamp, ask_timestamp, now_timestamp,
    pip_size, candle_period_seconds=60, max_candle_age_seconds=90,
    max_quote_age_seconds=10, max_spread_pips=2.0, max_spread_to_atr=0.10,
    min_body_ratio=0.60, min_range_to_atr=0.55, max_range_to_atr=2.0,
    min_close_location=0.80,
):
    if not isinstance(candles, (list, tuple)) or len(candles) < 40:
        raise ValueError("At least 40 completed candles are required.")
    current = candles[-1]
    if not isinstance(current, dict) or current.get("complete") is not True:
        raise ValueError("Latest candle must be completed.")
    structure, highs, lows = _structure(candles)
    atr = calculate_atr(candles, period=14)
    if atr is None or atr <= 0:
        raise ValueError("At least 15 valid candles are required for ATR.")
    candle_result = evaluate_candle_opportunity(
        candle=current, atr=atr, bid=bid, ask=ask,
        bid_timestamp=bid_timestamp, ask_timestamp=ask_timestamp,
        now_timestamp=now_timestamp, pip_size=pip_size,
        candle_period_seconds=candle_period_seconds,
        max_candle_age_seconds=max_candle_age_seconds,
        max_quote_age_seconds=max_quote_age_seconds,
        max_spread_pips=max_spread_pips,
        max_spread_to_atr=max_spread_to_atr,
        min_body_ratio=min_body_ratio,
        min_range_to_atr=min_range_to_atr,
        max_range_to_atr=max_range_to_atr,
        min_close_location=min_close_location,
    )
    raw_signal = candle_result.get("signal", "WAIT")
    pre_cost_signal = candle_result.get("pre_cost_signal", raw_signal)
    wanted = "BULLISH" if raw_signal == "BUY" else "BEARISH" if raw_signal == "SELL" else None
    aligned = wanted is not None and structure == wanted
    pre_cost_wanted = "BULLISH" if pre_cost_signal == "BUY" else "BEARISH" if pre_cost_signal == "SELL" else None
    pre_cost_aligned = pre_cost_wanted is not None and structure == pre_cost_wanted
    hybrid_signal = raw_signal if aligned else "WAIT"
    if raw_signal not in {"BUY", "SELL"}:
        reason = "Candle impulse filter did not produce an executable-quality directional signal."
    elif structure == "UNCONFIRMED":
        reason = "Not enough confirmed swing points to validate market structure."
    elif structure == "RANGE":
        reason = "Market structure is mixed/ranging; candle impulse is not confirmed."
    elif not aligned:
        reason = "Candle impulse conflicts with confirmed swing structure."
    else:
        reason = "Completed candle impulse agrees with confirmed market structure."

    return {
        "strategy_version": VERSION,
        "signal": hybrid_signal,
        "candle_only_signal": raw_signal,
        "pre_cost_signal": pre_cost_signal,
        "pre_cost_structure_aligned": pre_cost_aligned,
        "structure": structure,
        "structure_aligned": aligned,
        "candle_decision": candle_result,
        "confirmed_swing_highs": [{"index": i, "price": p} for i, p in highs[-2:]],
        "confirmed_swing_lows": [{"index": i, "price": p} for i, p in lows[-2:]],
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "reason": reason,
    }
