"""Structure-confirmed candle impulse strategy (research only).

Separates directional structure alignment from executable/cost eligibility.
This module never submits orders.
"""
from candle_opportunity import calculate_atr, evaluate_candle_opportunity

VERSION = "candle-plus-structure-0.2"
LEFT = 2
RIGHT = 2


def _structure(candles):
    highs, lows = [], []
    for i in range(LEFT, len(candles) - RIGHT):
        row = candles[i]
        neighbors = list(range(i - LEFT, i)) + list(range(i + 1, i + RIGHT + 1))
        if all(row["high"] > candles[j]["high"] for j in neighbors):
            highs.append((i, float(row["high"])))
        if all(row["low"] < candles[j]["low"] for j in neighbors):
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
    executable_signal = candle_result.get("signal", "WAIT")
    directional_signal = candle_result.get("pre_cost_signal", executable_signal)
    wanted_structure = {
        "BUY": "BULLISH",
        "SELL": "BEARISH",
    }.get(directional_signal)
    directional_aligned = wanted_structure is not None and structure == wanted_structure
    execution_aligned = (
        executable_signal in {"BUY", "SELL"}
        and structure == {"BUY": "BULLISH", "SELL": "BEARISH"}[executable_signal]
    )

    # A cost-blocked impulse may align directionally, but must never become executable.
    hybrid_signal = executable_signal if execution_aligned else "WAIT"
    cost_blocked = candle_result.get("cost_status") == "BLOCKED"
    if directional_signal not in {"BUY", "SELL"}:
        reason = candle_result.get("reason", "No directional candle impulse was detected.")
    elif structure == "UNCONFIRMED":
        reason = "Directional candle found, but there are not enough confirmed swing points."
    elif structure == "RANGE":
        reason = "Directional candle found, but market structure is mixed/ranging."
    elif not directional_aligned:
        reason = "Directional candle conflicts with confirmed swing structure."
    elif cost_blocked:
        reason = "Candle direction agrees with market structure, but broker spread cost blocks execution."
    elif execution_aligned:
        reason = "Completed candle impulse agrees with confirmed market structure and cost filters passed."
    else:
        reason = candle_result.get("reason", "Execution eligibility was not established.")

    return {
        "strategy_version": VERSION,
        "signal": hybrid_signal,
        "candle_only_signal": executable_signal,
        "pre_cost_signal": directional_signal,
        "pre_cost_structure_aligned": directional_aligned,
        "structure": structure,
        # structure_aligned means directional alignment, before transaction-cost gating.
        "structure_aligned": directional_aligned,
        "directional_structure_aligned": directional_aligned,
        "execution_structure_aligned": execution_aligned,
        "cost_status": candle_result.get("cost_status", "NOT_APPLICABLE"),
        "candle_decision": candle_result,
        "confirmed_swing_highs": [{"index": i, "price": p} for i, p in highs[-2:]],
        "confirmed_swing_lows": [{"index": i, "price": p} for i, p in lows[-2:]],
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "reason": reason,
    }
