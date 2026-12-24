"""Purged, cell-complete specialist ranking and promotion gates.

Research only: this module never changes execution eligibility or submits orders.
Rows use the persisted research_supervised_samples schema.
"""
from __future__ import annotations

from itertools import product
from math import isfinite, sqrt
from statistics import NormalDist, median

DEFAULT_STRATEGIES = (
    "atr_extension_snapback", "satan_displacement_retest",
    "satan_trend_acceleration", "liquidity_sweep_reversal",
    "three_bar_momentum", "satan_failed_break_reclaim", "range_breakout",
    "rsi_divergence_reversal", "session_opening_range_breakout_new_york",
    "impulse_continuation", "ema_reclaim", "inside_bar_breakout",
    "trend_pullback", "volatility_expansion_breakout", "range_reversion",
    "session_opening_range_breakout_london",
)


def _finite(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise ValueError(f"{field} must be finite")
    return float(value)


def _group(row):
    value = row.get("independence_group")
    return str(value).strip() if value is not None and str(value).strip() else "UNCLUSTERED"


def _validate(rows):
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a list or tuple")
    clean = []
    for index, source in enumerate(rows):
        if not isinstance(source, dict):
            raise ValueError(f"row {index} must be a mapping")
        row = dict(source)
        for field in ("symbol", "strategy", "regime"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise ValueError(f"{field} is required")
            row[field] = row[field].strip().upper() if field != "strategy" else row[field].strip()
        if row.get("direction") not in ("BUY", "SELL"):
            raise ValueError("direction must be BUY or SELL")
        row["net_r"] = _finite(row.get("net_r"), "net_r")
        # Simulator rows use exit_timestamp; persisted samples use label_end_timestamp.
        if row.get("label_end_timestamp") is None:
            row["label_end_timestamp"] = row.get("exit_timestamp")
        for field in ("entry_timestamp", "label_end_timestamp"):
            value = row.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
                raise ValueError(f"{field} must be a finite timestamp")
            row[field] = int(value)
        if row["entry_timestamp"] <= 0 or row["label_end_timestamp"] <= row["entry_timestamp"]:
            raise ValueError("label interval must have positive duration")
        row["independence_group"] = _group(row)
        clean.append(row)
    return clean


def _metrics(rows, *, comparisons, alpha):
    groups = {}
    for row in rows:
        groups.setdefault(row["independence_group"], []).append(row["net_r"])
    # A market event contributes one equally weighted vote per cell.
    cluster_values = [sum(v) / len(v) for _, v in sorted(groups.items())]
    n, samples = len(cluster_values), len(rows)
    expectancy = sum(cluster_values) / n if n else None
    variance = (sum((v - expectancy) ** 2 for v in cluster_values) / (n - 1)
                if n > 1 else None)
    se = sqrt(variance / n) if variance is not None else None
    tail = alpha / (2 * max(1, comparisons))
    z = NormalDist().inv_cdf(1 - tail)
    lower = expectancy - z * se if se is not None else None
    upper = expectancy + z * se if se is not None else None
    gains = sum(v for v in cluster_values if v > 0)
    losses = -sum(v for v in cluster_values if v < 0)
    return {
        "sample_count": samples,
        "independent_group_count": n,
        "median_r": round(median([r["net_r"] for r in rows]), 6) if samples else None,
        "expectancy_r": round(expectancy, 6) if expectancy is not None else None,
        "profit_factor": round(gains / losses, 6) if losses else (None if not gains else "INF"),
        "uncertainty": {
            "standard_error_r": round(se, 6) if se is not None else None,
            "familywise_lower_r": round(lower, 6) if lower is not None else None,
            "familywise_upper_r": round(upper, 6) if upper is not None else None,
            "confidence_level": 1 - alpha,
            "comparison_count": comparisons,
            "method": "normal_interval_on_independence_group_means_bonferroni",
        },
    }


def rank_strategy_cells(rows, *, strategies=DEFAULT_STRATEGIES, symbols=None, regimes=None,
                        min_samples=48, min_independent_groups=30, alpha=0.01):
    """Return the complete symbol × direction × regime × strategy matrix.

    Missing combinations are explicitly emitted as INSUFFICIENT_EVIDENCE.
    The supplied strategy universe is retained even when a strategy has zero rows.
    """
    clean = _validate(rows)
    if not 0 < alpha < 0.5:
        raise ValueError("alpha must be between 0 and 0.5")
    if min_samples < 1 or min_independent_groups < 2:
        raise ValueError("minimum evidence thresholds are invalid")
    strategy_names = tuple(dict.fromkeys(str(s) for s in strategies))
    if not strategy_names:
        raise ValueError("strategies cannot be empty")
    symbols = sorted(set(symbols) if symbols is not None else {r["symbol"] for r in clean})
    regimes = sorted(set(regimes) if regimes is not None else {r["regime"] for r in clean})
    directions = ("BUY", "SELL")
    cells = list(product(symbols, directions, regimes, strategy_names))
    comparisons = max(1, len(cells))
    indexed = {}
    for row in clean:
        key = (row["symbol"], row["direction"], row["regime"], row["strategy"])
        indexed.setdefault(key, []).append(row)
    report = []
    for symbol, direction, regime, strategy in cells:
        members = indexed.get((symbol, direction, regime, strategy), [])
        metrics = _metrics(members, comparisons=comparisons, alpha=alpha)
        enough = (metrics["sample_count"] >= min_samples
                  and metrics["independent_group_count"] >= min_independent_groups)
        lower = metrics["uncertainty"]["familywise_lower_r"]
        status = ("INSUFFICIENT_EVIDENCE" if not enough else
                  "EVIDENCE_QUALIFIED" if lower is not None and lower > 0
                  and metrics["profit_factor"] is not None
                  and (metrics["profit_factor"] == "INF" or metrics["profit_factor"] > 1) else "NOT_QUALIFIED")
        report.append({
            "symbol": symbol, "direction": direction, "regime": regime,
            "strategy": strategy, **metrics, "status": status,
            "research_only": True, "execution_enabled": False,
        })
    report.sort(key=lambda r: (
        r["symbol"], r["direction"], r["regime"],
        -(r["expectancy_r"] if r["expectancy_r"] is not None else float("-inf")),
        r["strategy"],
    ))
    return {
        "version": "purged-specialist-ranking-1.0",
        "strategy_universe": list(strategy_names),
        "symbols": symbols, "directions": list(directions), "regimes": regimes,
        "cell_count": len(report), "rankings": report,
        "status_counts": {status: sum(r["status"] == status for r in report)
                          for status in ("EVIDENCE_QUALIFIED", "NOT_QUALIFIED", "INSUFFICIENT_EVIDENCE")},
        "research_only": True, "orders_submitted": False,
    }


def _rolling_boundaries(rows, folds):
    timestamps = sorted({r["entry_timestamp"] for r in rows})
    if len(timestamps) < folds + 2:
        return []
    # Expanding-window folds: each validation window is a disjoint chronological
    # slice; all earlier observations are potential training data.
    boundaries = []
    for i in range(1, folds + 1):
        start_idx = max(1, int(len(timestamps) * i / (folds + 1)))
        end_idx = max(start_idx + 1, int(len(timestamps) * (i + 1) / (folds + 1)))
        if end_idx >= len(timestamps):
            end_idx = len(timestamps) - 1
        start, end = timestamps[start_idx], timestamps[end_idx]
        if end > start and (not boundaries or start > boundaries[-1][0]):
            boundaries.append((start, end))
    return boundaries


def rolling_purged_oos(rows, *, strategies=DEFAULT_STRATEGIES, folds=4,
                       min_train_samples=48, min_train_groups=30,
                       min_validation_samples=24, min_validation_groups=15,
                       alpha=0.01):
    """Score every cell on rolling unseen windows with horizon and group purging.

    Training labels must end strictly before validation begins. Validation labels
    must end inside that validation window. Any independence group appearing on
    both sides is removed from both partitions. The full strategy matrix is kept.
    """
    clean = _validate(rows)
    if folds < 2:
        raise ValueError("folds must be >= 2")
    boundaries = _rolling_boundaries(clean, folds)
    all_symbols = sorted({r["symbol"] for r in clean})
    all_regimes = sorted({r["regime"] for r in clean})
    fold_reports = []
    for fold_index, (start, end) in enumerate(boundaries, 1):
        train = [r for r in clean if r["label_end_timestamp"] < start]
        validation = [r for r in clean if r["entry_timestamp"] >= start
                      and r["entry_timestamp"] < end
                      and r["label_end_timestamp"] <= end]
        train_groups = {r["independence_group"] for r in train}
        validation_groups = {r["independence_group"] for r in validation}
        overlap = train_groups & validation_groups
        train = [r for r in train if r["independence_group"] not in overlap]
        validation = [r for r in validation if r["independence_group"] not in overlap]
        train_report = rank_strategy_cells(
            train, strategies=strategies, symbols=all_symbols, regimes=all_regimes,
            min_samples=min_train_samples, min_independent_groups=min_train_groups, alpha=alpha,
        )
        validation_report = rank_strategy_cells(
            validation, strategies=strategies, symbols=all_symbols, regimes=all_regimes,
            min_samples=min_validation_samples, min_independent_groups=min_validation_groups, alpha=alpha,
        )
        fold_reports.append({
            "fold": fold_index, "validation_start": start, "validation_end": end,
            "purged_shared_group_count": len(overlap),
            "training_sample_count": len(train),
            "validation_sample_count": len(validation),
            "training_rankings": train_report["rankings"],
            "out_of_sample_rankings": validation_report["rankings"],
            "research_only": True, "orders_submitted": False,
        })
    return {
        "version": "rolling-purged-oos-1.0", "fold_count": len(fold_reports),
        "folds": fold_reports, "research_only": True, "orders_submitted": False,
    }


def promotion_gate(rolling_report, *, max_promotions=2, min_passing_folds=3):
    """Select at most two research candidates; never enables execution.

    A cell must be evidence-qualified in the training ranking and independently
    show positive, adequately sampled OOS expectancy in the required number of
    rolling windows. All other strategies/cells remain in research.
    """
    if max_promotions < 0 or max_promotions > 2:
        raise ValueError("max_promotions must be between 0 and 2")
    folds = rolling_report.get("folds", [])
    evidence = {}
    for fold in folds:
        for row in fold["training_rankings"]:
            if row["status"] == "EVIDENCE_QUALIFIED":
                key = (row["symbol"], row["direction"], row["regime"], row["strategy"])
                evidence[key] = True
    outcomes = {}
    for fold in folds:
        for row in fold["out_of_sample_rankings"]:
            key = (row["symbol"], row["direction"], row["regime"], row["strategy"])
            outcomes.setdefault(key, []).append(row)
    candidates = []
    for key, train_qualified in evidence.items():
        tests = outcomes.get(key, [])
        passed = sum(
            r["status"] == "EVIDENCE_QUALIFIED"
            and r["uncertainty"]["familywise_lower_r"] is not None
            and r["uncertainty"]["familywise_lower_r"] > 0
            for r in tests
        )
        if train_qualified and passed >= min_passing_folds:
            candidates.append({
                "symbol": key[0], "direction": key[1], "regime": key[2],
                "strategy": key[3], "passing_oos_folds": passed,
                "tested_oos_folds": len(tests), "status": "PROMOTION_CANDIDATE",
            })
    candidates.sort(key=lambda r: (-r["passing_oos_folds"], r["symbol"],
                                   r["direction"], r["regime"], r["strategy"]))
    selected = candidates[:max_promotions]
    return {
        "promotion_candidates": selected,
        "promotion_candidate_count": len(selected),
        "promotion_limit": max_promotions,
        "all_other_strategies_retained_in_research": True,
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False,
    }
