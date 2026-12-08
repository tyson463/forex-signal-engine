import pytest

from strategy import analyse_closes


def rising_series():
    values = [1.0]
    changes = (0.0015, 0.0015, -0.002)
    for i in range(59):
        values.append(values[-1] + changes[i % len(changes)])
    return values


def falling_series():
    values = [1.2]
    changes = (-0.0015, -0.0015, 0.002)
    for i in range(59):
        values.append(values[-1] + changes[i % len(changes)])
    return values


def test_rising_trend_produces_explainable_buy_signal():
    result = analyse_closes(rising_series())
    assert result["signal"] == "BUY"
    assert result["ema_fast"] > result["ema_slow"]
    assert result["validated_for_live_use"] is False


def test_falling_trend_produces_explainable_sell_signal():
    result = analyse_closes(falling_series())
    assert result["signal"] == "SELL"
    assert result["ema_fast"] < result["ema_slow"]


def test_insufficient_history_is_rejected():
    with pytest.raises(ValueError):
        analyse_closes([1.0] * 50)


def test_non_finite_prices_are_rejected():
    with pytest.raises(ValueError):
        analyse_closes([1.0] * 59 + [float("nan")])


def test_flat_market_waits():
    result = analyse_closes([1.1] * 60)
    assert result["signal"] == "WAIT"
