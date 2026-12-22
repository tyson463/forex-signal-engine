import pytest

from candidate_generator import generate_research_candidates
from research_tournament import simulate_candidate


def candles(count=90, *, step=60, start=1_800_000_000, close_start=1.1000,
            increment=0.00002):
    rows = []
    price = close_start
    for index in range(count):
        op = price
        price += increment
        rows.append({
            "timestamp": start + index * step,
            "open": op,
            "high": max(op, price) + 0.00008,
            "low": min(op, price) - 0.00030,
            "close": price,
            "complete": True,
        })
    return rows


def generate(data, spread=0.5):
    return generate_research_candidates(
        data, symbol="EURUSD", timeframe_seconds=60,
        pip_size=0.0001, spread_pips=spread,
    )


def test_generator_is_research_only_and_enters_next_bar():
    data = candles()
    result = generate(data)
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["candidate_count"] > 0
    for candidate in result["candidates"]:
        assert candidate["entry_index"] == candidate["signal_index"] + 1
        assert candidate["entry_timestamp"] > candidate["signal_timestamp"]
        if candidate["direction"] == "BUY":
            assert candidate["stop_price"] < candidate["entry_price"] < candidate["target_price"]
        else:
            assert candidate["target_price"] < candidate["entry_price"] < candidate["stop_price"]


def test_candidate_simulator_checks_the_entry_bar_itself():
    data = candles()
    result = generate(data)
    candidate = result["candidates"][0]
    entry_index = candidate["entry_index"]
    entry = candidate["entry_price"]
    # Force the entry bar to hit both boundaries; conservative simulator must
    # record the stop first rather than skip the entry bar.
    data[entry_index]["high"] = max(data[entry_index]["high"], candidate["target_price"] + 0.0001)
    data[entry_index]["low"] = min(data[entry_index]["low"], candidate["stop_price"] - 0.0001)
    simulated = simulate_candidate(candidate, data, pip_size=0.0001, costs_pips=candidate["costs_pips"])
    assert simulated["exit_index"] == entry_index
    assert simulated["exit_reason"] == "STOP"
    assert simulated["orders_submitted"] is False


def test_generator_rejects_incomplete_and_gapped_market_history():
    data = candles()
    data[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        generate(data)
    data = candles()
    data[40]["timestamp"] += 60
    with pytest.raises(ValueError, match="contiguous"):
        generate(data)


def test_spread_gate_blocks_candidates_when_cost_dominates_volatility():
    data = candles(increment=0.000001)
    result = generate_research_candidates(
        data, symbol="EURUSD", timeframe_seconds=60,
        pip_size=0.0001, spread_pips=100,
    )
    assert result["candidate_count"] == 0


def test_candidate_costs_and_holding_period_are_explicit():
    result = generate(candles())
    for candidate in result["candidates"]:
        assert candidate["costs_pips"] == 0.5
        assert candidate["max_holding_bars"] == 16
        assert candidate["research_only"] is True


def test_invalid_inputs_are_rejected():
    with pytest.raises(ValueError):
        generate_research_candidates(candles(), symbol="EURUSD", timeframe_seconds=0, pip_size=0.0001, spread_pips=0.5)
    with pytest.raises(ValueError):
        generate_research_candidates(candles(), symbol="EURUSD", timeframe_seconds=60, pip_size=0, spread_pips=0.5)


def test_generator_uses_empirical_utc_hour_spread_costs():
    from datetime import datetime, timezone
    data = candles()
    hour = datetime.fromtimestamp(data[65]["timestamp"], tz=timezone.utc).hour
    result = generate_research_candidates(
        data, symbol="EURUSD", timeframe_seconds=60,
        pip_size=0.0001, spread_pips=0.5,
        spread_pips_by_utc_hour={hour: 0.6},
    )
    assert result["candidate_count"] > 0
    assert all(candidate["costs_pips"] == 0.6 for candidate in result["candidates"])


def test_generator_rejects_invalid_hourly_spread_map():
    with pytest.raises(ValueError, match="UTC spread hour"):
        generate_research_candidates(
            candles(), symbol="EURUSD", timeframe_seconds=60,
            pip_size=0.0001, spread_pips=0.5,
            spread_pips_by_utc_hour={24: 1.0},
        )



def test_candidate_context_has_normalized_features_without_changing_signal_gates():
    result = generate(candles())
    assert result["candidate_count"] > 0
    context = result["candidates"][0]["market_context"]
    assert 0 <= context["directional_efficiency_10bar"] <= 1
    assert 0 <= context["close_position_20bar_range"] <= 1
    assert 0 <= context["body_to_range"] <= 1
    assert 0 <= context["upper_wick_to_range"] <= 1
    assert 0 <= context["lower_wick_to_range"] <= 1
    assert 0 <= context["utc_hour"] <= 23
    assert 0 <= context["utc_weekday"] <= 6
    assert context["atr_fast_to_slow_ratio"] > 0


def test_earlier_candidate_context_is_independent_of_future_candles():
    data = candles()
    original = generate(data)
    changed = [dict(row) for row in data]
    for row in changed[70:]:
        for key in ("open", "high", "low", "close"):
            row[key] *= 1.2
    modified = generate(changed)
    original_rows = {
        (row["signal_index"], row["strategy"], row["direction"]): row["market_context"]
        for row in original["candidates"] if row["signal_index"] < 69
    }
    modified_rows = {
        (row["signal_index"], row["strategy"], row["direction"]): row["market_context"]
        for row in modified["candidates"] if row["signal_index"] < 69
    }
    assert original_rows == modified_rows


def test_context_feature_generator_version_is_explicit():
    result = generate(candles())
    assert result["generator_version"] == "candidate-generator-0.3-multi-edge"
    assert all(
        candidate["strategy_version"] == "candidate-generator-0.3-multi-edge"
        for candidate in result["candidates"]
    )



def test_new_multi_edge_hypotheses_are_explicit_and_research_only():
    from candidate_generator import VERSION
    import inspect

    assert VERSION == "candidate-generator-0.3-multi-edge"
    source = inspect.getsource(generate_research_candidates)
    assert '"liquidity_sweep_reversal"' in source
    assert '"impulse_continuation"' in source
    assert '"inside_bar_breakout"' in source
    assert '"three_bar_momentum"' in source
    assert '"ema_reclaim"' in source
    assert '"rsi_divergence_reversal"' in source
    result = generate(candles())
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    for candidate in result["candidates"]:
        assert candidate["signal_index"] < candidate["entry_index"]
        assert candidate["entry_index"] == candidate["signal_index"] + 1
        assert candidate["strategy_version"] == VERSION
