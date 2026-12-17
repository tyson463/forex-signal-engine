import pytest

from strategy_lab import evaluate_strategy_set


def feature(fast, slow, rsi, direction, close=1.0, prior_high=1.2, prior_low=0.8):
    return {
        "ema50": fast, "ema200": slow, "rsi14": rsi, "atr14": 0.01,
        "last_close": close,
        "market_structure": {
            "direction": direction,
            "previous_high": prior_high,
            "previous_low": prior_low,
        },
    }


def aligned():
    return {
        "H4": feature(1.2, 1.1, 58, "BULLISH"),
        "H1": feature(1.15, 1.1, 57, "BULLISH"),
        "M15": feature(1.12, 1.1, 60, "BULLISH", close=1.12),
    }


def test_trend_continuation_is_research_signal_only():
    result = evaluate_strategy_set(aligned(), spread_price=0.0002)
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_spread_cost_filter_blocks_every_strategy():
    result = evaluate_strategy_set(aligned(), spread_price=0.0025)
    assert result["cost_filter_passed"] is False
    assert result["selected_signal"] == "WAIT"
    assert all(item["signal"] == "WAIT" for item in result["signals"].values())


def test_breakout_requires_completed_close_beyond_prior_range_and_trend():
    rows = aligned()
    rows["M15"] = feature(1.12, 1.1, 62, "BULLISH", close=1.205, prior_high=1.2)
    rows["M15"]["atr14"] = 0.2
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["breakout"]["signal"] == "BUY"


def test_range_strategy_requires_extreme_rsi_near_boundary():
    rows = {
        "H4": feature(1.0, 1.0, 50, "RANGE"),
        "H1": feature(1.0, 1.0, 50, "RANGE"),
        "M15": feature(1.0, 1.0, 30, "RANGE", close=0.801, prior_high=1.2, prior_low=0.8),
    }
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["range_reversion"]["signal"] == "BUY"


def test_missing_timeframe_and_invalid_cost_are_rejected():
    with pytest.raises(ValueError, match="H4, H1 and M15"):
        evaluate_strategy_set({"H4": {}, "H1": {}}, spread_price=0)
    with pytest.raises(ValueError, match="Spread must be non-negative"):
        evaluate_strategy_set(aligned(), spread_price=-1)



def test_multiple_strategies_agreeing_on_same_direction_confirm_signal():
    rows = aligned()
    rows["M15"] = feature(1.12, 1.1, 62, "BULLISH", close=1.205, prior_high=1.2)
    rows["M15"]["atr14"] = 0.2
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"
    assert result["signals"]["breakout"]["signal"] == "BUY"
    assert result["selected_signal"] == "BUY"
    assert len(result["active_strategies"]) == 2


def test_conflicting_strategy_directions_produce_wait():
    rows = {
        "H4": feature(1.2, 1.1, 58, "BULLISH"),
        "H1": feature(1.15, 1.1, 57, "BULLISH"),
        "M15": feature(1.12, 1.1, 70, "RANGE", close=1.205, prior_high=1.2, prior_low=0.8),
    }
    rows["M15"]["atr14"] = 0.2
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["selected_signal"] == "WAIT"



def test_trend_continuation_rejects_price_far_above_ema50():
    rows = aligned()
    rows["M15"]["last_close"] = 1.20
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["trend_continuation"]["signal"] == "WAIT"


def test_breakout_rejects_a_late_entry_more_than_half_atr_past_boundary():
    rows = aligned()
    rows["M15"] = feature(1.12, 1.1, 62, "BULLISH", close=1.30, prior_high=1.2)
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["breakout"]["signal"] == "WAIT"


@pytest.mark.parametrize("rsi", [50.5, 69.5])
def test_trend_continuation_uses_same_directional_rsi_band_as_mtf_gate(rsi):
    rows = aligned()
    rows["M15"]["rsi14"] = rsi
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"
    assert result["signals"]["trend_continuation"]["checks"]["rsi_in_directional_band"] is True


def test_trend_continuation_accepts_structure_confirmation_without_rsi_confirmation():
    rows = aligned()
    rows["M15"]["rsi14"] = 45  # Outside BUY momentum band.
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    checks = result["signals"]["trend_continuation"]["checks"]
    assert checks["rsi_in_directional_band"] is False
    assert checks["structure_confirmed"] is True
    assert checks["momentum_or_structure_confirmed"] is True
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"


def test_trend_continuation_accepts_rsi_confirmation_without_structure_confirmation():
    rows = aligned()
    rows["M15"]["market_structure"]["direction"] = "RANGE"
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    checks = result["signals"]["trend_continuation"]["checks"]
    assert checks["rsi_in_directional_band"] is True
    assert checks["structure_confirmed"] is False
    assert checks["momentum_or_structure_confirmed"] is True
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"


def test_wait_diagnostics_identify_each_trend_continuation_gate():
    rows = aligned()
    rows["M15"]["market_structure"]["direction"] = "RANGE"
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    checks = result["signals"]["trend_continuation"]["checks"]
    assert checks["h4_h1_aligned"] is True
    assert checks["m15_aligned"] is True
    assert checks["rsi_in_directional_band"] is True
    assert checks["structure_confirmed"] is False
    assert checks["spread_cost_passed"] is True


def test_trend_continuation_allows_a_shallow_pullback_through_ema50():
    rows = aligned()
    rows["M15"]["last_close"] = rows["M15"]["ema50"] - 0.002
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"
    assert result["signals"]["trend_continuation"]["checks"]["not_overextended"] is True


def test_trend_continuation_rejects_a_deep_pullback_through_ema50():
    rows = aligned()
    rows["M15"]["last_close"] = rows["M15"]["ema50"] - 0.003
    result = evaluate_strategy_set(rows, spread_price=0.0002)
    assert result["signals"]["trend_continuation"]["signal"] == "WAIT"
    assert result["signals"]["trend_continuation"]["checks"]["not_overextended"] is False


def test_spread_cost_filter_accepts_twenty_percent_atr_boundary():
    result = evaluate_strategy_set(aligned(), spread_price=0.002)
    assert result["cost_filter_passed"] is True
    assert result["signals"]["trend_continuation"]["signal"] == "BUY"
