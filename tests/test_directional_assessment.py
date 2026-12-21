from directional_assessment import assess_direction
import pytest


def candles_from_closes(closes, *, last_spike=False):
    rows = []
    for i, close in enumerate(closes):
        open_price = closes[i - 1] if i else close
        high = max(open_price, close) + 0.0002
        low = min(open_price, close) - 0.0002
        rows.append({
            "timestamp": 1_700_000_000 + i * 60,
            "open": open_price, "high": high, "low": low,
            "close": close, "complete": True,
        })
    if last_spike:
        rows[-1].update({
            "open": closes[-2], "high": closes[-1] + 0.00001,
            "low": closes[-2] - 0.001, "close": closes[-1],
        })
    return rows


def test_insufficient_history_is_neutral_and_non_executable():
    result = assess_direction(candles_from_closes([1.1 + i * 0.00001 for i in range(20)]))
    assert result["preferred_side"] == "NEUTRAL"
    assert result["status"] == "INSUFFICIENT_HISTORY"
    assert result["research_only"] is True


def test_persistent_uptrend_produces_bullish_evidence():
    rows = candles_from_closes([1.1 + i * 0.0001 for i in range(100)])
    result = assess_direction(rows)
    assert result["preferred_side"] == "BUY"
    assert result["components"]["ema_trend"] > 0
    assert result["components"]["market_structure"] == 25.0
    assert result["execution_enabled"] is False


def test_persistent_downtrend_produces_bearish_evidence():
    rows = candles_from_closes([1.11 - i * 0.0001 for i in range(100)])
    result = assess_direction(rows)
    assert result["preferred_side"] == "SELL"
    assert result["components"]["ema_trend"] < 0
    assert result["components"]["market_structure"] == -25.0


def test_exhausted_impulse_is_flagged_not_automatically_reversed():
    rows = candles_from_closes([1.1 + i * 0.00001 for i in range(100)], last_spike=True)
    result = assess_direction(rows)
    assert result["exhaustion_warning"] is True
    assert result["exhaustion_side"] == "BUY"
    assert result["components"]["impulse_exhaustion_penalty"] == 20.0


def test_rejects_incomplete_or_out_of_order_candles():
    rows = candles_from_closes([1.1 + i * 0.00001 for i in range(100)])
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        assess_direction(rows)
    rows[-1]["complete"] = True
    rows[-1]["timestamp"] = rows[-2]["timestamp"]
    with pytest.raises(ValueError, match="increasing"):
        assess_direction(rows)
