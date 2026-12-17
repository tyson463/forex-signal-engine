"""Independent, explainable strategy research signals.

These signals are diagnostics only: they do not size, approve, or submit orders.
They deliberately reject setups when estimated spread consumes too much ATR.
"""
from math import isfinite


STRATEGY_LAB_VERSION = "strategy-lab-0.2"
MAX_SPREAD_TO_ATR = 0.20
MAX_TREND_EXTENSION_ATR = 1.5
MAX_BREAKOUT_EXTENSION_ATR = 0.5


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number.")
    return float(value)


def evaluate_strategy_set(features_by_timeframe, *, spread_price):
    """Evaluate trend, breakout and range hypotheses from completed-bar features."""
    if not isinstance(features_by_timeframe, dict):
        raise ValueError("features_by_timeframe must be a mapping.")
    if any(frame not in features_by_timeframe for frame in ("H4", "H1", "M15")):
        raise ValueError("H4, H1 and M15 features are required.")
    h4, h1, m15 = (features_by_timeframe[key] for key in ("H4", "H1", "M15"))
    if not all(isinstance(row, dict) for row in (h4, h1, m15)):
        raise ValueError("Each timeframe must contain a feature mapping.")

    spread = _finite(spread_price, "spread_price")
    atr = _finite(m15.get("atr14"), "M15 atr14")
    if spread < 0 or atr <= 0:
        raise ValueError("Spread must be non-negative and M15 ATR must be positive.")
    cost_ratio = spread / atr
    cost_ok = cost_ratio <= MAX_SPREAD_TO_ATR

    def trend(row):
        fast = _finite(row.get("ema50"), "ema50")
        slow = _finite(row.get("ema200"), "ema200")
        return "BUY" if fast > slow else "SELL" if fast < slow else "WAIT"

    h4_dir, h1_dir, m15_dir = trend(h4), trend(h1), trend(m15)
    rsi = _finite(m15.get("rsi14"), "M15 rsi14")
    structure = m15.get("market_structure")
    if not isinstance(structure, dict):
        raise ValueError("M15 market structure is required.")
    structure_dir = structure.get("direction")

    results = {}
    aligned = h4_dir == h1_dir and h4_dir in {"BUY", "SELL"}
    momentum_ok = (50 < rsi < 70) if h4_dir == "BUY" else (30 < rsi < 50)
    wanted_structure = "BULLISH" if h4_dir == "BUY" else "BEARISH"
    close = _finite(m15.get("last_close"), "M15 last_close")
    m15_ema50 = _finite(m15.get("ema50"), "M15 ema50")
    trend_extension_atr = abs(close - m15_ema50) / atr
    # Permit a shallow pullback through EMA50; reject only a deep move
    # against the trend or an overextended close. This avoids treating a
    # controlled retest as a trend failure.
    pullback_tolerance = 0.25 * atr
    trend_not_extended = (
        close >= m15_ema50 - pullback_tolerance
        if h4_dir == "BUY"
        else close <= m15_ema50 + pullback_tolerance
    ) and trend_extension_atr <= MAX_TREND_EXTENSION_ATR
    structure_confirmed = structure_dir == wanted_structure
    # Match the MTF score's confirmation rule: with aligned H4/H1/M15 trends,
    # either directional momentum OR directional structure supplies the
    # additional 5 points needed to reach the 70-point candidate threshold.
    # Requiring both here would silently veto valid MTF candidates.
    confirmation_ok = momentum_ok or structure_confirmed
    trend_signal = h4_dir if (
        aligned and m15_dir == h4_dir and confirmation_ok
        and cost_ok and trend_not_extended
    ) else "WAIT"
    results["trend_continuation"] = {
        "signal": trend_signal,
        "reason": "Aligned H4/H1/M15 trend with RSI or structure confirmation; costs and pullback/extension limits pass."
        if trend_signal != "WAIT" else "One or more trend-continuation gates failed.",
        "checks": {
            "h4_h1_aligned": aligned,
            "m15_aligned": m15_dir == h4_dir,
            "rsi_in_directional_band": momentum_ok,
            "structure_confirmed": structure_confirmed,
            "momentum_or_structure_confirmed": confirmation_ok,
            "spread_cost_passed": cost_ok,
            "not_overextended": trend_not_extended,
            "rsi": rsi,
            "spread_to_atr": round(cost_ratio, 6),
            "extension_atr": round(trend_extension_atr, 4),
        },
    }

    previous_high = _finite(structure.get("previous_high"), "previous_high")
    previous_low = _finite(structure.get("previous_low"), "previous_low")
    close = _finite(m15.get("last_close"), "last_close")
    breakout_extension_atr = (
        (close - previous_high) / atr if close > previous_high
        else (previous_low - close) / atr if close < previous_low else float("inf")
    )
    breakout_signal = "BUY" if (
        close > previous_high and h4_dir == h1_dir == "BUY"
        and breakout_extension_atr <= MAX_BREAKOUT_EXTENSION_ATR
    ) else (
        "SELL" if close < previous_low and h4_dir == h1_dir == "SELL"
        and breakout_extension_atr <= MAX_BREAKOUT_EXTENSION_ATR else "WAIT"
    )
    if not cost_ok:
        breakout_signal = "WAIT"
    results["breakout"] = {
        "signal": breakout_signal,
        "reason": "Completed M15 close broke prior structure in the H4/H1 direction."
        if breakout_signal != "WAIT" else "No fresh aligned breakout within the extension limit, or costs too high.",
        "checks": {
            "h4_h1_aligned_buy": h4_dir == h1_dir == "BUY",
            "h4_h1_aligned_sell": h4_dir == h1_dir == "SELL",
            "close_above_previous_high": close > previous_high,
            "close_below_previous_low": close < previous_low,
            "extension_within_limit": breakout_extension_atr <= MAX_BREAKOUT_EXTENSION_ATR,
            "spread_cost_passed": cost_ok,
            "extension_atr": round(breakout_extension_atr, 4) if isfinite(breakout_extension_atr) else None,
        },
    }

    near_low = close <= previous_low + 0.20 * atr
    near_high = close >= previous_high - 0.20 * atr
    range_signal = "BUY" if structure_dir == "RANGE" and rsi <= 35 and near_low else (
        "SELL" if structure_dir == "RANGE" and rsi >= 65 and near_high else "WAIT"
    )
    if not cost_ok:
        range_signal = "WAIT"
    results["range_reversion"] = {
        "signal": range_signal,
        "reason": "Range structure, stretched RSI and price near range boundary."
        if range_signal != "WAIT" else "Range boundary/reversal conditions or cost filter not met.",
        "checks": {
            "range_structure": structure_dir == "RANGE",
            "rsi_oversold": rsi <= 35,
            "rsi_overbought": rsi >= 65,
            "price_near_low": near_low,
            "price_near_high": near_high,
            "spread_cost_passed": cost_ok,
        },
    }

    active = [name for name, item in results.items() if item["signal"] in {"BUY", "SELL"}]
    directions = {results[name]["signal"] for name in active}
    # Multiple strategies agreeing is stronger confirmation, not ambiguity.
    # Only conflicting directions (or no active strategy) should produce WAIT.
    selected = next(iter(directions)) if len(directions) == 1 and active else "WAIT"
    return {
        "strategy_lab_version": STRATEGY_LAB_VERSION,
        "signals": results,
        "selected_signal": selected,
        "active_strategies": active,
        "spread_to_atr": round(cost_ratio, 6),
        "cost_filter_passed": cost_ok,
        "research_only": True,
        "orders_submitted": False,
        "execution_enabled": False,
    }
