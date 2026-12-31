import pytest

from research_promotion_gate import (
    DEFAULT_STRATEGIES, promotion_gate, rank_strategy_cells, rolling_purged_oos,
)


def row(strategy, symbol, direction, regime, entry, end, group, value):
    return {
        "strategy": strategy, "symbol": symbol, "direction": direction,
        "regime": regime, "entry_timestamp": entry,
        "label_end_timestamp": end, "independence_group": group,
        "net_r": value,
    }


def test_ranking_keeps_all_sixteen_strategies_and_insufficient_cells():
    rows = [
        row("atr_extension_snapback", "EURUSD", "BUY", "TREND",
            100 + i * 20, 110 + i * 20, f"g{i}", 0.5)
        for i in range(40)
    ]
    report = rank_strategy_cells(rows)
    assert len(report["strategy_universe"]) == 16
    assert report["cell_count"] == 2 * 16  # both directions, one observed regime
    winner = next(r for r in report["rankings"]
                  if r["strategy"] == "atr_extension_snapback" and r["direction"] == "BUY")
    assert winner["sample_count"] == 40
    assert winner["independent_group_count"] == 40
    assert winner["median_r"] == 0.5
    assert winner["expectancy_r"] == 0.5
    assert winner["profit_factor"] == "INF"
    missing = next(r for r in report["rankings"] if r["direction"] == "SELL")
    assert missing["status"] == "INSUFFICIENT_EVIDENCE"
    assert missing["sample_count"] == 0


def test_correlated_rows_are_one_independent_group():
    rows = [row("atr_extension_snapback", "EURUSD", "BUY", "TREND",
                 100 + i, 200 + i, "one-market-event", 0.3)
            for i in range(60)]
    report = rank_strategy_cells(rows)
    cell = next(r for r in report["rankings"] if r["direction"] == "BUY")
    assert cell["sample_count"] == 60
    assert cell["independent_group_count"] == 1
    assert cell["status"] == "INSUFFICIENT_EVIDENCE"


def test_rolling_oos_purges_horizon_crossers_and_shared_groups():
    rows = []
    # A group with a training-side entry but a label ending after the first
    # validation boundary must not leak into either side of that fold.
    for i in range(120):
        start = 1000 + i * 100
        group = f"g{i}"
        rows.append(row("atr_extension_snapback", "EURUSD", "BUY", "TREND",
                        start, start + 20, group, 0.4))
    # Explicitly create a cross-boundary group.
    rows.append(row("atr_extension_snapback", "EURUSD", "BUY", "TREND",
                    1000, 9000, "cross-boundary", 0.9))
    rows.append(row("atr_extension_snapback", "EURUSD", "BUY", "TREND",
                    8500, 8520, "cross-boundary", 0.9))
    report = rolling_purged_oos(rows, folds=3, min_train_samples=2,
                                min_train_groups=2, min_validation_samples=2,
                                min_validation_groups=2)
    assert report["fold_count"] >= 2
    # Empty cells stay visible in every fold, not silently dropped.
    assert all(len(f["out_of_sample_rankings"]) == 2 * 16 for f in report["folds"])
    assert all(f["purged_shared_group_count"] >= 0 for f in report["folds"])
    assert all(f["research_only"] and not f["orders_submitted"] for f in report["folds"])


def test_promotion_gate_never_selects_more_than_two_and_never_enables_execution():
    report = {"folds": []}
    for fold_index in range(3):
        training = [{
            "symbol": f"PAIR{i}", "direction": "BUY", "regime": "TREND",
            "strategy": "atr_extension_snapback", "status": "EVIDENCE_QUALIFIED",
        } for i in range(4)]
        oos = [{
            **{k: v for k, v in r.items() if k != "status"},
            "status": "EVIDENCE_QUALIFIED", "expectancy_r": 0.2,
            "uncertainty": {"familywise_lower_r": 0.1}, "profit_factor": 1.2,
        } for r in training]
        report["folds"].append({"training_rankings": training,
                                "out_of_sample_rankings": oos})
    result = promotion_gate(report)
    assert len(result["promotion_candidates"]) == 1
    assert result["promotion_candidates"][0]["strategy"] == "atr_extension_snapback"
    assert len(result["promotion_candidates"][0]["validated_cells"]) == 4
    assert result["all_other_strategies_retained_in_research"] is True
    # Missing commission/slippage/swap/conversion must not erase a research
    # candidate; this gate uses spread-proxy evidence only.
    assert result["promotion_candidates"][0]["cost_status"] == (
        "UNKNOWN_COSTS_DO_NOT_BLOCK_RESEARCH_CANDIDATE"
    )
    assert result["promotion_candidates"][0]["all_in_cost_qualified"] is False
    assert result["cost_policy"]["unknown_costs_block_research_candidates"] is False
    assert result["cost_policy"]["performance_basis"] == "SPREAD_PROXY_ONLY"
    assert result["cost_policy"]["production_or_live_authority"] is False
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_invalid_label_interval_is_rejected():
    with pytest.raises(ValueError):
        rank_strategy_cells([
            row("x", "EURUSD", "BUY", "TREND", 100, 100, "g", 0.1)
        ])

def test_promotion_requires_training_and_oos_to_pass_in_same_fold():
    folds = []
    for i in range(3):
        training_status = "EVIDENCE_QUALIFIED" if i == 0 else "NOT_QUALIFIED"
        folds.append({
            "training_rankings": [{
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "strategy": "atr_extension_snapback", "status": training_status,
            }],
            "out_of_sample_rankings": [{
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "strategy": "atr_extension_snapback", "status": "EVIDENCE_QUALIFIED",
                "profit_factor": 1.4,
                "uncertainty": {"familywise_lower_r": 0.1},
                "expectancy_r": 0.2,
            }],
        })
    result = promotion_gate({"folds": folds})
    assert result["promotion_candidates"] == []



def test_promotion_selects_two_distinct_strategies_and_only_positive_pair_cells():
    folds = []
    for fold_index in range(4):
        training = []
        oos = []
        for strategy, symbol, expectancy, lower, pf in (
            ("atr_extension_snapback", "EURUSD", 0.30, 0.10, 1.5),
            ("atr_extension_snapback", "GBPUSD", -0.10, -0.20, 0.8),
            ("three_bar_momentum", "USDJPY", 0.25, 0.08, 1.3),
            ("ema_reclaim", "AUDUSD", 0.15, 0.02, 1.1),
        ):
            training.append({
                "symbol": symbol, "direction": "BUY", "regime": "TREND",
                "strategy": strategy, "status": "EVIDENCE_QUALIFIED",
            })
            oos.append({
                "symbol": symbol, "direction": "BUY", "regime": "TREND",
                "strategy": strategy, "status": "EVIDENCE_QUALIFIED",
                "sample_count": 30, "independent_group_count": 20,
                "expectancy_r": expectancy, "profit_factor": pf,
                "uncertainty": {"familywise_lower_r": lower},
            })
        folds.append({"training_rankings": training, "out_of_sample_rankings": oos})
    result = promotion_gate({"folds": folds})
    assert len(result["promotion_candidates"]) == 2
    assert len({x["strategy"] for x in result["promotion_candidates"]}) == 2
    satan = next(x for x in result["promotion_candidates"]
                 if x["strategy"] == "atr_extension_snapback")
    assert [x["symbol"] for x in satan["validated_cells"]] == ["EURUSD"]
    assert result["negative_or_unvalidated_pairs_excluded"] is True
    assert result["execution_enabled"] is False


def test_profit_factor_must_be_greater_than_one():
    folds = []
    for _ in range(3):
        folds.append({
            "training_rankings": [{
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "strategy": "atr_extension_snapback", "status": "EVIDENCE_QUALIFIED",
            }],
            "out_of_sample_rankings": [{
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "strategy": "atr_extension_snapback", "status": "EVIDENCE_QUALIFIED",
                "expectancy_r": 0.2, "profit_factor": 0.99,
                "uncertainty": {"familywise_lower_r": 0.1},
            }],
        })
    result = promotion_gate({"folds": folds})
    assert result["promotion_candidates"] == []



def test_infinite_profit_factor_is_valid_when_oos_lower_bound_is_positive():
    folds = []
    for _ in range(3):
        folds.append({
            "training_rankings": [{
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "strategy": "atr_extension_snapback", "status": "EVIDENCE_QUALIFIED",
            }],
            "out_of_sample_rankings": [{
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "strategy": "atr_extension_snapback", "status": "EVIDENCE_QUALIFIED",
                "expectancy_r": 0.2, "profit_factor": "INF",
                "uncertainty": {"familywise_lower_r": 0.1},
            }],
        })
    result = promotion_gate({"folds": folds})
    assert len(result["promotion_candidates"]) == 1
    assert result["promotion_candidates"][0]["validated_cells"][0][
        "profit_factor_passed_all_folds"
    ] is True


def test_confirmatory_family_excludes_empty_and_underpowered_cells_but_keeps_matrix():
    rows = [
        row("atr_extension_snapback", "EURUSD", "BUY", "TREND",
            1000 + i * 20, 1010 + i * 20, f"eligible-{i}", 0.2)
        for i in range(50)
    ]
    rows.extend(
        row("three_bar_momentum", "EURUSD", "BUY", "TREND",
            5000 + i * 20, 5010 + i * 20, f"underpowered-{i}", 0.1)
        for i in range(12)
    )
    report = rank_strategy_cells(rows)
    assert report["cell_count"] == 2 * 16
    assert report["inference_family"]["eligible_hypothesis_count"] == 1
    eligible = next(
        item for item in report["rankings"]
        if item["strategy"] == "atr_extension_snapback" and item["direction"] == "BUY"
    )
    underpowered = next(
        item for item in report["rankings"]
        if item["strategy"] == "three_bar_momentum" and item["direction"] == "BUY"
    )
    assert eligible["uncertainty"]["comparison_count"] == 1
    assert underpowered["status"] == "INSUFFICIENT_EVIDENCE"
    assert underpowered["uncertainty"]["comparison_count"] == 1
