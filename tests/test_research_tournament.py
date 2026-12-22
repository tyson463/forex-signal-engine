import pytest

from research_tournament import (
    evaluate_tournament,
    fit_regime_selector,
    simulate_candidate,
    walk_forward_folds,
)


def candles(rows):
    return [
        {"open": o, "high": h, "low": l, "close": c}
        for o, h, l, c in rows
    ]


def test_directional_tournament_compares_buy_sell_in_independent_r_clusters():
    from research_tournament import evaluate_directional_tournament

    rows = [
        {"strategy": "trend", "regime": "TREND", "direction": "BUY",
         "net_r": 0.5, "independence_group": "block-1"},
        {"strategy": "trend", "regime": "TREND", "direction": "BUY",
         "net_r": -0.1, "independence_group": "block-1"},
        {"strategy": "trend", "regime": "TREND", "direction": "SELL",
         "net_r": 0.3, "independence_group": "block-1"},
        {"strategy": "trend", "regime": "TREND", "direction": "SELL",
         "net_r": -0.1, "independence_group": "block-2"},
    ]
    report = evaluate_directional_tournament(rows)
    buy = next(row for row in report["groups"] if row["direction"] == "BUY")
    sell = next(row for row in report["groups"] if row["direction"] == "SELL")
    assert buy["independent_cluster_count"] == 1
    assert buy["metrics_r"]["expectancy_r"] == pytest.approx(0.2)
    assert sell["independent_cluster_count"] == 2
    assert sell["metrics_r"]["expectancy_r"] == pytest.approx(0.1)
    assert report["orders_submitted"] is False


def test_directional_tournament_does_not_count_unclustered_rows_as_independent():
    from research_tournament import evaluate_directional_tournament

    report = evaluate_directional_tournament([
        {"strategy": "momentum", "regime": "TREND", "direction": "BUY", "net_r": 0.4},
        {"strategy": "momentum", "regime": "TREND", "direction": "BUY", "net_r": -0.2},
        {"strategy": "momentum", "regime": "TREND", "direction": "BUY", "net_r": 0.6},
    ])
    row = report["groups"][0]
    assert row["independent_cluster_count"] == 1
    assert row["metrics_r"]["expectancy_r"] == pytest.approx(0.2667)


def test_directional_drawdown_uses_chronological_cluster_order():
    from research_tournament import evaluate_directional_tournament

    report = evaluate_directional_tournament([
        {"strategy": "trend", "regime": "TREND", "direction": "BUY",
         "net_r": -2.0, "independence_group": "c", "entry_timestamp": 3},
        {"strategy": "trend", "regime": "TREND", "direction": "BUY",
         "net_r": -2.0, "independence_group": "b", "entry_timestamp": 2},
        {"strategy": "trend", "regime": "TREND", "direction": "BUY",
         "net_r": 5.0, "independence_group": "a", "entry_timestamp": 1},
    ])
    assert report["groups"][0]["metrics_r"]["max_drawdown_r"] == pytest.approx(4.0)


def test_buy_target_and_costs_are_applied():
    bars = candles([(1.1000, 1.1010, 1.0995, 1.1005), (1.1005, 1.1030, 1.1000, 1.1020)])
    trade = simulate_candidate({
        "strategy": "breakout", "regime": "TREND", "direction": "BUY",
        "entry_index": 0, "entry_price": 1.1000, "stop_price": 1.0990,
        "target_price": 1.1020, "max_holding_bars": 3,
    }, bars, costs_pips=0.5)
    assert trade["exit_reason"] == "TARGET"
    assert trade["net_pips"] == pytest.approx(19.5)
    assert trade["risk_pips"] == pytest.approx(10.0)
    assert trade["gross_r"] == pytest.approx(2.0)
    assert trade["costs_r"] == pytest.approx(0.05)
    assert trade["net_r"] == pytest.approx(1.95)
    assert trade["orders_submitted"] is False


def test_same_bar_stop_and_target_assumes_adverse_stop_first():
    bars = candles([(1.1000, 1.1010, 1.0995, 1.1002), (1.1000, 1.1030, 1.0980, 1.1010)])
    trade = simulate_candidate({
        "strategy": "range", "regime": "RANGE", "direction": "BUY",
        "entry_index": 0, "entry_price": 1.1000, "stop_price": 1.0990,
        "target_price": 1.1020, "max_holding_bars": 2,
    }, bars)
    assert trade["exit_reason"] == "STOP"
    assert trade["net_pips"] == pytest.approx(-10.0)


def test_sell_gap_through_stop_gets_worse_open_fill():
    bars = candles([(1.1000, 1.1010, 1.0995, 1.1000), (1.1020, 1.1030, 1.1000, 1.1010)])
    trade = simulate_candidate({
        "strategy": "trend", "regime": "TREND", "direction": "SELL",
        "entry_index": 0, "entry_price": 1.1000, "stop_price": 1.1010,
        "target_price": 1.0980, "max_holding_bars": 2,
    }, bars)
    assert trade["exit_reason"] == "STOP"
    assert trade["gross_pips"] == pytest.approx(-20.0)


def test_time_stop_uses_last_available_close():
    bars = candles([(1.1000, 1.1010, 1.0995, 1.1000), (1.1000, 1.1005, 1.0995, 1.1002), (1.1002, 1.1010, 1.1000, 1.1008)])
    trade = simulate_candidate({
        "strategy": "trend", "regime": "TREND", "direction": "BUY",
        "entry_index": 0, "entry_price": 1.1000, "stop_price": 1.0990,
        "target_price": 1.1020, "max_holding_bars": 2,
    }, bars)
    assert trade["exit_reason"] == "TIME"
    assert trade["exit_index"] == 2


def test_candidate_cannot_enter_without_future_bar():
    bars = candles([(1.1, 1.101, 1.099, 1.1)])
    candidate = {
        "strategy": "trend", "regime": "TREND", "direction": "BUY",
        "entry_index": 0, "entry_price": 1.1, "stop_price": 1.099,
        "target_price": 1.102, "max_holding_bars": 2,
    }
    assert simulate_candidate(candidate, bars) is None


def test_selector_waits_for_insufficient_independent_blocks():
    trades = [
        {"strategy": "trend", "regime": "TREND", "net_pips": 2.0,
         "independence_group": f"trend-{i}"}
        for i in range(35)
    ]
    trades += [
        {"strategy": "range", "regime": "RANGE", "net_pips": -1.0,
         "independence_group": f"range-{i}"}
        for i in range(40)
    ]
    selector = fit_regime_selector(trades)
    assert selector["strategy_by_regime"] == {}
    assert selector["untrained_regimes"] == ["RANGE", "TREND"]


def test_selector_requires_clustered_99_percent_edge_above_costs():
    trades = [
        {"strategy": "trend", "regime": "TREND", "net_pips": 2.0,
         "independence_group": f"hour-{i}"}
        for i in range(50)
    ]
    selector = fit_regime_selector(trades)
    assert selector["strategy_by_regime"] == {"TREND": "trend"}
    assert selector["min_trades"] == 48
    assert selector["confidence_z"] == pytest.approx(2.576)
    assert selector["min_edge_pips"] == 1.5


def test_selector_never_treats_unclustered_rows_as_independent():
    trades = [
        {"strategy": "trend", "regime": "TREND", "net_pips": 5.0}
        for _ in range(100)
    ]
    selector = fit_regime_selector(trades)
    assert selector["strategy_by_regime"] == {}
    assert selector["uncertainty"]["trend|TREND"]["method"] == "independence_groups_required"


def test_selector_rejects_small_samples_and_uncertain_edge():
    trades = [{"strategy": "trend", "regime": "TREND", "net_pips": 1.0} for _ in range(8)]
    selector = fit_regime_selector(trades, min_trades=30)
    assert selector["strategy_by_regime"] == {}
    assert selector["untrained_regimes"] == ["TREND"]


def test_tournament_groups_by_strategy_and_regime():
    report = evaluate_tournament([
        {"strategy": "trend", "regime": "TREND", "net_pips": 2.0},
        {"strategy": "trend", "regime": "TREND", "net_pips": -1.0},
        {"strategy": "range", "regime": "RANGE", "net_pips": 1.0},
    ])
    assert len(report["groups"]) == 2
    trend = next(row for row in report["groups"] if row["strategy"] == "trend")
    assert trend["trade_count"] == 2
    assert trend["net_pips"] == 1.0


def test_walk_forward_folds_are_chronological_and_embargoed():
    folds = walk_forward_folds(100, min_train_bars=40, validation_bars=20, step_bars=20, embargo_bars=4)
    assert folds == [
        {"train_start": 0, "train_end": 40, "validation_start": 44, "validation_end": 64},
        {"train_start": 0, "train_end": 60, "validation_start": 64, "validation_end": 84},
    ]


def test_walk_forward_rejects_invalid_sizes():
    with pytest.raises(ValueError):
        walk_forward_folds(100, min_train_bars=0, validation_bars=20)


def test_walk_forward_selector_is_fit_only_on_past_and_scores_future():
    from research_tournament import evaluate_walk_forward

    trades = []
    for i in range(50):
        trades.append({"strategy": "trend", "regime": "TREND", "net_pips": 2.0,
                       "entry_index": i, "label_end_index": i + 1,
                       "independence_group": f"hour-{i}"})
        trades.append({"strategy": "range", "regime": "TREND", "net_pips": -1.0,
                       "entry_index": i, "label_end_index": i + 1,
                       "independence_group": f"hour-{i}"})
    trades += [
        {"strategy": "trend", "regime": "TREND", "net_pips": 3.0,
         "entry_index": 65, "label_end_index": 66,
         "independence_group": "validation-hour"},
        {"strategy": "range", "regime": "TREND", "net_pips": -2.0,
         "entry_index": 65, "label_end_index": 66,
         "independence_group": "validation-hour"},
    ]
    result = evaluate_walk_forward(
        trades, total_bars=100, min_train_bars=60,
        validation_bars=20, embargo_bars=4, min_trades=48,
    )
    fold = result["folds"][0]
    assert fold["training_trade_count"] == 100
    assert fold["training_independent_cluster_count"] == 100
    assert fold["selected_strategies"] == {"TREND": "trend"}
    assert fold["selected_trade_count"] == 1
    assert fold["wait_count"] == 1
    assert fold["validation_metrics"]["net_pips"] == 3.0


def test_walk_forward_rejects_missing_outcome_end_index():
    from research_tournament import evaluate_walk_forward
    with pytest.raises(ValueError):
        evaluate_walk_forward(
            [{"strategy": "trend", "regime": "TREND", "net_pips": 1.0,
              "entry_index": 1}],
            total_bars=100, min_train_bars=40, validation_bars=20,
        )



def test_selector_uses_independent_clusters_for_confidence():
    trades = []
    # 40 minute-level rows but only 8 independent market-event blocks.
    for block in range(8):
        for minute in range(5):
            trades.append({
                "strategy": "trend", "regime": "TREND", "net_pips": 3.0,
                "independence_group": f"block-{block}",
            })
    selector = fit_regime_selector(trades, min_trades=30)
    assert selector["strategy_by_regime"] == {}
    detail = selector["uncertainty"]["trend|TREND"]
    assert detail["sample_size"] == 8
    assert detail["method"] == "independence_group_clustered"


def test_selector_clustered_confidence_accepts_enough_independent_blocks():
    trades = [
        {"strategy": "trend", "regime": "TREND", "net_pips": 2.0,
         "independence_group": f"block-{i}"}
        for i in range(35)
    ]
    selector = fit_regime_selector(trades, min_trades=30)
    assert selector["strategy_by_regime"] == {"TREND": "trend"}
    assert selector["uncertainty"]["trend|TREND"]["sample_size"] == 35


def test_simulator_preserves_original_completed_signal_bar_index():
    bars = candles([
        (1.1000, 1.1010, 1.0995, 1.1005),
        (1.1005, 1.1015, 1.1000, 1.1010),
    ])
    trade = simulate_candidate({
        "strategy": "pullback", "regime": "TREND", "direction": "BUY",
        "signal_index": 0, "entry_index": 1, "entry_bar_index": 1,
        "entry_price": 1.1005, "stop_price": 1.0995,
        "target_price": 1.1020, "max_holding_bars": 1,
    }, bars)
    assert trade["signal_index"] == 0
    assert trade["entry_index"] == 1


def test_simulator_reports_favorable_and_adverse_excursion():
    bars = candles([
        (1.1000, 1.1010, 1.0995, 1.1005),
        (1.1005, 1.1030, 1.1000, 1.1020),
    ])
    trade = simulate_candidate({
        "strategy": "breakout", "regime": "TREND", "direction": "BUY",
        "entry_index": 0, "entry_price": 1.1000, "stop_price": 1.0990,
        "target_price": 1.1020, "max_holding_bars": 3,
    }, bars)
    assert trade["max_favorable_excursion_pips"] == pytest.approx(30.0)
    assert trade["max_adverse_excursion_pips"] == pytest.approx(0.0)
    assert trade["holding_bars"] == 1


def test_simulator_preserves_causal_market_context_for_training_dataset():
    bars = candles([
        (1.1000, 1.1010, 1.0995, 1.1005),
        (1.1005, 1.1030, 1.1000, 1.1020),
    ])
    context = {
        "atr_fast_to_slow_ratio": 0.8,
        "directional_efficiency_10bar": 0.72,
        "utc_hour": 9,
    }
    trade = simulate_candidate({
        "strategy": "breakout", "regime": "TREND", "direction": "BUY",
        "entry_index": 0, "entry_price": 1.1000, "stop_price": 1.0990,
        "target_price": 1.1020, "max_holding_bars": 3,
        "market_context": context,
    }, bars)
    assert trade["market_context"] == context
    assert trade["market_context"] is not context



def test_walk_forward_validation_scores_correlated_pair_signals_as_one_cluster():
    from research_tournament import evaluate_walk_forward

    trades = []
    for i in range(50):
        trades.append({
            "strategy": "trend", "regime": "TREND", "net_pips": 2.0,
            "entry_index": i, "label_end_index": i + 1,
            "independence_group": f"train-{i}",
        })
    trades.extend([
        {
            "strategy": "trend", "regime": "TREND", "net_pips": 4.0,
            "entry_index": 65, "label_end_index": 66,
            "independence_group": "same-market-block", "symbol": "EURUSD",
            "net_r": 0.4,
        },
        {
            "strategy": "trend", "regime": "TREND", "net_pips": -2.0,
            "entry_index": 65, "label_end_index": 66,
            "independence_group": "same-market-block", "symbol": "GBPUSD",
            "net_r": -0.2,
        },
    ])
    result = evaluate_walk_forward(
        trades, total_bars=100, min_train_bars=60,
        validation_bars=20, embargo_bars=4, min_trades=48,
    )
    fold = result["folds"][0]
    assert fold["selected_trade_count"] == 2
    assert fold["selected_independent_cluster_count"] == 1
    assert fold["validation_metrics"]["trade_count"] == 1
    assert fold["validation_metrics"]["net_pips"] == 1.0
    assert fold["validation_metric_unit"] == "mean_net_pips_per_independence_cluster"
    assert fold["validation_r_cluster_count"] == 1
    assert fold["validation_metrics_r"]["net_pips"] == pytest.approx(0.1)
    assert fold["validation_r_metric_unit"] == "mean_net_r_per_independence_cluster"



def test_tournament_can_score_alternate_cost_adjusted_metric_without_copying_trade_payloads():
    rows = [
        {"strategy": "edge", "regime": "TREND", "net_pips": 5.0,
         "stress_15x": 2.0, "large_context": {"x": 1}},
        {"strategy": "edge", "regime": "TREND", "net_pips": -3.0,
         "stress_15x": -6.0, "large_context": {"x": 2}},
    ]
    baseline = evaluate_tournament(rows)
    stressed = evaluate_tournament(rows, value_key="stress_15x")
    assert baseline["groups"][0]["net_pips"] == 2.0
    assert stressed["groups"][0]["net_pips"] == -4.0


def test_directional_tournament_can_score_alternate_stress_r_field():
    from research_tournament import evaluate_directional_tournament
    rows = [{
        "strategy": "edge", "regime": "TREND", "direction": "BUY",
        "net_r": 0.5, "stress_r": -0.25,
        "independence_group": "cluster-1", "entry_timestamp": 1000,
    }]
    report = evaluate_directional_tournament(rows, value_key="stress_r")
    assert report["groups"][0]["metrics_r"]["net_r"] == -0.25
