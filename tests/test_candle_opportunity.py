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



def test_atr_uses_only_completed_chronological_candles():
    from candle_opportunity import calculate_atr

    candles = [
        {"timestamp": i * 60 + 60, "open": 1.0, "high": 1.2,
         "low": 0.9, "close": 1.1, "complete": True}
        for i in range(15)
    ]
    assert calculate_atr(candles, period=14) == pytest.approx(0.3)


def test_atr_rejects_incomplete_or_unsorted_candles():
    from candle_opportunity import calculate_atr

    candles = [
        {"timestamp": i * 60 + 60, "open": 1.0, "high": 1.2,
         "low": 0.9, "close": 1.1, "complete": True}
        for i in range(15)
    ]
    assert calculate_atr(candles[:10], period=14) is None

    candles[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        calculate_atr(candles, period=14)

    candles[-1]["complete"] = True
    candles[-1]["timestamp"] = candles[-2]["timestamp"]
    with pytest.raises(ValueError, match="increasing"):
        calculate_atr(candles, period=14)


def test_fx_m1_spread_to_atr_is_diagnostic_when_pip_cost_is_acceptable():
    values = inputs()
    # High relative spread on a quiet M1 candle must not veto an acceptable
    # absolute FX spread; the ratio remains visible for later analysis.
    values.update({"bid": 1.10162, "ask": 1.1018, "atr": 0.001636363636})
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "BUY"
    assert result["spread_to_atr"] == pytest.approx(0.11)
    assert result["atr_pips"] == pytest.approx(16.364, abs=0.001)
    assert result["spread_pips"] == pytest.approx(1.8)
    assert result["spread_price"] == pytest.approx(0.00018)


def test_expensive_spread_preserves_pre_cost_direction_but_blocks_signal():
    values = inputs()
    values.update({"bid": 1.1010, "ask": 1.1018})
    result = evaluate_candle_opportunity(**values)
    assert result["pre_cost_signal"] == "BUY"
    assert result["signal"] == "WAIT"
    assert result["cost_status"] == "BLOCKED"
    assert result["orders_submitted"] is False
    assert result["execution_enabled"] is False



def test_rejected_candle_preserves_raw_direction_and_exact_rejection_stage():
    values = inputs()
    # Same bullish hypothesis, but too small relative to ATR.
    values["atr"] = 0.01
    result = evaluate_candle_opportunity(**values)
    assert result["signal"] == "WAIT"
    assert result["pre_cost_signal"] == "WAIT"
    assert result["raw_direction_hypothesis"] == "BUY"
    assert result["rejection_stage"] == "VOLATILITY_FLOOR"
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_body_and_spread_rejections_are_distinguishable_without_promoting_signals():
    values = inputs()
    values["candle"].update({"open": 1.1000, "high": 1.1020, "low": 1.0998, "close": 1.1008})
    weak = evaluate_candle_opportunity(**values)
    assert weak["raw_direction_hypothesis"] == "BUY"
    assert weak["rejection_stage"] == "BODY_STRENGTH"
    assert weak["signal"] == "WAIT"

    values = inputs()
    values.update({"bid": 1.1010, "ask": 1.1018})
    expensive = evaluate_candle_opportunity(**values)
    assert expensive["raw_direction_hypothesis"] == "BUY"
    assert expensive["rejection_stage"] == "SPREAD_COST"
    assert expensive["pre_cost_signal"] == "BUY"
    assert expensive["signal"] == "WAIT"
    assert expensive["execution_enabled"] is False
    assert expensive["orders_submitted"] is False
