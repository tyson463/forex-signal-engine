import pytest

from liquidity_sweep import detect_liquidity_sweep


def _range():
    rows = []
    for i in range(20):
        rows.append({
            "timestamp": 1_800_000_000 + i * 60,
            "open": 1.1000, "high": 1.1010,
            "low": 1.0990, "close": 1.1000,
            "complete": True,
        })
    return rows


def test_detects_bullish_sweep_and_reclaim_of_prior_low():
    rows = _range()
    rows.append({
        "timestamp": 1_800_001_200,
        "open": 1.0992, "high": 1.1002,
        "low": 1.0985, "close": 1.1000,
        "complete": True,
    })
    result = detect_liquidity_sweep(rows, atr=0.001)
    assert result["signal"] == "BUY"
    assert result["setup"] == "BULLISH_SWEEP_RECLAIM"
    assert result["swept_low"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_detects_bearish_sweep_and_rejection_of_prior_high():
    rows = _range()
    rows.append({
        "timestamp": 1_800_001_200,
        "open": 1.1008, "high": 1.1015,
        "low": 1.0998, "close": 1.1000,
        "complete": True,
    })
    result = detect_liquidity_sweep(rows, atr=0.001)
    assert result["signal"] == "SELL"
    assert result["setup"] == "BEARISH_SWEEP_RECLAIM"
    assert result["swept_high"] is True


def test_sweep_without_reclaim_is_not_a_reversal_signal():
    rows = _range()
    rows.append({
        "timestamp": 1_800_001_200,
        "open": 1.0992, "high": 1.0998,
        "low": 1.0985, "close": 1.0990,
        "complete": True,
    })
    result = detect_liquidity_sweep(rows, atr=0.001)
    assert result["signal"] == "WAIT"
    assert result["setup"] == "LOW_SWEEP_NOT_CONFIRMED"


def test_both_sides_swept_is_marked_ambiguous():
    rows = _range()
    rows.append({
        "timestamp": 1_800_001_200,
        "open": 1.1000, "high": 1.1020,
        "low": 1.0980, "close": 1.1000,
        "complete": True,
    })
    result = detect_liquidity_sweep(rows, atr=0.001)
    assert result["signal"] == "WAIT"
    assert result["setup"] == "AMBIGUOUS"


def test_insufficient_history_waits_without_execution():
    result = detect_liquidity_sweep(_range()[:10], atr=0.001)
    assert result["signal"] == "WAIT"
    assert result["setup"] == "INSUFFICIENT_HISTORY"
    assert result["execution_enabled"] is False


def test_rejects_incomplete_and_out_of_order_candles():
    rows = _range()
    rows.append({
        "timestamp": 1_800_001_200,
        "open": 1.0992, "high": 1.1002,
        "low": 1.0985, "close": 1.1000,
        "complete": True,
    })
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        detect_liquidity_sweep(rows, atr=0.001)
    rows[-1]["complete"] = True
    rows[-1]["timestamp"] = rows[-2]["timestamp"]
    with pytest.raises(ValueError, match="increasing"):
        detect_liquidity_sweep(rows, atr=0.001)
