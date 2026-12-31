"""Research-only, leakage-aware weighted logistic model for candidate outcomes.

This module never connects to a broker or submits orders. Every preprocessing
statistic and category vocabulary is learned from the training fold only.
"""
from __future__ import annotations

from math import exp, isfinite, log, sqrt

from multivariate_shift import robust_multivariate_shift


_NUMERIC = (
    "atr_price", "atr_fast_to_slow_ratio", "ema_separation_atr",
    "ema20_slope_5bar_atr", "directional_efficiency_10bar", "rsi14",
    "close_position_20bar_range", "body_to_range", "upper_wick_to_range",
    "lower_wick_to_range", "utc_hour", "utc_weekday",
)
_CATEGORICAL = (
    "candle_direction", "candidate_direction", "candidate_strategy",
    "market_regime",
)


def _sigmoid(value):
    if value >= 0:
        z = exp(-min(value, 700.0))
        return 1.0 / (1.0 + z)
    z = exp(max(value, -700.0))
    return z / (1.0 + z)


def _logit(p):
    p = min(max(p, 1e-9), 1.0 - 1e-9)
    return log(p / (1.0 - p))


def _prepare_training(rows):
    means, scales = {}, {}
    categories = {}
    for name in _NUMERIC:
        values = [float(row["features"][name]) for row in rows]
        if not all(isfinite(v) for v in values):
            raise ValueError("numeric training features must be finite")
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / max(len(values), 1)
        means[name] = mean
        scales[name] = sqrt(variance) or 1.0
    for name in _CATEGORICAL:
        categories[name] = tuple(sorted({
            str(row["features"][name]) for row in rows
        }))
    columns = ["intercept"]
    columns.extend(_NUMERIC)
    for name in _CATEGORICAL:
        columns.extend(f"{name}={value}" for value in categories[name])
        columns.append(f"{name}=__UNKNOWN__")
    return means, scales, categories, columns


def _vector(features, means, scales, categories):
    values = [1.0]
    for name in _NUMERIC:
        value = float(features[name])
        if not isfinite(value):
            raise ValueError("model features must be finite")
        values.append((value - means[name]) / scales[name])
    for name in _CATEGORICAL:
        value = str(features[name])
        known = categories[name]
        values.extend(1.0 if value == item else 0.0 for item in known)
        values.append(1.0 if value not in known else 0.0)
    return values


def fit_weighted_logistic(rows, *, learning_rate=0.08, epochs=900, l2=0.02, progress_callback=None):
    """Fit deterministic weighted logistic regression; expects training rows only."""
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValueError("training rows must be a non-empty list")
    if isinstance(epochs, bool) or not isinstance(epochs, int) or epochs < 1:
        raise ValueError("epochs must be a positive integer")
    for name, value in (("learning_rate", learning_rate), ("l2", l2)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"{name} must be finite")
    if learning_rate <= 0 or l2 < 0:
        raise ValueError("learning_rate must be positive and l2 non-negative")
    if any(isinstance(row.get("target"), bool) or row.get("target") not in (0, 1) for row in rows):
        raise ValueError("targets must be integer 0 or 1")
    for row in rows:
        weight = row.get("cluster_sample_weight", 0)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ValueError("every sample needs a finite positive cluster weight")
        if not isfinite(float(weight)) or float(weight) <= 0:
            raise ValueError("every sample needs a finite positive cluster weight")
    means, scales, categories, columns = _prepare_training(rows)
    x = [_vector(row["features"], means, scales, categories) for row in rows]
    y = [float(row["target"]) for row in rows]
    weights = [float(row["cluster_sample_weight"]) for row in rows]
    total_weight = sum(weights)
    prevalence = sum(w * target for w, target in zip(weights, y)) / total_weight
    beta = [0.0] * len(columns)
    beta[0] = _logit(prevalence)
    for epoch in range(epochs):
        gradient = [0.0] * len(beta)
        for vector, target, weight in zip(x, y, weights):
            error = (_sigmoid(sum(a * b for a, b in zip(beta, vector))) - target)
            for j, value in enumerate(vector):
                gradient[j] += weight * error * value / total_weight
        for j in range(1, len(beta)):
            gradient[j] += l2 * beta[j]
        beta = [b - learning_rate * g for b, g in zip(beta, gradient)]
        if progress_callback is not None and (
            (epoch + 1) % 25 == 0 or epoch + 1 == epochs
        ):
            progress_callback(f"supervised_training_epoch_{epoch + 1}_of_{epochs}")
    return {
        "coefficients": beta, "columns": columns, "means": means,
        "scales": scales, "categories": categories,
        "weighted_prevalence": prevalence,
        "training_rows": len(rows),
        "training_groups": len({row["independence_group"] for row in rows}),
        "research_only": True, "orders_submitted": False,
    }


def predict_probability(model, features):
    vector = _vector(features, model["means"], model["scales"], model["categories"])
    return _sigmoid(sum(a * b for a, b in zip(model["coefficients"], vector)))


def _calibration_diagnostics(rows, probabilities, *, bins=10):
    """Weighted reliability bins and expected calibration error on held-out rows."""
    if len(rows) != len(probabilities):
        raise ValueError("rows and probabilities must have equal length")
    if isinstance(bins, bool) or not isinstance(bins, int) or bins < 2:
        raise ValueError("bins must be an integer >= 2")
    buckets = [[] for _ in range(bins)]
    for row, probability in zip(rows, probabilities):
        p = float(probability)
        if not isfinite(p) or not 0.0 <= p <= 1.0:
            raise ValueError("probabilities must be finite values between zero and one")
        weight = float(row.get("cluster_sample_weight", 1.0))
        if not isfinite(weight) or weight <= 0:
            raise ValueError("calibration weights must be finite and positive")
        index = min(bins - 1, int(p * bins))
        buckets[index].append((p, int(row["target"]), weight))
    total_weight = sum(item[2] for bucket in buckets for item in bucket)
    reliability = []
    ece = 0.0
    max_gap = 0.0
    for index, bucket in enumerate(buckets):
        weight = sum(item[2] for item in bucket)
        if not weight:
            reliability.append({
                "bin": index, "lower": index / bins, "upper": (index + 1) / bins,
                "weight": 0.0, "mean_probability": None, "observed_rate": None,
            })
            continue
        mean_probability = sum(p * w for p, _, w in bucket) / weight
        observed_rate = sum(y * w for _, y, w in bucket) / weight
        gap = abs(mean_probability - observed_rate)
        ece += weight / total_weight * gap
        max_gap = max(max_gap, gap)
        reliability.append({
            "bin": index, "lower": index / bins, "upper": (index + 1) / bins,
            "weight": round(weight, 8),
            "mean_probability": round(mean_probability, 8),
            "observed_rate": round(observed_rate, 8),
            "absolute_calibration_gap": round(gap, 8),
        })
    return {
        "bin_count": bins, "expected_calibration_error": round(ece, 8),
        "maximum_bin_calibration_gap": round(max_gap, 8),
        "reliability_bins": reliability,
        "interpretation": "HELD_OUT_DIAGNOSTIC_NOT_A_CALIBRATED_EXECUTION_CONFIDENCE",
    }


def _distribution_shift_report(training_rows, validation_rows):
    """Detect large feature-distribution changes without using validation to fit."""
    if not training_rows or not validation_rows:
        return {"status": "INSUFFICIENT_DATA", "shift_detected": None}
    numeric = {}
    for name in _NUMERIC:
        train = [float(row["features"][name]) for row in training_rows]
        valid = [float(row["features"][name]) for row in validation_rows]
        mean = sum(train) / len(train)
        variance = sum((value - mean) ** 2 for value in train) / len(train)
        scale = sqrt(variance) or 1.0
        valid_mean = sum(valid) / len(valid)
        z_shift = abs(valid_mean - mean) / scale
        numeric[name] = round(z_shift, 8)
    categorical = {}
    for name in _CATEGORICAL:
        known = {str(row["features"][name]) for row in training_rows}
        unknown = sum(str(row["features"][name]) not in known for row in validation_rows)
        categorical[name] = round(unknown / len(validation_rows), 8)
    maximum_shift = max(numeric.values(), default=0.0)
    maximum_unknown = max(categorical.values(), default=0.0)
    return {
        "status": "SHIFT_FLAGGED" if maximum_shift >= 1.0 or maximum_unknown > 0.10 else "NO_SIMPLE_SHIFT_FLAG",
        "shift_detected": bool(maximum_shift >= 1.0 or maximum_unknown > 0.10),
        "numeric_mean_shift_in_training_standard_deviations": numeric,
        "categorical_unseen_rate": categorical,
        "maximum_numeric_mean_shift": round(maximum_shift, 8),
        "maximum_categorical_unseen_rate": round(maximum_unknown, 8),
        "warning": "Marginal drift screen only; joint movement is assessed separately.",
        "multivariate": robust_multivariate_shift(training_rows, validation_rows),
    }


def _fit_platt_calibrator(rows, probabilities, *, epochs=600, learning_rate=0.05, l2=0.01):
    """Fit a one-dimensional Platt scaler on a separate chronological calibration set."""
    if len(rows) != len(probabilities) or not rows:
        raise ValueError("calibration rows and probabilities must be non-empty and aligned")
    if any(int(row["target"]) not in (0, 1) for row in rows):
        raise ValueError("calibration targets must be binary")
    groups = {row["independence_group"] for row in rows}
    class_groups = {
        label: len({row["independence_group"] for row in rows if int(row["target"]) == label})
        for label in (0, 1)
    }
    if len(groups) < 8 or min(class_groups.values()) < 3:
        return {
            "status": "INSUFFICIENT_INDEPENDENT_CALIBRATION_GROUPS",
            "calibration_rows": len(rows), "calibration_groups": len(groups),
            "calibration_class_groups": class_groups,
            "parameters": None,
        }
    x = []
    weights = []
    labels = []
    for row, probability in zip(rows, probabilities):
        p = float(probability)
        if not isfinite(p) or not 0.0 <= p <= 1.0:
            raise ValueError("calibration probabilities must be finite and within [0,1]")
        p = min(max(p, 1e-6), 1.0 - 1e-6)
        x.append(log(p / (1.0 - p)))
        labels.append(float(row["target"]))
        weight = float(row.get("cluster_sample_weight", 1.0))
        if not isfinite(weight) or weight <= 0:
            raise ValueError("calibration weights must be finite and positive")
        weights.append(weight)
    total = sum(weights)
    prevalence = sum(w * y for w, y in zip(weights, labels)) / total
    intercept = _logit(prevalence)
    slope = 1.0
    for _ in range(epochs):
        grad_intercept = 0.0
        grad_slope = l2 * slope
        for value, target, weight in zip(x, labels, weights):
            error = _sigmoid(intercept + slope * value) - target
            grad_intercept += weight * error / total
            grad_slope += weight * error * value / total
        intercept -= learning_rate * grad_intercept
        slope -= learning_rate * grad_slope
    if not isfinite(intercept) or not isfinite(slope):
        return {
            "status": "CALIBRATOR_NUMERIC_FAILURE",
            "calibration_rows": len(rows), "calibration_groups": len(groups),
            "calibration_class_groups": class_groups, "parameters": None,
        }
    return {
        "status": "PLATT_CALIBRATOR_FIT",
        "calibration_rows": len(rows), "calibration_groups": len(groups),
        "calibration_class_groups": class_groups,
        "parameters": {"intercept": round(intercept, 10), "slope": round(slope, 10)},
        "fit_method": "WEIGHTED_LOGISTIC_ON_LOGIT_BASE_MODEL_PROBABILITY",
    }


def _apply_platt_calibrator(calibrator, probabilities):
    if calibrator.get("status") != "PLATT_CALIBRATOR_FIT":
        return None
    intercept = float(calibrator["parameters"]["intercept"])
    slope = float(calibrator["parameters"]["slope"])
    return [
        _sigmoid(intercept + slope * log(
            min(max(float(p), 1e-6), 1.0 - 1e-6) /
            (1.0 - min(max(float(p), 1e-6), 1.0 - 1e-6))
        ))
        for p in probabilities
    ]


def _metrics(rows, probabilities):
    if not rows:
        return {"sample_count": 0, "calibration": _calibration_diagnostics([], [])}
    if len(rows) != len(probabilities):
        raise ValueError("rows and probabilities must have equal length")
    weights = [float(row.get("cluster_sample_weight", 1.0)) for row in rows]
    total = sum(weights)
    labels = [int(row["target"]) for row in rows]
    loss = sum(
        w * -(y * log(max(p, 1e-9)) + (1-y) * log(max(1-p, 1e-9)))
        for w, y, p in zip(weights, labels, probabilities)
    ) / total
    brier = sum(w * (p-y)**2 for w, y, p in zip(weights, labels, probabilities)) / total
    thresholded = [int(p >= 0.5) for p in probabilities]
    accuracy = sum(w for w, y, pred in zip(weights, labels, thresholded) if y == pred) / total
    positives = sum(w for w, y in zip(weights, labels) if y == 1)
    negatives = total - positives
    sensitivity = (
        sum(w for w, y, pred in zip(weights, labels, thresholded) if y == 1 and pred == 1) / positives
        if positives else None
    )
    specificity = (
        sum(w for w, y, pred in zip(weights, labels, thresholded) if y == 0 and pred == 0) / negatives
        if negatives else None
    )
    mean_net_r = sum(
        w * float(row.get("net_r", 0.0))
        for w, row in zip(weights, rows)
    ) / total
    return {
        "sample_count": len(rows),
        "independent_group_count": len({row["independence_group"] for row in rows}),
        "weighted_log_loss": loss, "weighted_brier": brier,
        "weighted_accuracy": accuracy,
        "balanced_accuracy": (
            (sensitivity + specificity) / 2
            if sensitivity is not None and specificity is not None else None
        ),
        "observed_sample_mean_net_r": mean_net_r,
        "calibration": _calibration_diagnostics(rows, probabilities),
    }


def _selection_metrics(rows, probabilities, *, threshold, return_field="net_r"):
    """Score confidence-gated candidates by independent market block, not row count."""
    if len(rows) != len(probabilities):
        raise ValueError("rows and probabilities must have equal length")
    if not isfinite(float(threshold)) or not 0.0 <= float(threshold) <= 1.0:
        raise ValueError("threshold must be between zero and one")
    selected = []
    for row, probability in zip(rows, probabilities):
        probability = float(probability)
        if not isfinite(probability) or not 0.0 <= probability <= 1.0:
            raise ValueError("probabilities must be finite values between zero and one")
        if probability >= threshold:
            selected.append(row)
    by_group = {}
    return_candidate_count = 0
    for row in selected:
        group = row.get("independence_group")
        if not isinstance(group, str) or not group:
            raise ValueError("every selected row needs an independence_group")
        if return_field not in row or row[return_field] is None:
            continue
        value = row[return_field]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
            raise ValueError(f"{return_field} must be finite when present")
        by_group.setdefault(group, []).append(float(value))
        return_candidate_count += 1
    cluster_returns = [sum(values) / len(values) for values in by_group.values()]
    positive = sum(value for value in cluster_returns if value > 0)
    negative = -sum(value for value in cluster_returns if value < 0)
    total_rows = len(rows)
    total_groups = len({row["independence_group"] for row in rows})
    selected_groups = len(cluster_returns)
    return {
        "threshold": float(threshold),
        "return_field": return_field,
        "return_data_available": return_candidate_count > 0,
        "selected_return_candidate_count": return_candidate_count,
        "selected_candidate_count": len(selected),
        "validation_candidate_count": total_rows,
        "candidate_coverage": len(selected) / total_rows if total_rows else 0.0,
        "selected_independent_group_count": selected_groups,
        "validation_independent_group_count": total_groups,
        "independent_group_coverage": selected_groups / total_groups if total_groups else 0.0,
        "mean_net_r_per_selected_group": sum(cluster_returns) / selected_groups if selected_groups else None,
        "positive_group_rate": sum(value > 0 for value in cluster_returns) / selected_groups if selected_groups else None,
        "profit_factor_r_by_group": positive / negative if negative > 0 else (None if positive == 0 else "infinite"),
        "profit_factor_by_group": positive / negative if negative > 0 else (None if positive == 0 else "infinite"),
        "research_only": True,
        "orders_submitted": False,
    }


def _probability_selection_report(rows, probabilities):
    """Show the coverage/return trade-off; this is diagnostic, never an execution rule."""
    thresholds = (0.0, 0.5, 0.55, 0.6, 0.65, 0.7)
    overall = [
        _selection_metrics(rows, probabilities, threshold=threshold)
        for threshold in thresholds
    ]
    by_direction = {}
    for direction in ("BUY", "SELL"):
        selected = [
            (row, probability) for row, probability in zip(rows, probabilities)
            if row["features"]["candidate_direction"] == direction
        ]
        by_direction[direction] = [
            _selection_metrics(
                [item[0] for item in selected],
                [item[1] for item in selected],
                threshold=threshold,
            )
            for threshold in thresholds
        ]
    cost_sensitivity = {}
    for label, field in (
        ("spread_1_5x", "stress_net_r_1_5x_spread"),
        ("spread_2x", "stress_net_r_2x_spread"),
    ):
        cost_sensitivity[label] = {
            "overall": [
                _selection_metrics(rows, probabilities, threshold=threshold, return_field=field)
                for threshold in thresholds
            ],
            "by_direction": {},
        }
        for direction in ("BUY", "SELL"):
            selected = [
                (row, probability) for row, probability in zip(rows, probabilities)
                if row["features"]["candidate_direction"] == direction
            ]
            cost_sensitivity[label]["by_direction"][direction] = [
                _selection_metrics(
                    [item[0] for item in selected],
                    [item[1] for item in selected],
                    threshold=threshold, return_field=field,
                )
                for threshold in thresholds
            ]
    return {
        "overall": overall,
        "by_direction": by_direction,
        "cost_sensitivity": cost_sensitivity,
        "interpretation": (
            "Thresholds are research diagnostics only. Compare normal-spread and "
            "1.5x/2x spread-stressed net R per independent market block alongside "
            "candidate and block coverage; no threshold is approved for execution."
        ),
        "research_only": True,
        "orders_submitted": False,
    }


def evaluate_supervised_walk_forward(
    samples, *, folds=3, min_train_groups=48, min_validation_groups=12,
    min_class_groups=8, embargo_seconds=0, progress_callback=None,
):
    """Expanding timestamp folds; purge any training label reaching validation."""
    if not isinstance(samples, (list, tuple)):
        raise ValueError("samples must be a list or tuple")
    if isinstance(embargo_seconds, bool) or not isinstance(embargo_seconds, int) or embargo_seconds < 0:
        raise ValueError("embargo_seconds must be a non-negative integer")
    if isinstance(folds, bool) or not isinstance(folds, int) or folds < 1:
        raise ValueError("folds must be a positive integer")
    for name, value in (
        ("min_train_groups", min_train_groups),
        ("min_validation_groups", min_validation_groups),
        ("min_class_groups", min_class_groups),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    ordered = sorted(samples, key=lambda row: (row["entry_timestamp"], row["symbol"], row["strategy"]))
    timestamps = sorted({int(row["entry_timestamp"]) for row in ordered})
    if len(timestamps) < folds + 2:
        return {"status": "INSUFFICIENT_CHRONOLOGICAL_DATA", "folds": [],
                "training_performed": False, "promotion_eligible": False,
                "research_gate_passed": False, "requires_external_validation": True,
                "research_only": True, "orders_submitted": False}
    # Reserve the first 50% for initial training; divide the remainder into
    # chronological validation windows without shuffling.
    first_validation = max(1, len(timestamps) // 2)
    remaining = timestamps[first_validation:]
    chunk = max(1, len(remaining) // folds)
    reports = []
    for fold_index in range(folds):
        start = fold_index * chunk
        end = len(remaining) if fold_index == folds - 1 else min(len(remaining), start + chunk)
        validation_times = remaining[start:end]
        if not validation_times:
            continue
        validation_start, validation_end = validation_times[0], validation_times[-1]
        cutoff = validation_start - embargo_seconds
        validation = [
            row for row in ordered
            if validation_start <= int(row["entry_timestamp"]) <= validation_end
            and int(row["label_end_timestamp"]) > int(row["entry_timestamp"])
        ]
        # Purge the complete validation cluster from training, not merely the
        # overlapping row. A market block must never vote on both sides.
        validation_groups = {row["independence_group"] for row in validation}
        candidate_train = [
            row for row in ordered
            if int(row["entry_timestamp"]) < validation_start
            and int(row["label_end_timestamp"]) < cutoff
        ]
        candidate_train_groups = {
            row["independence_group"] for row in candidate_train
        }
        purged_shared_cluster_count = len(candidate_train_groups & validation_groups)
        train = [
            row for row in candidate_train
            if row["independence_group"] not in validation_groups
        ]
        train_groups = {row["independence_group"] for row in train}
        train_class_groups = {
            label: len({
                row["independence_group"] for row in train
                if int(row["target"]) == label
            })
            for label in (0, 1)
        }
        if (len(train_groups) < min_train_groups or len(validation_groups) < min_validation_groups):
            reports.append({
                "fold": fold_index + 1, "status": "INSUFFICIENT_INDEPENDENT_SAMPLES",
                "train_rows": len(train), "train_groups": len(train_groups),
                "validation_rows": len(validation), "validation_groups": len(validation_groups),
                "train_class_group_counts": train_class_groups,
            })
            continue
        if any(count < min_class_groups for count in train_class_groups.values()):
            reports.append({
                "fold": fold_index + 1, "status": "INSUFFICIENT_CLASS_DIVERSITY",
                "train_rows": len(train), "train_groups": len(train_groups),
                "validation_rows": len(validation), "validation_groups": len(validation_groups),
                "train_class_group_counts": train_class_groups,
            })
            continue
        # Inner chronological calibration split: the base model never sees
        # calibration outcomes, and neither partition touches the later fold.
        train_times = sorted({int(row["entry_timestamp"]) for row in train})
        calibration_model = {
            "status": "INSUFFICIENT_INNER_CALIBRATION_WINDOW",
            "calibration_rows": 0, "calibration_groups": 0, "parameters": None,
        }
        calibrated_predictions = None
        if len(train_times) >= 5:
            calibration_start_index = max(1, int(len(train_times) * 0.80))
            calibration_start = train_times[calibration_start_index]
            calibration_rows = [
                row for row in train
                if int(row["entry_timestamp"]) >= calibration_start
            ]
            calibration_groups = {row["independence_group"] for row in calibration_rows}
            base_candidates = [
                row for row in train
                if int(row["entry_timestamp"]) < calibration_start
                and int(row["label_end_timestamp"]) < calibration_start - embargo_seconds
                and row["independence_group"] not in calibration_groups
            ]
            base_groups = {row["independence_group"] for row in base_candidates}
            base_class_groups = {
                label: len({row["independence_group"] for row in base_candidates
                            if int(row["target"]) == label})
                for label in (0, 1)
            }
            if (len(base_groups) >= 24 and min(base_class_groups.values()) >= 4
                    and len(calibration_groups) >= 8):
                calibration_base_model = fit_weighted_logistic(base_candidates)
                calibration_raw = [
                    predict_probability(calibration_base_model, row["features"])
                    for row in calibration_rows
                ]
                calibration_model = _fit_platt_calibrator(calibration_rows, calibration_raw)
                if calibration_model["status"] == "PLATT_CALIBRATOR_FIT":
                    calibrated_base = _apply_platt_calibrator(calibration_model, calibration_raw)
                    calibration_model["held_out_calibration_metrics"] = _metrics(
                        calibration_rows, calibrated_base
                    )
                    calibration_model["base_model_training_groups"] = len(base_groups)
                    calibration_model["base_model_training_rows"] = len(base_candidates)
                    calibration_model["calibration_start"] = calibration_start

        if progress_callback is not None:
            progress_callback(f"supervised_fold_{fold_index + 1}_training_start")
        model = fit_weighted_logistic(
            train,
            progress_callback=(
                (lambda stage, fold=fold_index + 1: progress_callback(
                    f"supervised_fold_{fold}_{stage}"
                )) if progress_callback is not None else None
            ),
        )
        if progress_callback is not None:
            progress_callback(f"supervised_fold_{fold_index + 1}_scoring")
        predictions = [predict_probability(model, row["features"]) for row in validation]
        metrics = _metrics(validation, predictions)
        calibrated_model_metrics = None
        if calibration_model.get("status") == "PLATT_CALIBRATOR_FIT":
            calibrated_predictions = _apply_platt_calibrator(calibration_model, predictions)
            calibrated_model_metrics = _metrics(validation, calibrated_predictions)
        directional_metrics = {}
        for direction in ("BUY", "SELL"):
            selected = [
                (row, probability) for row, probability in zip(validation, predictions)
                if row["features"]["candidate_direction"] == direction
            ]
            directional_metrics[direction] = _metrics(
                [item[0] for item in selected], [item[1] for item in selected]
            )
        prevalence = sum(
            float(row.get("cluster_sample_weight", 1.0)) * int(row["target"])
            for row in train
        ) / sum(float(row.get("cluster_sample_weight", 1.0)) for row in train)
        global_baseline = [prevalence] * len(validation)
        direction_rates = {}
        for direction in ("BUY", "SELL"):
            subset = [row for row in train if row["features"]["candidate_direction"] == direction]
            weight = sum(float(row.get("cluster_sample_weight", 1.0)) for row in subset)
            direction_rates[direction] = (
                sum(float(row.get("cluster_sample_weight", 1.0)) * int(row["target"]) for row in subset) / weight
                if weight else prevalence
            )
        direction_baseline = [
            direction_rates.get(row["features"]["candidate_direction"], prevalence)
            for row in validation
        ]
        bucket_rates = {}
        bucket_weights = {}
        for row in train:
            features = row["features"]
            key = (
                features["candidate_strategy"], features["market_regime"],
                features["candidate_direction"],
            )
            weight = float(row.get("cluster_sample_weight", 1.0))
            bucket_rates[key] = bucket_rates.get(key, 0.0) + weight * int(row["target"])
            bucket_weights[key] = bucket_weights.get(key, 0.0) + weight
        context_bucket_baseline = []
        for row in validation:
            features = row["features"]
            key = (
                features["candidate_strategy"], features["market_regime"],
                features["candidate_direction"],
            )
            weight = bucket_weights.get(key, 0.0)
            context_bucket_baseline.append(
                bucket_rates[key] / weight if weight else
                direction_rates.get(features["candidate_direction"], prevalence)
            )
        reports.append({
            "fold": fold_index + 1, "status": "SCORED",
            "train_rows": len(train), "train_groups": len(train_groups),
            "train_class_group_counts": train_class_groups,
            "validation_rows": len(validation), "validation_groups": len(validation_groups),
            "validation_start": validation_start, "validation_end": validation_end,
            "model": metrics,
            "model_by_direction": directional_metrics,
            "calibrated_model": calibrated_model_metrics,
            "calibration_model": calibration_model,
            "feature_distribution_shift": _distribution_shift_report(train, validation),
            "probability_selection": _probability_selection_report(validation, predictions),
            "calibrated_probability_selection": (
                _probability_selection_report(validation, calibrated_predictions)
                if calibrated_predictions is not None else None
            ),
            "majority_baseline": _metrics(validation, global_baseline),
            "direction_only_baseline": _metrics(validation, direction_baseline),
            "strategy_regime_direction_baseline": _metrics(validation, context_bucket_baseline),
            "train_validation_group_overlap": len(train_groups & validation_groups),
            "purged_shared_cluster_count": purged_shared_cluster_count,
            "train_label_purge_cutoff": cutoff,
        })
    scored = [item for item in reports if item["status"] == "SCORED"]
    return {
        "status": "EVALUATED" if scored else "INSUFFICIENT_INDEPENDENT_SAMPLES",
        "folds": reports, "scored_fold_count": len(scored),
        "training_performed": bool(scored),
        "research_gate_passed": bool(scored) and all(
            item["model"]["weighted_log_loss"] < min(
                item["majority_baseline"]["weighted_log_loss"],
                item["direction_only_baseline"]["weighted_log_loss"],
                item["strategy_regime_direction_baseline"]["weighted_log_loss"],
            ) for item in scored
        ),
        # Beating research baselines is not sufficient for production promotion.
        "promotion_eligible": False, "requires_external_validation": True,
        "research_only": True, "orders_submitted": False,
    }
