"""Validated OHLC features for the Forex Signal Engine.

Only completed, time-ordered candles are accepted. This module is pure research
logic: it reads data and computes indicators but never places orders.
"""

from math import isfinite


EMA_FAST_PERIOD = 50
EMA_SLOW_PERIOD = 200
RSI_PERIOD = 14
ATR_PERIOD = 14
STRUCTURE_WINDOW = 20


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be numeric.")
    value = float(value)
    if not isfinite(value):
        raise ValueError(f"{label} must be finite.")
    return value


def validate_candles(candles, *, min_candles=EMA_SLOW_PERIOD):
    """Validate completed OHLC candles in strictly increasing timestamp order."""
    if not isinstance(candles, (list, tuple)) or len(candles) < min_candles:
        raise ValueError(f"At least {min_candles} completed candles are required.")

    clean = []
    previous_timestamp = None
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise ValueError(f"Candle {index} must be a mapping.")
        if candle.get("complete") is not True:
            raise ValueError(f"Candle {index} is incomplete.")
        timestamp = _number(candle.get("timestamp"), f"candle {index} timestamp")
        if timestamp <= 0 or (previous_timestamp is not None and timestamp <= previous_timestamp):
            raise ValueError("Candle timestamps must be positive and strictly increasing.")
        previous_timestamp = timestamp

        row = {"timestamp": timestamp}
        for field in ("open", "high", "low", "close"):
            value = _number(candle.get(field), f"candle {index} {field}")
            if value <= 0:
                raise ValueError(f"Candle {index} {field} must be positive.")
            row[field] = value
        if row["high"] < max(row["open"], row["close"], row["low"]):
            raise ValueError(f"Candle {index} has an invalid high.")
        if row["low"] > min(row["open"], row["close"], row["high"]):
            raise ValueError(f"Candle {index} has an invalid low.")
        clean.append(row)
    return clean


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _rsi(values, period=RSI_PERIOD):
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        average_gain = ((period - 1) * average_gain + gain) / period
        average_loss = ((period - 1) * average_loss + loss) / period
    if average_loss == 0:
        return 100.0 if average_gain > 0 else 50.0
    relative_strength = average_gain / average_loss
    return 100.0 - (100.0 / (1.0 + relative_strength))


def _atr(candles, period=ATR_PERIOD):
    true_ranges = []
    previous_close = None
    for candle in candles:
        high, low, close = candle["high"], candle["low"], candle["close"]
        if previous_close is None:
            true_range = high - low
        else:
            true_range = max(
                high - low,
                abs(high - previous_close),
                abs(low - previous_close),
            )
        true_ranges.append(true_range)
        previous_close = close
    value = sum(true_ranges[:period]) / period
    for true_range in true_ranges[period:]:
        value = ((period - 1) * value + true_range) / period
    return value


def _market_structure(candles, window=STRUCTURE_WINDOW):
    previous = candles[-2 * window:-window]
    recent = candles[-window:]
    previous_high = max(row["high"] for row in previous)
    previous_low = min(row["low"] for row in previous)
    recent_high = max(row["high"] for row in recent)
    recent_low = min(row["low"] for row in recent)

    if recent_high > previous_high and recent_low > previous_low:
        direction = "BULLISH"
    elif recent_high < previous_high and recent_low < previous_low:
        direction = "BEARISH"
    else:
        direction = "RANGE"
    return {
        "direction": direction,
        "previous_high": previous_high,
        "previous_low": previous_low,
        "recent_high": recent_high,
        "recent_low": recent_low,
    }


def calculate_features(candles):
    """Return EMA50/200, RSI14, ATR14 and recent structure from completed bars."""
    rows = validate_candles(candles)
    closes = [row["close"] for row in rows]
    last_close = closes[-1]
    atr = _atr(rows)
    return {
        "last_timestamp": rows[-1]["timestamp"],
        "last_close": last_close,
        "ema50": _ema(closes, EMA_FAST_PERIOD),
        "ema200": _ema(closes, EMA_SLOW_PERIOD),
        "rsi14": _rsi(closes),
        "atr14": atr,
        "atr_pct": (atr / last_close) * 100.0,
        "market_structure": _market_structure(rows),
        "completed_candles": len(rows),
        "feature_version": "ohlc-features-0.1",
    }
