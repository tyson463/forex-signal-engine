"""Transparent baseline strategy for research; emits signals, never orders.

Version 0.1 uses EMA(20/50) trend alignment and RSI(14) momentum bands.
It is an unvalidated hypothesis, not a profitable strategy claim.
"""

from math import isfinite


STRATEGY_VERSION = "baseline-0.1"


def _validate_closes(closes):
    if not isinstance(closes, (list, tuple)) or len(closes) < 51:
        raise ValueError("At least 51 closing prices are required.")
    values = []
    for value in closes:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Closing prices must be numeric.")
        value = float(value)
        if not isfinite(value) or value <= 0:
            raise ValueError("Closing prices must be finite and positive.")
        values.append(value)
    return values


def _ema(values, period):
    alpha = 2.0 / (period + 1)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1 - alpha) * result
    return result


def _rsi(values, period=14):
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    recent = changes[-period:]
    gains = sum(max(change, 0.0) for change in recent) / period
    losses = sum(max(-change, 0.0) for change in recent) / period
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    relative_strength = gains / losses
    return 100.0 - (100.0 / (1.0 + relative_strength))


def analyse_closes(closes):
    """Return an explainable BUY/SELL/WAIT research signal."""
    values = _validate_closes(closes)
    fast = _ema(values, 20)
    slow = _ema(values, 50)
    momentum = _rsi(values, 14)

    if fast > slow and 50.0 < momentum < 70.0:
        signal = "BUY"
        reason = "EMA20 above EMA50 with positive, non-extreme RSI momentum."
    elif fast < slow and 30.0 < momentum < 50.0:
        signal = "SELL"
        reason = "EMA20 below EMA50 with negative, non-extreme RSI momentum."
    else:
        signal = "WAIT"
        reason = "Trend and momentum are not aligned inside the strategy bands."

    return {
        "strategy_version": STRATEGY_VERSION,
        "signal": signal,
        "ema_fast": round(fast, 8),
        "ema_slow": round(slow, 8),
        "rsi_14": round(momentum, 4),
        "reason": reason,
        "validated_for_live_use": False,
    }
