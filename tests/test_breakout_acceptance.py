import pytest

from breakout_acceptance import detect_breakout_acceptance


def _range():
    return [{
        "timestamp": 1_800_000_000 + i * 60,
        "open": 1.1000, "high": 1.1010,
        "low": 1.0990, "close": 1.1000,
        "complete": True,
    } for i in range(20)]


def test_bullish_breakout_requires_retest_and_hold():
    rows = _range()
    rows.extend([
        {"timestamp": 1_800_001_200, "open": 1.1008, "high": 1.1020,
         "low": 1.1007, "close": 1.1018, "complete": True},
        {"timestamp": 1_800_001_260, "open": 1.1017, "high": 1.1021,
         "low": 1.1009, "close": 1.1015, "complete": True},
    ])
    result = detect_breakout_acceptance(rows, atr=0.001)
    assert result["signal"] == "BUY"
    assert result["setup"] == "BULLISH_BREAKOUT_ACCEPTED"
    assert result["execution_enabled"] is False


def test_bearish_breakout_requires_retest_and_hold():
    rows = _range()
    rows.extend([
        {"timestamp": 1_800_001_200, "open": 1.0992, "high": 1.0993,
         "low": 1.0980, "close": 1.0982, "complete": True},
        {"timestamp": 1_800_001_260, "open": 1.0983, "high": 1.0991,
         "low": 1.0979, "close": 1.0985, "complete": True},
    ])
    result = detect_breakout_acceptance(rows, atr=0.001)
    assert result["signal"] == "SELL"
    assert result["setup"] == "BEARISH_BREAKOUT_ACCEPTED"


def test_failed_breakout_returns_wait():
    rows = _range()
    rows.extend([
        {"timestamp": 1_800_001_200, "open": 1.1008, "high": 1.1020,
         "low": 1.1007, "close": 1.1018, "complete": True},
        {"timestamp": 1_800_001_260, "open": 1.1010, "high": 1.1012,
         "low": 1.0995, "close": 1.0998, "complete": True},
    ])
    result = detect_breakout_acceptance(rows, atr=0.001)
    assert result["signal"] == "WAIT"
    assert result["setup"] == "FAILED_BULLISH_BREAKOUT"


def test_no_breakout_returns_wait():
    result = detect_breakout_acceptance(_range() + [
        {"timestamp": 1_800_001_200, "open": 1.1000, "high": 1.1008,
         "low": 1.0992, "close": 1.1002, "complete": True},
        {"timestamp": 1_800_001_260, "open": 1.1002, "high": 1.1007,
         "low": 1.0995, "close": 1.1001, "complete": True},
    ], atr=0.001)
    assert result["signal"] == "WAIT"
    assert result["setup"] == "NO_CONFIRMED_BREAKOUT"


def test_rejects_incomplete_and_out_of_order_bars():
    rows = _range() + [
        {"timestamp": 1_800_001_200, "open": 1.1008, "high": 1.1020,
         "low": 1.1007, "close": 1.1018, "complete": True},
        {"timestamp": 1_800_001_260, "open": 1.1017, "high": 1.1021,
         "low": 1.1009, "close": 1.1015, "complete": True},
    ]
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        detect_breakout_acceptance(rows, atr=0.001)
    rows[-1]["complete"] = True
    rows[-1]["timestamp"] = rows[-2]["timestamp"]
    with pytest.raises(ValueError, match="increasing"):
        detect_breakout_acceptance(rows, atr=0.001)
