import pytest

from candle_structure_confirmation import evaluate_candle_with_structure


def sample_candles(count=60):
    rows = []
    for i in range(count):
        # Stair-step HH/HL sequence with small pullbacks to create confirmed pivots.
        base = 1.0 + (i // 6) * 0.001
        phase = i % 6
        close = base + (0.0003 if phase in (2, 3) else 0.0)
        rows.append({
            "timestamp": 1_800_000_000 + i * 60,
            "open": close - 0.00005,
            "high": close + 0.00012,
            "low": close - 0.00012,
            "close": close,
            "complete": True,
        })
    # Ensure last candle is a strong bullish impulse, completed and near its high.
    prior = rows[-2]["close"]
    rows[-1].update({
        "open": prior,
        "low": prior - 0.0001,
        "close": prior + 0.0008,
        "high": prior + 0.0009,
    })
    return rows


def test_hybrid_always_remains_research_only():
    rows = sample_candles()
    result = evaluate_candle_with_structure(
        candles=rows, bid=rows[-1]["close"], ask=rows[-1]["close"] + 0.00001,
        bid_timestamp=rows[-1]["timestamp"] + 60,
        ask_timestamp=rows[-1]["timestamp"] + 60,
        now_timestamp=rows[-1]["timestamp"] + 61, pip_size=0.0001,
    )
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["signal"] in {"BUY", "SELL", "WAIT"}
    assert "candle_only_signal" in result


def test_incomplete_latest_candle_is_rejected():
    rows = sample_candles()
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        evaluate_candle_with_structure(
            candles=rows, bid=1.1, ask=1.10001,
            bid_timestamp=rows[-1]["timestamp"] + 60,
            ask_timestamp=rows[-1]["timestamp"] + 60,
            now_timestamp=rows[-1]["timestamp"] + 61, pip_size=0.0001,
        )


def test_insufficient_structure_history_is_rejected():
    rows = sample_candles()[:39]
    with pytest.raises(ValueError, match="At least 40"):
        evaluate_candle_with_structure(
            candles=rows, bid=1.1, ask=1.10001,
            bid_timestamp=rows[-1]["timestamp"] + 60,
            ask_timestamp=rows[-1]["timestamp"] + 60,
            now_timestamp=rows[-1]["timestamp"] + 61, pip_size=0.0001,
        )
