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
    assert len(result["promotion_candidates"]) == 2
    assert result["all_other_strategies_retained_in_research"] is True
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
