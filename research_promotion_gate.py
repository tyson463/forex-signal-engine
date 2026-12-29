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
    # Profit factor is trade-level gross gains / gross losses; expectancy
    # and its uncertainty remain group-weighted to avoid pseudo-replication.
    trade_values = [row["net_r"] for row in rows]
    gains = sum(v for v in trade_values if v > 0)
    losses = -sum(v for v in trade_values if v < 0)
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
    indexed = {}
    for row in clean:
        key = (row["symbol"], row["direction"], row["regime"], row["strategy"])
        indexed.setdefault(key, []).append(row)

    # The confirmatory family contains only hypotheses that meet the
    # predeclared, outcome-blind minimum evidence requirements. Empty and
    # underpowered cells remain visible in the matrix, but are not treated as
    # statistical tests and therefore cannot inflate the multiplicity penalty.
    eligible_family = [
        key for key, members in indexed.items()
        if len(members) >= min_samples
        and len({member["independence_group"] for member in members}) >= min_independent_groups
    ]
    comparisons = max(1, len(eligible_family))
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
        "inference_family": {
            "definition": "cells meeting predeclared sample and independent-group minima before inspecting outcome values",
            "eligible_hypothesis_count": len(eligible_family),
            "multiplicity_method": "bonferroni_familywise_99_percent",
            "underpowered_cells_retained_in_matrix_but_excluded_from_test_family": True,
        },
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
    """Select at most two DISTINCT strategies, each restricted to proven cells.

    A cell is eligible only when training and OOS both qualify in the same
    chronological fold, and the OOS familywise lower bound is positive with
    profit factor > 1. Negative or unproven pairs/directions/regimes are never
    included in a strategy's research allowlist. Missing broker cost components
    never remove a candidate from research; all rankings here remain explicitly
    spread-proxy evidence and cannot authorize production or live execution.
    """
    if max_promotions < 0 or max_promotions > 2:
        raise ValueError("max_promotions must be between 0 and 2")
    if min_passing_folds < 2:
        raise ValueError("min_passing_folds must be >= 2")
    folds = rolling_report.get("folds", [])
    strategy_names = list(DEFAULT_STRATEGIES)
    for fold in folds:
        for collection in ("training_rankings", "out_of_sample_rankings"):
            for row in fold.get(collection, []):
                name = row.get("strategy")
                if isinstance(name, str) and name and name not in strategy_names:
                    strategy_names.append(name)

    def empty_result(reason):
        return {
            "promotion_candidates": [], "promotion_candidate_count": 0,
            "promotion_limit": max_promotions, "strategy_rankings": [
                {"strategy": name, "status": "INSUFFICIENT_EVIDENCE",
                 "validated_cells": [], "validated_cell_count": 0}
                for name in strategy_names
            ],
            "reason": reason,
            "all_other_strategies_retained_in_research": True,
            "cost_policy": {
                "unknown_costs_block_research_candidates": False,
                "all_in_cost_qualified": False,
                "performance_basis": "SPREAD_PROXY_ONLY",
                "unknown_components_remain_unknown": True,
                "production_or_live_authority": False,
            },
            "research_only": True, "execution_enabled": False,
            "orders_submitted": False,
        }

    if len(folds) < min_passing_folds:
        return empty_result("INSUFFICIENT_ROLLING_FOLDS")

    paired = {}
    for fold in folds:
        train_qualified = {
            (r["symbol"], r["direction"], r["regime"], r["strategy"])
            for r in fold.get("training_rankings", [])
            if r.get("status") == "EVIDENCE_QUALIFIED"
        }
        oos_by_key = {
            (r["symbol"], r["direction"], r["regime"], r["strategy"]): r
            for r in fold.get("out_of_sample_rankings", [])
        }
        for key in oos_by_key:
            paired.setdefault(key, [])
        for key in list(paired):
            row = oos_by_key.get(key)
            lower = (row.get("uncertainty", {}).get("familywise_lower_r")
                     if row else None)
            expectancy = row.get("expectancy_r") if row else None
            pf = row.get("profit_factor") if row else None
            pf_passes = (pf == "INF" or (
                isinstance(pf, (int, float)) and not isinstance(pf, bool)
                and isfinite(float(pf)) and float(pf) > 1
            ))
            passed = (
                row is not None and key in train_qualified
                and row.get("status") == "EVIDENCE_QUALIFIED"
                and isinstance(lower, (int, float)) and not isinstance(lower, bool)
                and isfinite(float(lower)) and float(lower) > 0
                and isinstance(expectancy, (int, float)) and not isinstance(expectancy, bool)
                and isfinite(float(expectancy)) and float(expectancy) > 0
                and pf_passes
            )
            paired[key].append({
                "passed": passed,
                "expectancy": float(expectancy) if isinstance(expectancy, (int, float)) else None,
                "lower": float(lower) if isinstance(lower, (int, float)) else None,
                "profit_factor": ("INF" if pf == "INF" else float(pf)) if pf_passes else None,
                "sample_count": row.get("sample_count") if row else 0,
                "independent_group_count": row.get("independent_group_count") if row else 0,
            })

    cells_by_strategy = {name: [] for name in strategy_names}
    for key, checks in paired.items():
        passed = [x for x in checks if x["passed"]]
        if len(passed) < min_passing_folds:
            continue
        cells_by_strategy.setdefault(key[3], []).append({
            "symbol": key[0], "direction": key[1], "regime": key[2],
            "strategy": key[3], "passing_oos_folds": len(passed),
            "tested_oos_folds": len(folds),
            "mean_passing_oos_expectancy_r": round(
                sum(x["expectancy"] for x in passed) / len(passed), 6),
            "worst_passing_oos_lower_bound_r": round(
                min(x["lower"] for x in passed), 6),
            "profit_factor_passed_all_folds": all(
                x["profit_factor"] is not None for x in passed),
            "minimum_passing_oos_sample_count": min(
                (x["sample_count"] or 0) for x in passed),
            "minimum_passing_oos_independent_groups": min(
                (x["independent_group_count"] or 0) for x in passed),
            "status": "PAIR_CELL_QUALIFIED",
            "cost_status": "UNKNOWN_COSTS_DO_NOT_BLOCK_RESEARCH_CANDIDATE",
            "performance_basis": "SPREAD_PROXY_ONLY",
            "all_in_cost_qualified": False,
        })

    strategy_rankings = []
    for name in strategy_names:
        cells = sorted(cells_by_strategy.get(name, []), key=lambda r: (
            -r["passing_oos_folds"],
            -r["worst_passing_oos_lower_bound_r"],
            -r["mean_passing_oos_expectancy_r"],
            r["symbol"], r["direction"], r["regime"],
        ))
        if cells:
            strategy_rankings.append({
                "strategy": name, "status": "STRATEGY_PROMOTION_CANDIDATE",
                "validated_cells": cells, "validated_cell_count": len(cells),
                "distinct_validated_pairs": len({c["symbol"] for c in cells}),
                "total_passing_oos_folds": sum(c["passing_oos_folds"] for c in cells),
                "worst_validated_cell_lower_bound_r": min(
                    c["worst_passing_oos_lower_bound_r"] for c in cells),
                "mean_validated_cell_expectancy_r": round(
                    sum(c["mean_passing_oos_expectancy_r"] for c in cells) / len(cells), 6),
                "negative_or_unvalidated_pairs_excluded": True,
                "cost_status": "UNKNOWN_COSTS_DO_NOT_BLOCK_RESEARCH_CANDIDATE",
                "performance_basis": "SPREAD_PROXY_ONLY",
                "all_in_cost_qualified": False,
            })
        else:
            strategy_rankings.append({
                "strategy": name, "status": "NOT_QUALIFIED",
                "validated_cells": [], "validated_cell_count": 0,
                "distinct_validated_pairs": 0,
                "negative_or_unvalidated_pairs_excluded": True,
            })

    eligible = [r for r in strategy_rankings
                if r["status"] == "STRATEGY_PROMOTION_CANDIDATE"]
    eligible.sort(key=lambda r: (
        -r["validated_cell_count"],
        -r["distinct_validated_pairs"],
        -r["total_passing_oos_folds"],
        -r["worst_validated_cell_lower_bound_r"],
        -r["mean_validated_cell_expectancy_r"],
        r["strategy"],
    ))
    selected = eligible[:max_promotions]
    return {
        "promotion_candidates": selected,
        "promotion_candidate_count": len(selected),
        "promotion_limit": max_promotions,
        "strategy_rankings": strategy_rankings,
        "selection_unit": "distinct_strategy",
        "promotion_scope": "only_listed_symbol_direction_regime_cells",
        "negative_or_unvalidated_pairs_excluded": True,
        "all_other_strategies_retained_in_research": True,
        "cost_policy": {
            "unknown_costs_block_research_candidates": False,
            "all_in_cost_qualified": False,
            "performance_basis": "SPREAD_PROXY_ONLY",
            "unknown_components_remain_unknown": True,
            "production_or_live_authority": False,
        },
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False,
    }
