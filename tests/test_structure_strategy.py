import pytest

from structure_strategy import evaluate_structure_breakout


def candles_from_closes(closes, *, final_high=None, final_low=None):
    rows = []
    for i, close in enumerate(closes):
        rows.append({
            "timestamp": 1_700_000_000 + i * 900,
            "open": close - 0.00005,
            "high": close + 0.00015,
            "low": close - 0.00015,
            "close": close,
            "complete": True,
        })
    if final_high is not None:
        rows[-1]["high"] = final_high
    if final_low is not None:
        rows[-1]["low"] = final_low
    return rows


def oscillating_uptrend():
    closes = []
    for i in range(60):
        closes.append(1.0 + i * 0.0001 + (0.0008 if i % 8 in (3, 4) else 0.0))
    rows = candles_from_closes(closes)
    # Make the last completed close a modest break above the latest confirmed high.
    prior_high = max(row["high"] for row in rows[-8:-2])
    rows[-1]["open"] = prior_high + 0.00002
    rows[-1]["close"] = prior_high + 0.00010
    rows[-1]["high"] = prior_high + 0.00015
    rows[-1]["low"] = prior_high - 0.00005
    return rows


def test_structure_breakout_is_research_only_and_does_not_need_candle_pattern():
    result = evaluate_structure_breakout(oscillating_uptrend(), spread_price=0.00001)
    assert result["structure"] in {"BULLISH", "RANGE", "BEARISH"}
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_spread_filter_blocks_signal():
    rows = oscillating_uptrend()
    result = evaluate_structure_breakout(rows, spread_price=0.01)
    assert result["signal"] == "WAIT"
    assert result["cost_filter_passed"] is False


def test_incomplete_candles_are_rejected():
    rows = oscillating_uptrend()
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        evaluate_structure_breakout(rows, spread_price=0.00001)


def test_non_monotonic_timestamps_are_rejected():
    rows = oscillating_uptrend()
    rows[-1]["timestamp"] = rows[-2]["timestamp"]
    with pytest.raises(ValueError, match="strictly increasing"):
        evaluate_structure_breakout(rows, spread_price=0.00001)


def test_insufficient_history_is_rejected():
    with pytest.raises(ValueError, match="At least 40"):
        evaluate_structure_breakout(oscillating_uptrend()[:39], spread_price=0.00001)


def test_invalid_ohlc_is_rejected():
    rows = oscillating_uptrend()
    rows[-1]["high"] = rows[-1]["low"] - 0.1
    with pytest.raises(ValueError, match="invalid high"):
        evaluate_structure_breakout(rows, spread_price=0.00001)
