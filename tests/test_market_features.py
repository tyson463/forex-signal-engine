import pytest

from market_features import calculate_features, validate_candles


def make_candles(count=240):
    rows = []
    for index in range(count):
        close = 1.0 + index * 0.0002
        rows.append({
            "timestamp": 1_700_000_000 + index * 900,
            "open": close - 0.00005,
            "high": close + 0.00015,
            "low": close - 0.00015,
            "close": close,
            "complete": True,
        })
    return rows


def test_features_include_locked_v1_indicators_and_structure():
    result = calculate_features(make_candles())
    assert result["ema50"] > result["ema200"]
    assert result["rsi14"] > 50
    assert result["atr14"] > 0
    assert result["atr_pct"] > 0
    assert result["market_structure"]["direction"] in {"BULLISH", "BEARISH", "RANGE"}
    assert result["completed_candles"] == 240


def test_incomplete_candle_is_rejected():
    rows = make_candles()
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="incomplete"):
        validate_candles(rows)


def test_non_monotonic_timestamps_are_rejected():
    rows = make_candles()
    rows[-1]["timestamp"] = rows[-2]["timestamp"]
    with pytest.raises(ValueError, match="strictly increasing"):
        validate_candles(rows)


def test_invalid_ohlc_geometry_is_rejected():
    rows = make_candles()
    rows[-1]["high"] = rows[-1]["low"] - 0.1
    with pytest.raises(ValueError, match="invalid high"):
        validate_candles(rows)


def test_insufficient_history_is_rejected():
    with pytest.raises(ValueError, match="At least"):
        calculate_features(make_candles(199))
