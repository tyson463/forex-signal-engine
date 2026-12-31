import pytest

from research_model import (
    evaluate_supervised_walk_forward,
    fit_weighted_logistic,
    predict_probability,
)


NUMERIC = (
    "atr_price", "atr_fast_to_slow_ratio", "ema_separation_atr",
    "ema20_slope_5bar_atr", "directional_efficiency_10bar", "rsi14",
    "close_position_20bar_range", "body_to_range", "upper_wick_to_range",
    "lower_wick_to_range", "utc_hour", "utc_weekday",
)


def sample(i, *, direction=None, target=None, group=None, timestamp=None, label_end=None):
    direction = direction or ("BUY" if i % 2 == 0 else "SELL")
    target = (1 if direction == "BUY" else 0) if target is None else target
    features = {name: float((i % 13) + j / 10) for j, name in enumerate(NUMERIC)}
    features.update({
        "candle_direction": "UP" if i % 2 == 0 else "DOWN",
        "candidate_direction": direction,
        "candidate_strategy": "trend" if i % 3 else "reversion",
        "market_regime": "TREND" if i % 4 else "RANGE",
    })
    return {
        "features": features, "target": target,
        "net_r": 0.2 if target else -0.1,
        "cluster_sample_weight": 1.0,
        "independence_group": group or f"g-{i}",
        "entry_timestamp": timestamp if timestamp is not None else 1000 + i * 100,
        "label_end_timestamp": label_end if label_end is not None else 1030 + i * 100,
        "symbol": "EURUSD", "strategy": "trend",
    }


def test_weighted_logistic_fit_is_deterministic_and_predicts_bounded_probability():
    rows = [sample(i) for i in range(100)]
    first = fit_weighted_logistic(rows)
    second = fit_weighted_logistic(rows)
    assert first["coefficients"] == second["coefficients"]
    probability = predict_probability(first, sample(102)["features"])
    assert 0.0 < probability < 1.0
    assert first["research_only"] is True
    assert first["orders_submitted"] is False


def test_unknown_categories_are_handled_without_refitting_vocabulary():
    rows = [sample(i) for i in range(80)]
    model = fit_weighted_logistic(rows)
    future = sample(81)["features"]
    future["candidate_strategy"] = "never-seen-in-training"
    assert 0.0 < predict_probability(model, future) < 1.0
    assert "candidate_strategy=__UNKNOWN__" in model["columns"]


def test_walk_forward_purges_training_labels_that_reach_validation_start():
    rows = [sample(i) for i in range(240)]
    result = evaluate_supervised_walk_forward(
        rows, folds=3, min_train_groups=30, min_validation_groups=10,
        embargo_seconds=60,
    )
    scored = [fold for fold in result["folds"] if fold["status"] == "SCORED"]
    assert len(scored) == 3
    for fold in scored:
        assert fold["train_validation_group_overlap"] == 0
        assert fold["train_label_purge_cutoff"] == fold["validation_start"] - 60
        assert fold["model"]["sample_count"] == fold["validation_rows"]
        assert "direction_only_baseline" in fold
        assert "majority_baseline" in fold
        assert "strategy_regime_direction_baseline" in fold
        assert set(fold["model_by_direction"]) == {"BUY", "SELL"}
    assert result["research_only"] is True
    assert result["orders_submitted"] is False


def test_insufficient_independent_history_does_not_claim_training():
    result = evaluate_supervised_walk_forward(
        [sample(i) for i in range(10)], folds=3,
        min_train_groups=48, min_validation_groups=12,
    )
    assert result["status"] == "INSUFFICIENT_INDEPENDENT_SAMPLES"
    assert result["training_performed"] is False
    assert result["promotion_eligible"] is False


def test_cluster_weights_are_used_and_invalid_weights_rejected():
    rows = [sample(i) for i in range(80)]
    rows[0]["cluster_sample_weight"] = 0.0
    with pytest.raises(ValueError):
        fit_weighted_logistic(rows)


def test_walk_forward_purges_entire_shared_market_cluster():
    rows = [sample(i) for i in range(240)]
    rows[0]["independence_group"] = "cross-boundary-market-block"
    rows[120]["independence_group"] = "cross-boundary-market-block"
    result = evaluate_supervised_walk_forward(
        rows, folds=3, min_train_groups=30, min_validation_groups=10,
        embargo_seconds=60,
    )
    first = next(fold for fold in result["folds"] if fold["fold"] == 1)
    assert first["status"] == "SCORED"
    assert first["purged_shared_cluster_count"] == 1
    assert first["train_validation_group_overlap"] == 0
    assert result["promotion_eligible"] is False
    assert result["requires_external_validation"] is True


def test_model_refuses_training_when_one_outcome_has_too_few_independent_groups():
    rows = [sample(i) for i in range(240)]
    for row in rows:
        row["target"] = 0
    for index in (0, 2, 4):
        rows[index]["target"] = 1
    result = evaluate_supervised_walk_forward(
        rows, folds=3, min_train_groups=30, min_validation_groups=10,
        min_class_groups=8, embargo_seconds=60,
    )
    assert result["training_performed"] is False
    assert result["status"] == "INSUFFICIENT_INDEPENDENT_SAMPLES"
    assert all(fold["status"] == "INSUFFICIENT_CLASS_DIVERSITY" for fold in result["folds"])



def test_probability_selection_reports_return_per_independent_group_and_coverage():
    from research_model import _selection_metrics, _probability_selection_report

    rows = [
        {"independence_group": "block-a", "net_r": 0.4,
         "features": {"candidate_direction": "BUY"}},
        {"independence_group": "block-a", "net_r": -0.2,
         "features": {"candidate_direction": "SELL"}},
        {"independence_group": "block-b", "net_r": -0.5,
         "features": {"candidate_direction": "SELL"}},
        {"independence_group": "block-c", "net_r": 0.8,
         "features": {"candidate_direction": "BUY"}},
    ]
    result = _selection_metrics(rows, [0.9, 0.8, 0.4, 0.7], threshold=0.7)
    assert result["selected_candidate_count"] == 3
    assert result["selected_independent_group_count"] == 2
    assert result["validation_independent_group_count"] == 3
    assert result["independent_group_coverage"] == pytest.approx(2 / 3)
    # Correlated rows in block-a count as one block with mean +0.1R.
    assert result["mean_net_r_per_selected_group"] == pytest.approx(0.45)
    assert result["positive_group_rate"] == 1.0
    assert result["orders_submitted"] is False

    report = _probability_selection_report(rows, [0.9, 0.8, 0.4, 0.7])
    assert report["overall"][0]["selected_candidate_count"] == 4
    assert report["by_direction"]["BUY"][0]["selected_candidate_count"] == 2
    assert report["by_direction"]["SELL"][0]["selected_candidate_count"] == 2



@pytest.mark.parametrize("weight", [float("nan"), float("inf"), -float("inf"), True])
def test_weighted_logistic_rejects_nonfinite_or_boolean_cluster_weights(weight):
    rows = [sample(i) for i in range(80)]
    rows[0]["cluster_sample_weight"] = weight
    with pytest.raises(ValueError):
        fit_weighted_logistic(rows)


@pytest.mark.parametrize("kwargs", [
    {"epochs": 0},
    {"epochs": True},
    {"learning_rate": 0},
    {"learning_rate": float("nan")},
    {"l2": -0.1},
    {"l2": float("inf")},
])
def test_weighted_logistic_rejects_invalid_optimizer_configuration(kwargs):
    with pytest.raises(ValueError):
        fit_weighted_logistic([sample(i) for i in range(80)], **kwargs)


def test_weighted_logistic_rejects_boolean_targets():
    rows = [sample(i) for i in range(80)]
    rows[0]["target"] = True
    with pytest.raises(ValueError):
        fit_weighted_logistic(rows)

    
def test_probability_selection_reports_spread_stress_without_changing_selection():
    from research_model import _probability_selection_report

    rows = [
        {"independence_group": "block-a", "net_r": 0.5,
         "stress_net_r_1_5x_spread": 0.3, "stress_net_r_2x_spread": 0.1,
         "features": {"candidate_direction": "BUY"}},
        {"independence_group": "block-b", "net_r": -0.1,
         "stress_net_r_1_5x_spread": -0.3, "stress_net_r_2x_spread": -0.5,
         "features": {"candidate_direction": "SELL"}},
    ]
    report = _probability_selection_report(rows, [0.9, 0.8])
    base = report["overall"][0]
    stress_15 = report["cost_sensitivity"]["spread_1_5x"]["overall"][0]
    stress_2 = report["cost_sensitivity"]["spread_2x"]["overall"][0]
    assert base["selected_candidate_count"] == stress_15["selected_candidate_count"] == 2
    assert stress_15["mean_net_r_per_selected_group"] == pytest.approx(0.0)
    assert stress_2["mean_net_r_per_selected_group"] == pytest.approx(-0.2)
    assert stress_2["return_data_available"] is True
    assert report["orders_submitted"] is False


def test_probability_selection_marks_missing_stress_data_unavailable():
    from research_model import _probability_selection_report

    rows = [{"independence_group": "block-a", "net_r": 0.2,
             "features": {"candidate_direction": "BUY"}}]
    report = _probability_selection_report(rows, [0.9])
    assert report["cost_sensitivity"]["spread_1_5x"]["overall"][0]["return_data_available"] is False



def test_held_out_metrics_include_weighted_reliability_and_calibration_error():
    from research_model import _metrics

    rows = [
        {**sample(0), "target": 1, "cluster_sample_weight": 0.5},
        {**sample(1), "target": 0, "cluster_sample_weight": 0.5},
    ]
    result = _metrics(rows, [0.8, 0.2])
    calibration = result["calibration"]
    assert calibration["expected_calibration_error"] == pytest.approx(0.2)
    assert calibration["maximum_bin_calibration_gap"] == pytest.approx(0.2)
    assert sum(item["weight"] for item in calibration["reliability_bins"]) == pytest.approx(1.0)
    assert calibration["interpretation"] == "HELD_OUT_DIAGNOSTIC_NOT_A_CALIBRATED_EXECUTION_CONFIDENCE"


def test_feature_distribution_shift_flags_unseen_categories_and_large_mean_shift():
    from research_model import _distribution_shift_report

    train = [sample(i) for i in range(40)]
    validation = [sample(i + 100) for i in range(20)]
    for row in validation:
        row["features"]["atr_price"] = 100.0
        row["features"]["candidate_strategy"] = "unseen_strategy"
    result = _distribution_shift_report(train, validation)
    assert result["shift_detected"] is True
    assert result["status"] == "SHIFT_FLAGGED"
    assert result["categorical_unseen_rate"]["candidate_strategy"] == 1.0
    assert result["maximum_numeric_mean_shift"] >= 1.0



def test_platt_calibrator_fits_on_independent_calibration_groups_only():
    from research_model import _fit_platt_calibrator, _apply_platt_calibrator

    rows = [sample(i, target=1 if i % 2 == 0 else 0) for i in range(24)]
    raw = [0.8 if row["target"] == 1 else 0.2 for row in rows]
    calibrator = _fit_platt_calibrator(rows, raw)
    assert calibrator["status"] == "PLATT_CALIBRATOR_FIT"
    calibrated = _apply_platt_calibrator(calibrator, [0.8, 0.2])
    assert calibrated[0] > 0.8
    assert calibrated[1] < 0.2
    assert calibrator["calibration_groups"] == 24


def test_walk_forward_calibration_uses_a_separate_inner_time_window():
    rows = [sample(i) for i in range(360)]
    result = evaluate_supervised_walk_forward(
        rows, folds=3, min_train_groups=30, min_validation_groups=10,
        min_class_groups=8, embargo_seconds=30,
    )
    scored = [fold for fold in result["folds"] if fold["status"] == "SCORED"]
    assert scored
    first = scored[0]
    assert first["calibration_model"]["status"] == "PLATT_CALIBRATOR_FIT"
    assert first["calibration_model"]["calibration_start"] < first["validation_start"]
    assert first["calibrated_model"] is not None
    assert first["calibrated_model"]["calibration"]["interpretation"] == "HELD_OUT_DIAGNOSTIC_NOT_A_CALIBRATED_EXECUTION_CONFIDENCE"



def test_robust_multivariate_shift_detects_joint_correlation_change():
    from multivariate_shift import FEATURES, robust_multivariate_shift

    training = []
    validation = []
    for i in range(80):
        row = sample(i)
        value = float((i % 17) - 8)
        for name in FEATURES:
            row["features"][name] = value
        training.append(row)
        future = sample(i + 200)
        for name in FEATURES:
            future["features"][name] = value
        # Same marginal values, but reverse one feature's relationship to the
        # remaining features: a univariate mean screen cannot see this change.
        future["features"][FEATURES[-1]] = -value
        validation.append(future)

    report = robust_multivariate_shift(training, validation)
    assert report["joint_shift_flagged"] is True
    assert report["robust_covariance_shape_distance"] >= report["shape_threshold"]
    assert report["research_only"] is True
    assert report["orders_submitted"] is False


def test_robust_multivariate_shift_uses_training_scale_and_handles_insufficient_data():
    from multivariate_shift import robust_multivariate_shift

    assert robust_multivariate_shift([], [sample(1)])["status"] == "INSUFFICIENT_DATA"
    training = [sample(i) for i in range(80)]
    validation = [sample(i + 300) for i in range(30)]
    report = robust_multivariate_shift(training, validation)
    assert report["feature_count"] == len(NUMERIC)
    assert report["training_rows"] == 80
    assert report["validation_rows"] == 30
    assert "Heuristic drift screen" in report["warning"]
