"""Single-completed-candle momentum opportunity detector.

Research-only: this module never submits orders and is deliberately separate
from the production MTF candidate path until its edge is validated.
"""
from __future__ import annotations

from math import isfinite


STRATEGY_VERSION = "single-candle-direction-consensus-0.2"


def _finite_positive(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be numeric.")
    value = float(value)
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be finite and positive.")
    return value


def evaluate_candle_opportunity(
    *,
    candle,
    atr,
    bid,
    ask,
    bid_timestamp,
    ask_timestamp,
    now_timestamp,
    pip_size,
    candle_period_seconds=60,
    max_candle_age_seconds=90,
    max_quote_age_seconds=10,
    max_spread_pips=2.0,
    max_spread_to_atr=0.10,
    min_body_ratio=0.60,
    min_range_to_atr=0.55,
    max_range_to_atr=2.0,
    min_close_location=0.80,
):
    """Evaluate one closed candle plus a fresh executable quote.

    A single candle can produce BUY/SELL, but only when it has directional body
    strength, closes near its extreme, has tradable volatility, and transaction
    costs are bounded. The output is a research signal, never an order.
    """
    if not isinstance(candle, dict) or candle.get("complete") is not True:
        raise ValueError("A fully completed candle is required.")
    if isinstance(candle_period_seconds, bool) or not isinstance(candle_period_seconds, int) or candle_period_seconds <= 0:
        raise ValueError("Candle period must be a positive integer.")
    if not 0 < min_body_ratio <= 1 or not 0.5 <= min_close_location <= 1:
        raise ValueError("Candle strength thresholds are invalid.")
    if not 0 < min_range_to_atr <= max_range_to_atr:
        raise ValueError("Candle volatility thresholds are invalid.")

    open_price = _finite_positive(candle.get("open"), "candle open")
    high = _finite_positive(candle.get("high"), "candle high")
    low = _finite_positive(candle.get("low"), "candle low")
    close = _finite_positive(candle.get("close"), "candle close")
    stamp = _finite_positive(candle.get("timestamp"), "candle timestamp")
    atr_value = _finite_positive(atr, "ATR")
    bid_value = _finite_positive(bid, "bid")
    ask_value = _finite_positive(ask, "ask")
    bid_stamp = _finite_positive(bid_timestamp, "bid timestamp")
    ask_stamp = _finite_positive(ask_timestamp, "ask timestamp")
    now = _finite_positive(now_timestamp, "current timestamp")
    pip = _finite_positive(pip_size, "pip size")

    if high < max(open_price, close, low) or low > min(open_price, close, high):
        raise ValueError("Candle OHLC values are inconsistent.")
    if ask_value < bid_value:
        raise ValueError("Ask cannot be below bid.")
    if now < stamp + candle_period_seconds:
        raise ValueError("Candle has not closed yet.")

    candle_age = now - (stamp + candle_period_seconds)
    bid_age = now - bid_stamp
    ask_age = now - ask_stamp
    if candle_age > max_candle_age_seconds or candle_age < 0:
        return _wait("Completed candle is stale.", candle_age_seconds=candle_age)
    if min(bid_age, ask_age) < 0 or max(bid_age, ask_age) > max_quote_age_seconds:
        return _wait(
            "Bid/ask quote is stale or timestamped in the future.",
            bid_age_seconds=round(bid_age, 3),
            ask_age_seconds=round(ask_age, 3),
        )

    candle_range = high - low
    if candle_range <= 0:
        return _wait("Zero-range candle has no directional impulse.")
    body_ratio = abs(close - open_price) / candle_range
    close_location = (close - low) / candle_range
    range_to_atr = candle_range / atr_value
    spread = ask_value - bid_value
    spread_pips = spread / pip
    spread_to_atr = spread / atr_value

    raw_direction = "BUY" if close > open_price else "SELL" if close < open_price else "NONE"
    common = {
        "strategy_version": STRATEGY_VERSION,
        # Preserve the direction hypothesis before quality gates. This is
        # diagnostic only: it must never be interpreted as an executable signal.
        "raw_direction_hypothesis": raw_direction,
        "rejection_stage": None,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "candle_timestamp": stamp,
        "candle_age_seconds": round(candle_age, 3),
        "body_ratio": round(body_ratio, 4),
        "close_location": round(close_location, 4),
        "range_to_atr": round(range_to_atr, 4),
        "spread_pips": round(spread_pips, 4),
        "spread_to_atr": round(spread_to_atr, 5),
        "atr_price": round(atr_value, 8),
        "atr_pips": round(atr_value / pip, 3),
        "spread_price": round(spread, 8),
        "bid_age_seconds": round(bid_age, 3),
        "ask_age_seconds": round(ask_age, 3),
    }

    if range_to_atr < min_range_to_atr:
        return {**common, "signal": "WAIT", "pre_cost_signal": "WAIT", "rejection_stage": "VOLATILITY_FLOOR", "reason": "Candle impulse is too small relative to ATR."}
    if range_to_atr > max_range_to_atr:
        return {**common, "signal": "WAIT", "pre_cost_signal": "WAIT", "rejection_stage": "VOLATILITY_CEILING", "reason": "Candle is overextended; avoid chasing the move."}
    if body_ratio < min_body_ratio:
        return {**common, "signal": "WAIT", "pre_cost_signal": "WAIT", "rejection_stage": "BODY_STRENGTH", "reason": "Candle body is too weak relative to its range."}

    if close > open_price and close_location >= min_close_location:
        side, entry = "BUY", ask_value
        reason = "Completed bullish impulse candle closed near its high."
    elif close < open_price and close_location <= (1.0 - min_close_location):
        side, entry = "SELL", bid_value
        reason = "Completed bearish impulse candle closed near its low."
    else:
        return {**common, "signal": "WAIT", "pre_cost_signal": "WAIT", "rejection_stage": "CLOSE_LOCATION", "reason": "Candle direction did not finish near its directional extreme."}

    # FX M1 spread is assessed in broker pips, not as a fraction of M1 ATR.
    # ATR-normalised spread collapses on quiet one-minute bars and can reject
    # otherwise tradable setups. Keep the ratio diagnostic-only; the absolute
    # broker spread cap remains a hard execution filter.
    if spread_pips > max_spread_pips:
        return {
            **common,
            "signal": "WAIT",
            "pre_cost_signal": side,
            "cost_status": "BLOCKED",
            "rejection_stage": "SPREAD_COST",
            "reason": "Directional candle found, but Spread exceeds the permitted broker pip cost.",
        }

    return {
        **common,
        "signal": side,
        "pre_cost_signal": side,
        "cost_status": "PASSED",
        "rejection_stage": None,
        "entry_reference": entry,
        "reason": reason + " Quote and cost filters passed.",
    }


def _wait(reason, **extra):
    return {
        "strategy_version": STRATEGY_VERSION,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "signal": "WAIT",
        "reason": reason,
        **extra,
    }



def calculate_atr(candles, *, period=14):
    """Calculate simple ATR from completed candles only, without look-ahead.

    Requires period + 1 chronological candles because true range uses the
    previous candle close. Returns None when there is insufficient history.
    """
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("ATR period must be a positive integer.")
    if not isinstance(candles, (list, tuple)):
        raise ValueError("candles must be a list or tuple.")
    if len(candles) < period + 1:
        return None

    rows = candles[-(period + 1):]
    previous_timestamp = None
    true_ranges = []
    previous_close = None
    for row in rows:
        if not isinstance(row, dict) or row.get("complete") is not True:
            raise ValueError("ATR requires completed candle dictionaries.")
        timestamp = _finite_positive(row.get("timestamp"), "candle timestamp")
        high = _finite_positive(row.get("high"), "candle high")
        low = _finite_positive(row.get("low"), "candle low")
        close = _finite_positive(row.get("close"), "candle close")
        open_price = _finite_positive(row.get("open"), "candle open")
        if high < max(open_price, close, low) or low > min(open_price, close, high):
            raise ValueError("Candle OHLC values are inconsistent.")
        if previous_timestamp is not None and timestamp <= previous_timestamp:
            raise ValueError("Candles must be in strictly increasing timestamp order.")
        if previous_close is not None:
            true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
        previous_timestamp = timestamp
        previous_close = close

    return sum(true_ranges) / len(true_ranges)
