import pytest

from specialist_strategy_discovery import (
    discover_specialists,
    validate_specialist_assignments,
)


def sample(strategy, symbol, direction, regime, session, exit_profile,
           value, group):
    return {
        "strategy": strategy, "strategy_version": "v1", "symbol": symbol, "direction": direction,
        "regime": regime, "session": session, "exit_profile": exit_profile,
        "net_r": value, "independence_group": group,
    }


def test_discovery_selects_best_strategy_per_full_symbol_context_cell():
    rows = []
    for i in range(40):
        rows.append(sample("specialist-a", "EURUSD", "BUY", "TREND",
                           "LONDON", "TRAIL", 0.8, f"a-{i}"))
        rows.append(sample("specialist-b", "EURUSD", "BUY", "TREND",
                           "LONDON", "TRAIL", -0.3, f"b-{i}"))
        rows.append(sample("specialist-b", "USDJPY", "SELL", "RANGE",
                           "NY", "FIXED", 0.7, f"c-{i}"))
    result = discover_specialists(rows, min_trades=30, min_independent_clusters=30)
    assignments = {(r["symbol"], r["direction"]): r["strategy"]
                   for r in result["candidate_cells"]}
    assert assignments == {("EURUSD", "BUY"): "specialist-a",
                           ("USDJPY", "SELL"): "specialist-b"}
    failed = [r for r in result["strategy_cell_results"]
              if r["strategy"] == "specialist-b" and r["symbol"] == "EURUSD"]
    assert failed[0]["status"] == "EXCLUDE_THIS_CELL"
    assert result["orders_submitted"] is False


def test_weak_symbol_cell_does_not_globally_disable_strategy():
    rows = []
    for i in range(40):
        rows.append(sample("multi-pair", "EURUSD", "BUY", "TREND",
                           "LONDON", "TRAIL", 0.7, f"eur-{i}"))
        rows.append(sample("multi-pair", "GBPUSD", "BUY", "TREND",
                           "LONDON", "TRAIL", -0.5, f"gbp-{i}"))
    result = discover_specialists(rows, min_trades=30, min_independent_clusters=30)
    states = {(r["symbol"], r["status"]) for r in result["strategy_cell_results"]}
    assert ("EURUSD", "RESEARCH_CANDIDATE") in states
    assert ("GBPUSD", "EXCLUDE_THIS_CELL") in states
    assert len(result["candidate_cells"]) == 1


def test_correlated_rows_do_not_fake_independent_sample_size():
    rows = [sample("trend", "EURUSD", "BUY", "TREND", "LONDON",
                   "FIXED", 1.0, "same-market-event") for _ in range(100)]
    result = discover_specialists(rows, min_trades=30, min_independent_clusters=30)
    assert result["strategy_cell_results"][0]["independent_cluster_count"] == 1
    assert result["strategy_cell_results"][0]["status"] == "INSUFFICIENT_EVIDENCE"


def test_holdout_failure_is_limited_to_exact_specialist_cell():
    training = [
        sample("trend", "EURUSD", "BUY", "TREND", "LONDON", "TRAIL",
               0.8, f"train-{i}") for i in range(40)
    ]
    validation = [
        sample("trend", "EURUSD", "BUY", "TREND", "LONDON", "TRAIL",
               -0.5, f"test-{i}") for i in range(40)
    ]
    result = validate_specialist_assignments(
        training, validation, min_trades=30, min_independent_clusters=30
    )
    assert result["validation_results"][0]["status"] == "FAILED_VALIDATION_FOR_THIS_CELL"
    assert result["validation_results"][0]["execution_enabled"] is False
    assert result["validated_specialist_cells"] == []
    assert len(result["failed_validation_cells"]) == 1
    assert result["policy"] == "holdout_only; failed_cells_do_not_disable_strategy_elsewhere"


def test_unknown_independence_provenance_is_one_cluster():
    rows = [sample("trend", "EURUSD", "BUY", "TREND", "LONDON",
                   "FIXED", 0.5, None) for _ in range(50)]
    result = discover_specialists(rows, min_trades=30, min_independent_clusters=30)
    assert result["strategy_cell_results"][0]["independent_cluster_count"] == 1


def test_invalid_direction_is_rejected():
    with pytest.raises(ValueError):
        discover_specialists([
            sample("trend", "EURUSD", "LONG", "TREND", "LONDON",
                   "FIXED", 0.5, "block")
        ])



def test_holdout_thresholds_are_independent_of_training_discovery_thresholds():
    training = [
        sample("trend", "EURUSD", "BUY", "TREND", "LONDON", "TRAIL",
               0.8, f"train-{i}") for i in range(35)
    ]
    validation = [
        sample("trend", "EURUSD", "BUY", "TREND", "LONDON", "TRAIL",
               0.7, f"test-{i}") for i in range(10)
    ]
    result = validate_specialist_assignments(
        training, validation,
        min_trades=30, min_independent_clusters=30,
        validation_min_trades=8, validation_min_independent_clusters=8,
    )
    assert result["training_candidate_count"] == 1
    assert result["validation_results"][0]["status"] == "VALIDATED_FOR_THIS_CELL"
    assert len(result["validated_specialist_cells"]) == 1


def test_strategy_versions_are_compared_without_overwriting_the_original():
    rows = []
    for i in range(40):
        original = sample("trend-family", "EURUSD", "BUY", "TREND",
                          "LONDON", "fixed_1_5r", -0.4, f"orig-{i}")
        evolved = sample("trend-family", "EURUSD", "BUY", "TREND",
                         "LONDON", "fixed_1_5r", 0.8, f"evolved-{i}")
        evolved["strategy_version"] = "v2-experimental"
        rows.extend((original, evolved))
    result = discover_specialists(rows, min_trades=30, min_independent_clusters=30)
    assert len(result["candidate_cells"]) == 1
    assert result["candidate_cells"][0]["strategy"] == "trend-family"
    assert result["candidate_cells"][0]["strategy_version"] == "v2-experimental"
    assert {row["strategy_version"] for row in result["strategy_cell_results"]} == {"v1", "v2-experimental"}


def test_candidate_without_holdout_data_is_unverified_not_selected():
    training = [
        sample("trend", "EURUSD", "BUY", "TREND", "LONDON", "TRAIL",
               0.8, f"train-{i}") for i in range(40)
    ]
    result = validate_specialist_assignments(
        training, [], min_trades=30, min_independent_clusters=30
    )
    assert result["unseen_candidate_cells"] == 1
    assert len(result["unverified_candidate_cells"]) == 1
    assert result["validated_specialist_cells"] == []



def test_pair_direction_regime_scope_pools_sessions_and_exit_profiles():
    rows = []
    for i in range(40):
        rows.append(sample(
            "specialist-a", "EURUSD", "BUY", "TREND",
            "LONDON" if i % 2 else "NEW_YORK",
            "TRAIL" if i % 4 else "FIXED",
            0.6, f"group-{i}",
        ))

    # The default remains the stricter full-context partition.
    legacy = discover_specialists(
        rows, min_trades=30, min_independent_clusters=30
    )
    assert legacy["candidate_cells"] == []
    assert legacy["cell_fields"] == [
        "symbol", "direction", "regime", "session", "exit_profile"
    ]

    scoped = discover_specialists(
        rows, min_trades=30, min_independent_clusters=30,
        cell_fields=("symbol", "direction", "regime"),
    )
    assert len(scoped["candidate_cells"]) == 1
    assert scoped["cell_fields"] == ["symbol", "direction", "regime"]
    assert scoped["candidate_cells"][0]["strategy"] == "specialist-a"
    assert "session" not in scoped["candidate_cells"][0]
    assert "exit_profile" not in scoped["candidate_cells"][0]


def test_pair_direction_regime_scope_is_used_consistently_in_holdout():
    training = [
        sample(
            "specialist-a", "EURUSD", "BUY", "TREND",
            "LONDON" if i % 2 else "NEW_YORK",
            "TRAIL" if i % 4 else "FIXED",
            0.6, f"train-{i}",
        )
        for i in range(40)
    ]
    validation = [
        sample(
            "specialist-a", "EURUSD", "BUY", "TREND",
            "LONDON" if i % 2 else "NEW_YORK",
            "TRAIL" if i % 4 else "FIXED",
            0.5, f"holdout-{i}",
        )
        for i in range(25)
    ]
    result = validate_specialist_assignments(
        training, validation,
        min_trades=30, min_independent_clusters=30,
        validation_min_trades=20, validation_min_independent_clusters=15,
        cell_fields=("symbol", "direction", "regime"),
    )
    assert result["training_candidate_count"] == 1
    assert result["cell_fields"] == ["symbol", "direction", "regime"]
    assert result["validation_results"][0]["status"] == "VALIDATED_FOR_THIS_CELL"
    assert result["validated_specialist_cells"][0]["symbol"] == "EURUSD"
