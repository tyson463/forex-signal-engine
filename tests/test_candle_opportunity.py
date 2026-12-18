import pytest

from candle_opportunity import evaluate_candle_opportunity


def inputs():
    return {
        "candle": {
            "timestamp": 1_000,
            "open": 1.1000,
            "high": 1.1020,
            "low": 1.0998,
            "close": 1.1018,
            "complete": True,
        },
        "atr": 0.0020,
        "bid": 1.1017,
        "ask": 1.1018,
        "bid_timestamp": 1_059,
        "ask_timestamp": 1_059,
        "now_timestamp": 1_060,
        "pip_size": 0.0001,
    }


def test_one_strong_completed_candle_can_signal_without_multi_candle_confirmation():
    result = evaluate_candle_opportunity(**inputs())
    assert result["signal"] == "BUY"
    assert result["entry_reference"] == 1.1018
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_strong_bearish_candle_signals_sell_at_bid():
    values = inputs()
    values["candle"].update({"open": 1.1018, "high": 1.1020, "low": 1.0998, "close": 1.1000})
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "SELL"
    assert result["entry_reference"] == values["bid"]


def test_incomplete_or_still_forming_candle_is_rejected():
    values = inputs()
    values["candle"]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        evaluate_candle_opportunity(**values)

    values = inputs()
    values["now_timestamp"] = 1_050
    with pytest.raises(ValueError, match="not closed"):
        evaluate_candle_opportunity(**values)


def test_wide_spread_blocks_a_candle_signal():
    values = inputs()
    values.update({"bid": 1.1010, "ask": 1.1018})
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "WAIT"
    assert "Spread" in result["reason"]


def test_weak_and_overextended_candles_are_not_chased():
    values = inputs()
    values["candle"].update({"open": 1.1000, "high": 1.1020, "low": 1.0998, "close": 1.1008})
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "WAIT"

    values = inputs()
    values["candle"].update({"open": 1.1000, "high": 1.1060, "low": 1.0998, "close": 1.1058})
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "WAIT"
    assert "overextended" in result["reason"]


def test_stale_quote_and_stale_candle_do_not_signal():
    values = inputs()
    values["ask_timestamp"] = 1_000
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "WAIT"
    assert "stale" in result["reason"]

    values = inputs()
    values["now_timestamp"] = 1_200
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "WAIT"
    assert "stale" in result["reason"]


def test_invalid_quote_or_candle_prices_are_rejected():
    values = inputs()
    values["ask"] = 1.1010
    values["bid"] = 1.1012
    with pytest.raises(ValueError, match="Ask"):
        evaluate_candle_opportunity(**values)
