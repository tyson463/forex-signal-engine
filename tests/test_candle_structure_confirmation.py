import pytest

import candle_structure_confirmation as structure_module
from candle_structure_confirmation import evaluate_candle_with_structure


def sample_candles(count=60):
    rows = []
    for i in range(count):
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
    prior = rows[-2]["close"]
    rows[-1].update({
        "open": prior,
        "low": prior - 0.0001,
        "close": prior + 0.0008,
        "high": prior + 0.0009,
    })
    return rows


def call(rows):
    return evaluate_candle_with_structure(
        candles=rows, bid=rows[-1]["close"], ask=rows[-1]["close"] + 0.00001,
        bid_timestamp=rows[-1]["timestamp"] + 60,
        ask_timestamp=rows[-1]["timestamp"] + 60,
        now_timestamp=rows[-1]["timestamp"] + 61, pip_size=0.0001,
    )


def test_hybrid_always_remains_research_only():
    result = call(sample_candles())
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["signal"] in {"BUY", "SELL", "WAIT"}
    assert "candle_only_signal" in result


def test_incomplete_latest_candle_is_rejected():
    rows = sample_candles()
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        call(rows)


def test_insufficient_structure_history_is_rejected():
    with pytest.raises(ValueError, match="At least 40"):
        call(sample_candles()[:39])


def test_cost_blocked_direction_can_align_without_becoming_executable(monkeypatch):
    rows = sample_candles()
    monkeypatch.setattr(
        structure_module, "_structure",
        lambda candles: ("BEARISH", [(1, 1.2), (2, 1.1)], [(1, 1.0), (2, 0.9)]),
    )
    monkeypatch.setattr(
        structure_module, "evaluate_candle_opportunity",
        lambda **kwargs: {
            "signal": "WAIT",
            "pre_cost_signal": "SELL",
            "cost_status": "BLOCKED",
            "reason": "spread blocked",
        },
    )
    result = call(rows)
    assert result["structure"] == "BEARISH"
    assert result["pre_cost_structure_aligned"] is True
    assert result["structure_aligned"] is True
    assert result["directional_structure_aligned"] is True
    assert result["execution_structure_aligned"] is False
    assert result["signal"] == "WAIT"
    assert result["reason"] == (
        "Candle direction agrees with market structure, but broker spread cost blocks execution."
    )
    assert result["orders_submitted"] is False
