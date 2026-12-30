import pytest

from research_dataset import build_clustered_markout_dataset, evaluate_clustered_markouts


def row(ts, *, symbol="EURUSD", side="BUY", outcome=1.0, regime="TREND", version="strategy-a"):
    return {
        "symbol": symbol,
        "strategy_version": version,
        "side": side,
        "candle_timestamp": ts,
        "outcome_15m_pips": outcome,
        "decision_context": {"direction_assessment": {"market_regime": regime}},
    }


def test_greedily_removes_overlapping_forward_labels():
    result = build_clustered_markout_dataset([
        row(900, outcome=2.0), row(960, outcome=4.0), row(1020, outcome=-1.0),
        row(1800, outcome=3.0),
    ])
    assert result["raw_observation_count"] == 4
    assert result["independent_sample_count"] == 2
    assert [item["entry_timestamp"] for item in result["rows"]] == [900, 1800]
    assert result["rows"][0]["net_pips"] == 2.0


def test_samples_are_separated_by_pair_side_and_regime_changes_do_not_duplicate_time():
    result = build_clustered_markout_dataset([
        row(900), row(901, side="SELL"), row(902, symbol="GBPUSD"),
        row(903, regime="RANGE"),
    ])
    # Regime changes do not make overlapping labels independent.
    assert result["independent_sample_count"] == 3


def test_same_timestamp_group_id_aligns_competing_strategy_versions():
    result = build_clustered_markout_dataset([
        row(900, version="strategy-a"), row(900, version="strategy-b", outcome=-1.0),
    ])
    assert len(result["rows"]) == 2
    assert result["rows"][0]["independence_group"] == result["rows"][1]["independence_group"]


def test_unresolved_outcomes_are_not_training_labels():
    result = build_clustered_markout_dataset([row(900, outcome=None), row(960, outcome=2.0)])
    assert result["independent_sample_count"] == 1


def test_four_hour_labels_cannot_be_spaced_in_smaller_windows():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([], horizon="4h", cluster_seconds=3600)


def test_invalid_or_nonfinite_observations_are_rejected():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(900, outcome=float("nan"))])
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(0)])


def test_adapter_returns_tournament_and_wait_when_sample_is_too_small():
    result = evaluate_clustered_markouts([row(900), row(1800)], min_trades=30)
    assert result["dataset"]["independent_sample_count"] == 2
    assert result["tournament"]["groups"][0]["trade_count"] == 2
    assert result["selector"]["strategy_by_regime"] == {}
    assert result["orders_submitted"] is False


def test_overlapping_observations_do_not_double_count_across_regime_labels():
    result = build_clustered_markout_dataset([
        row(900, regime="TREND"), row(960, regime="RANGE"),
        row(1800, regime="TREND"),
    ])
    assert [item["entry_timestamp"] for item in result["rows"]] == [900, 1800]


def test_paired_dataset_uses_only_shared_market_moments():
    from research_dataset import build_paired_strategy_dataset

    result = build_paired_strategy_dataset([
        row(900, version="strategy-a", outcome=1.0),
        row(900, version="strategy-b", outcome=-1.0),
        row(1800, version="strategy-a", outcome=2.0),
        row(2700, version="strategy-b", outcome=3.0),
    ])
    assert result["paired_market_moments"] == 1
    assert result["independent_sample_count"] == 2
    assert {item["strategy"] for item in result["rows"]} == {"strategy-a", "strategy-b"}
    assert {item["entry_timestamp"] for item in result["rows"]} == {900}


def test_paired_dataset_requires_matching_regime_and_deduplicates_strategy_rows():
    from research_dataset import build_paired_strategy_dataset

    result = build_paired_strategy_dataset([
        row(900, version="strategy-a", regime="TREND"),
        row(900, version="strategy-b", regime="RANGE"),
        row(1800, version="strategy-a"),
        row(1800, version="strategy-a"),
        row(1800, version="strategy-b"),
    ])
    assert result["paired_market_moments"] == 1
    assert result["independent_sample_count"] == 2



def test_context_supervised_dataset_uses_only_allowlisted_decision_features():
    from research_dataset import build_context_supervised_dataset

    context = {
        "atr_price": 0.001, "atr_fast_to_slow_ratio": 0.8,
        "ema_separation_atr": 0.6, "ema20_slope_5bar_atr": 0.2,
        "directional_efficiency_10bar": 0.7, "rsi14": 58.0,
        "close_position_20bar_range": 0.8, "body_to_range": 0.5,
        "upper_wick_to_range": 0.2, "lower_wick_to_range": 0.3,
        "utc_hour": 9, "utc_weekday": 2, "candle_direction": "UP",
        "future_profit_leak": 999,
    }
    rows = [
        {"market_context": context, "net_pips": 2.0, "entry_timestamp": 100,
         "exit_timestamp": 200, "risk_pips": 10.0, "independence_group": "event-1",
         "symbol": "EURUSD", "strategy": "trend", "regime": "TREND",
         "direction": "BUY", "max_favorable_excursion_pips": 50.0},
        {"market_context": context, "net_pips": -1.0, "entry_timestamp": 300,
         "exit_timestamp": 400, "risk_pips": 20.0, "independence_group": "event-2",
         "direction": "SELL", "strategy": "range", "regime": "RANGE"},
        {"market_context": context, "net_pips": 0.0, "entry_timestamp": 500,
         "independence_group": "event-3"},
    ]
    result = build_context_supervised_dataset(rows)
    assert result["label_count"] == 2
    assert result["independent_group_count"] == 2
    assert [item["target"] for item in result["rows"]] == [1, 0]
    assert [item["net_r"] for item in result["rows"]] == [0.2, -0.05]
    assert [item["features"]["candidate_direction"] for item in result["rows"]] == [
        "BUY", "SELL"
    ]
    assert "candidate_direction" in result["feature_names"]
    assert "candidate_strategy" in result["feature_names"]
    assert "market_regime" in result["feature_names"]
    assert "future_profit_leak" not in result["rows"][0]["features"]
    assert "max_favorable_excursion_pips" not in result["rows"][0]["features"]
    assert result["training_performed"] is False
    assert result["orders_submitted"] is False


def test_context_supervised_dataset_skips_incomplete_or_nonfinite_features():
    from research_dataset import build_context_supervised_dataset

    context = {"candle_direction": "UP"}
    trade = {"market_context": context, "net_pips": 1.0,
             "entry_timestamp": 100, "independence_group": "event-1",
             "direction": "BUY"}
    result = build_context_supervised_dataset([trade])
    assert result["label_count"] == 0


def test_context_supervised_dataset_validates_deadband():
    from research_dataset import build_context_supervised_dataset

    with pytest.raises(ValueError):
        build_context_supervised_dataset([], min_abs_net_pips=-1)
    with pytest.raises(ValueError):
        build_context_supervised_dataset([], min_abs_net_r=-0.1)


def test_context_supervised_dataset_uses_risk_normalized_deadband_and_valid_horizon():
    from research_dataset import build_context_supervised_dataset

    features = {
        "atr_price": 0.001, "atr_fast_to_slow_ratio": 1.0,
        "ema_separation_atr": 0.1, "ema20_slope_5bar_atr": 0.1,
        "directional_efficiency_10bar": 0.5, "rsi14": 50.0,
        "close_position_20bar_range": 0.5, "body_to_range": 0.3,
        "upper_wick_to_range": 0.2, "lower_wick_to_range": 0.2,
        "utc_hour": 10, "utc_weekday": 1, "candle_direction": "UP",
    }
    base = {
        "market_context": features, "entry_timestamp": 100,
        "exit_timestamp": 200, "risk_pips": 10.0,
        "independence_group": "g1", "direction": "BUY",
        "strategy": "trend", "regime": "TREND",
    }
    rows = [
        {**base, "net_pips": 2.0},
        {**base, "net_pips": 0.5, "independence_group": "g2"},
        {**base, "net_pips": -2.0, "exit_timestamp": 100,
         "independence_group": "g3"},
    ]
    result = build_context_supervised_dataset(rows, min_abs_net_r=0.1)
    assert result["label_count"] == 1
    assert result["rows"][0]["net_r"] == 0.2
    assert result["rows"][0]["label_end_timestamp"] == 200

def test_context_supervised_dataset_weights_overlapping_cluster_as_one_vote():
    from research_dataset import build_context_supervised_dataset

    context = {
        "atr_price": 0.001, "atr_fast_to_slow_ratio": 1.0,
        "ema_separation_atr": 0.1, "ema20_slope_5bar_atr": 0.1,
        "directional_efficiency_10bar": 0.5, "rsi14": 50.0,
        "close_position_20bar_range": 0.5, "body_to_range": 0.3,
        "upper_wick_to_range": 0.2, "lower_wick_to_range": 0.2,
        "utc_hour": 10, "utc_weekday": 1, "candle_direction": "UP",
    }
    rows = [
        {"market_context": context, "net_pips": 2.0, "risk_pips": 10.0,
         "entry_timestamp": 100, "exit_timestamp": 200,
         "independence_group": "same-market-block", "direction": "BUY",
         "strategy": "trend", "regime": "TREND"},
        {"market_context": context, "net_pips": -1.0, "risk_pips": 10.0,
         "entry_timestamp": 110, "exit_timestamp": 210,
         "independence_group": "same-market-block", "direction": "SELL",
         "strategy": "reversion", "regime": "RANGE"},
    ]
    result = build_context_supervised_dataset(rows)
    weights = [item["cluster_sample_weight"] for item in result["rows"]]
    assert weights == [0.5, 0.5]
    assert sum(weights) == 1.0
    assert result["independent_group_count"] == 1

    
def test_context_dataset_preserves_spread_stress_returns_as_evaluation_metadata():
    from research_dataset import build_context_supervised_dataset

    context = {
        "atr_price": 0.001, "atr_fast_to_slow_ratio": 1.0,
        "ema_separation_atr": 0.1, "ema20_slope_5bar_atr": 0.1,
        "directional_efficiency_10bar": 0.5, "rsi14": 50.0,
        "close_position_20bar_range": 0.5, "body_to_range": 0.3,
        "upper_wick_to_range": 0.2, "lower_wick_to_range": 0.2,
        "utc_hour": 10, "utc_weekday": 1, "candle_direction": "UP",
    }
    trade = {
        "market_context": context, "net_pips": 2.0, "risk_pips": 10.0,
        "entry_timestamp": 100, "exit_timestamp": 200,
        "independence_group": "g1", "direction": "BUY",
        "strategy": "trend", "regime": "TREND",
        "stress_net_r_1_5x_spread": 0.15,
        "stress_net_r_2x_spread": 0.05,
    }
    row = build_context_supervised_dataset([trade])["rows"][0]
    assert row["net_r"] == 0.2
    assert row["stress_net_r_1_5x_spread"] == 0.15
    assert row["stress_net_r_2x_spread"] == 0.05
    assert "stress_net_r_2x_spread" not in row["features"]


def test_overlapping_market_groups_join_intervals_across_utc_bucket_boundary():
    from research_dataset import assign_overlapping_market_groups

    trades = [
        {"entry_timestamp": 3590, "exit_timestamp": 3620, "symbol": "EURUSD"},
        {"entry_timestamp": 3605, "exit_timestamp": 3640, "symbol": "GBPUSD"},
        {"entry_timestamp": 3700, "exit_timestamp": 3720, "symbol": "USDJPY"},
        {"entry_timestamp": 3610, "exit_timestamp": 3630, "symbol": "AUDUSD"},
    ]
    grouped = assign_overlapping_market_groups(trades)
    assert grouped[0]["independence_group"] == grouped[1]["independence_group"]
    assert grouped[0]["independence_group"] == grouped[3]["independence_group"]
    assert grouped[2]["independence_group"] != grouped[0]["independence_group"]
    assert [item["symbol"] for item in grouped] == ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"]


def test_overlapping_market_groups_merge_transitive_intervals():
    from research_dataset import assign_overlapping_market_groups

    trades = [
        {"entry_timestamp": 100, "exit_timestamp": 150},
        {"entry_timestamp": 140, "exit_timestamp": 180},
        {"entry_timestamp": 175, "exit_timestamp": 200},
        {"entry_timestamp": 201, "exit_timestamp": 220},
    ]
    grouped = assign_overlapping_market_groups(trades)
    assert len({item["independence_group"] for item in grouped[:3]}) == 1
    assert grouped[3]["independence_group"] != grouped[2]["independence_group"]


def test_overlapping_market_groups_reject_invalid_intervals():
    from research_dataset import assign_overlapping_market_groups

    with pytest.raises(ValueError):
        assign_overlapping_market_groups([{"entry_timestamp": 10, "exit_timestamp": 10}])



def test_bounded_time_blocks_group_cross_symbol_candidates_without_transitive_chains():
    from research_dataset import assign_time_block_market_groups

    trades = [
        {"entry_timestamp": 100, "symbol": "EURUSD"},
        {"entry_timestamp": 28_700, "symbol": "GBPUSD"},
        {"entry_timestamp": 28_800, "symbol": "USDJPY"},
    ]
    grouped = assign_time_block_market_groups(trades, block_seconds=28_800)
    assert grouped[0]["independence_group"] == grouped[1]["independence_group"]
    assert grouped[2]["independence_group"] != grouped[1]["independence_group"]
    assert [item["symbol"] for item in grouped] == ["EURUSD", "GBPUSD", "USDJPY"]


def test_bounded_time_blocks_validate_width_and_timestamps():
    from research_dataset import assign_time_block_market_groups

    with pytest.raises(ValueError):
        assign_time_block_market_groups([], block_seconds=0)
    with pytest.raises(ValueError):
        assign_time_block_market_groups([{"entry_timestamp": 0}], block_seconds=60)


def test_count_overlapping_market_groups_matches_grouping_without_mutating_trades():
    from research_dataset import (
        assign_overlapping_market_groups,
        count_overlapping_market_groups,
    )

    trades = [
        {"entry_timestamp": 100, "exit_timestamp": 150, "symbol": "EURUSD"},
        {"entry_timestamp": 140, "exit_timestamp": 180, "symbol": "GBPUSD"},
        {"entry_timestamp": 175, "exit_timestamp": 200, "symbol": "USDJPY"},
        {"entry_timestamp": 201, "exit_timestamp": 220, "symbol": "AUDUSD"},
    ]
    original = [trade.copy() for trade in trades]

    expected = len({
        item["independence_group"]
        for item in assign_overlapping_market_groups(trades)
    })

    assert count_overlapping_market_groups(trades) == expected
    assert trades == original


def test_count_overlapping_market_groups_handles_empty_input():
    from research_dataset import count_overlapping_market_groups

    assert count_overlapping_market_groups([]) == 0


def test_count_overlapping_market_groups_rejects_invalid_intervals():
    from research_dataset import count_overlapping_market_groups

    with pytest.raises(ValueError):
        count_overlapping_market_groups([
            {"entry_timestamp": 10, "exit_timestamp": 10}
        ])
