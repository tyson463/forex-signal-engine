"""Research-only multivariate feature-shift diagnostics."""
from __future__ import annotations

from math import isfinite, sqrt

FEATURES = (
    "atr_price", "atr_fast_to_slow_ratio", "ema_separation_atr",
    "ema20_slope_5bar_atr", "directional_efficiency_10bar", "rsi14",
    "close_position_20bar_range", "body_to_range", "upper_wick_to_range",
    "lower_wick_to_range", "utc_hour", "utc_weekday",
)


def _median(values):
    values = sorted(float(v) for v in values)
    n = len(values)
    return values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2


def _solve(matrix, vector):
    a = [list(row) + [value] for row, value in zip(matrix, vector)]
    n = len(a)
    for col in range(n):
        pivot = max(range(col, n), key=lambda i: abs(a[i][col]))
        if abs(a[pivot][col]) < 1e-10:
            raise ArithmeticError("singular matrix")
        a[col], a[pivot] = a[pivot], a[col]
        divisor = a[col][col]
        for j in range(col, n + 1):
            a[col][j] /= divisor
        for i in range(n):
            if i == col:
                continue
            factor = a[i][col]
            for j in range(col, n + 1):
                a[i][j] -= factor * a[col][j]
    return [a[i][n] for i in range(n)]


def robust_multivariate_shift(training_rows, validation_rows):
    """Training-only median/MAD scaling plus joint location and shape screens."""
    if not training_rows or not validation_rows:
        return {"status": "INSUFFICIENT_DATA", "joint_shift_flagged": None}
    train = [[float(r["features"][k]) for k in FEATURES] for r in training_rows]
    valid = [[float(r["features"][k]) for k in FEATURES] for r in validation_rows]
    if not all(isfinite(x) for row in train + valid for x in row):
        raise ValueError("features must be finite")
    p = len(FEATURES)
    centers, scales = [], []
    for j in range(p):
        col = [r[j] for r in train]
        med = _median(col)
        mad = _median([abs(x - med) for x in col])
        scale = 1.4826 * mad
        if scale <= 1e-12:
            mean = sum(col) / len(col)
            scale = sqrt(sum((x - mean) ** 2 for x in col) / len(col)) or 1.0
        centers.append(med)
        scales.append(scale)

    def transform(rows):
        return [[max(-4.0, min(4.0, (r[j] - centers[j]) / scales[j]))
                 for j in range(p)] for r in rows]

    x, y = transform(train), transform(valid)
    mx = [sum(r[j] for r in x) / len(x) for j in range(p)]
    my = [_median([r[j] for r in y]) for j in range(p)]
    cov_x = [[sum((r[i] - mx[i]) * (r[j] - mx[j]) for r in x) /
              max(1, len(x) - 1) for j in range(p)] for i in range(p)]
    # Compute validation means once. Recomputing these sums inside the
    # row-pair loop made this O(p^2 * n^2), which stalled large walk-forward
    # folds on mobile/low-resource runners. This keeps covariance O(p^2 * n).
    validation_means = [sum(r[j] for r in y) / len(y) for j in range(p)]
    cov_y = [[sum((r[i] - validation_means[i]) *
                  (r[j] - validation_means[j]) for r in y) /
              max(1, len(y) - 1) for j in range(p)] for i in range(p)]
    regularized = [[0.75 * cov_x[i][j] + (0.25 if i == j else 0.0)
                    for j in range(p)] for i in range(p)]
    delta = [my[j] - _median([r[j] for r in x]) for j in range(p)]
    try:
        solved = _solve(regularized, delta)
    except ArithmeticError:
        return {"status": "NUMERICALLY_UNSTABLE", "joint_shift_flagged": None}
    distance = max(0.0, sum(a * b for a, b in zip(delta, solved)))
    shape = sqrt(sum((cov_x[i][j] - cov_y[i][j]) ** 2
                     for i in range(p) for j in range(p))) / max(1, p)
    location_flag, shape_flag = distance >= 4.0, shape >= 0.50
    flagged = location_flag or shape_flag
    return {
        "status": "JOINT_SHIFT_FLAGGED" if flagged else "NO_JOINT_SHIFT_FLAG",
        "joint_shift_flagged": flagged,
        "robust_mahalanobis_squared": round(distance, 8),
        "robust_covariance_shape_distance": round(shape, 8),
        "location_threshold": 4.0, "shape_threshold": 0.50,
        "feature_count": p, "training_rows": len(train), "validation_rows": len(valid),
        "method": "TRAINING_MEDIAN_MAD_WINSORIZATION_RIDGE_MAHALANOBIS_AND_COVARIANCE_SHAPE",
        "warning": "Heuristic drift screen, not a calibrated test, regime classifier, or proof of strategy failure.",
        "research_only": True, "orders_submitted": False,
    }
