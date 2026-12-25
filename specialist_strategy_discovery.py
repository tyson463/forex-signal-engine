"""Pair- and context-specific strategy discovery (research-only).

A strategy is evaluated independently for each symbol, direction, regime,
session and exit profile. Poor cells are excluded only from that exact cell;
strategy identities and other cells remain intact. Fit on training data, then
use validate_specialist_assignments() on later, untouched data.
"""
from __future__ import annotations

from math import isfinite, sqrt
from statistics import NormalDist

CELL_FIELDS = ("symbol", "direction", "regime", "session", "exit_profile")
STRATEGY_FIELD = "strategy"
VERSION_FIELD = "strategy_version"


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _identity(row, fields):
    values = []
    for field in fields:
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} is required and must be a non-empty string")
        values.append(value.strip().upper() if field == "direction" else value.strip())
    if "direction" in fields and row["direction"] not in {"BUY", "SELL"}:
        raise ValueError("direction must be BUY or SELL")
    return tuple(values)


def _clustered_values(rows, value_key):
    clusters = {}
    for row in rows:
        group = row.get("independence_group")
        if not isinstance(group, str) or not group.strip():
            # Unknown provenance is deliberately not counted as independent.
            group = "UNCLUSTERED"
        clusters.setdefault(group, []).append(_number(row.get(value_key), value_key))
    values = [sum(items) / len(items) for _, items in sorted(clusters.items())]
    return values, sum(len(items) for items in clusters.values())


def _stats(values, *, comparisons, alpha=0.01):
    n = len(values)
    mean = sum(values) / n if n else 0.0
    variance = (sum((x - mean) ** 2 for x in values) / (n - 1)) if n > 1 else 0.0
    se = sqrt(variance / n) if n > 1 else float("inf")
    # Bonferroni-adjusted two-sided normal bound controls family-wise error
    # across all strategy/cell comparisons in this discovery batch.
    tail = alpha / (2 * max(1, comparisons))
    z = NormalDist().inv_cdf(1 - tail)
    lower = mean - z * se if isfinite(se) else None
    wins = sum(x > 0 for x in values)
    gross_profit = sum(x for x in values if x > 0)
    gross_loss = -sum(x for x in values if x < 0)
    return {
        "independent_cluster_count": n,
        "win_rate_clustered": round(wins / n, 4) if n else 0.0,
        "expectancy_r_per_cluster": round(mean, 6),
        "standard_error_r": round(se, 6) if isfinite(se) else None,
        "adjusted_lower_bound_r": round(lower, 6) if lower is not None else None,
        "profit_factor_clustered": round(gross_profit / gross_loss, 4) if gross_loss else (float("inf") if gross_profit else 0.0),
        "net_r_clustered": round(sum(values), 6),
        "confidence_level": 1 - alpha,
        "familywise_comparisons": comparisons,
    }


def _validation_risk_metrics(rows, value_key):
    """Compute trade-level profit factor and chronological holdout drawdown."""
    values = [_number(row.get(value_key), value_key) for row in rows]
    gains = sum(value for value in values if value > 0)
    losses = -sum(value for value in values if value < 0)
    profit_factor = round(gains / losses, 6) if losses > 0 else ("INF" if gains > 0 else 0.0)

    clusters = {}
    for row in rows:
        stamp = row.get("exit_timestamp", row.get("label_end_timestamp"))
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not isfinite(float(stamp)):
            return {"profit_factor": profit_factor, "max_drawdown_r": None,
                    "risk_metrics_status": "MISSING_CHRONOLOGICAL_EXIT_TIMESTAMPS"}
        group = row.get("independence_group")
        if not isinstance(group, str) or not group.strip():
            group = "UNCLUSTERED"
        clusters.setdefault(group, []).append((float(stamp), _number(row.get(value_key), value_key)))
    # Use one equally weighted outcome per overlapping-market event so a burst
    # of correlated signals cannot manufacture either independent evidence or DD.
    chronological_clusters = sorted(
        ((max(stamp for stamp, _ in items),
          sum(value for _, value in items) / len(items))
         for items in clusters.values()),
        key=lambda item: item[0],
    )
    equity = peak = max_drawdown = 0.0
    for _, outcome in chronological_clusters:
        equity += outcome
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    return {
        "profit_factor": profit_factor,
        "max_drawdown_r": round(max_drawdown, 6),
        "risk_metrics_status": "COMPLETE",
    }


def discover_specialists(trades, *, min_trades=48, min_independent_clusters=30,
                         min_edge_r=0.0, value_key="net_r", alpha=0.01):
    """Discover eligible specialists from TRAINING outcomes only.

    The output is a research shortlist, never an execution allowlist. Each
    strategy is assessed per full cell; no aggregate strategy score is used
    to erase or globally reject a strategy.
    """
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    if isinstance(min_trades, bool) or not isinstance(min_trades, int) or min_trades < 1:
        raise ValueError("min_trades must be a positive integer")
    if isinstance(min_independent_clusters, bool) or not isinstance(min_independent_clusters, int) or min_independent_clusters < 2:
        raise ValueError("min_independent_clusters must be an integer >= 2")
    edge = _number(min_edge_r, "min_edge_r")
    alpha = _number(alpha, "alpha")
    if not 0 < alpha < 0.5:
        raise ValueError("alpha must be between 0 and 0.5")

    grouped = {}
    for row in trades:
        if not isinstance(row, dict):
            raise ValueError("each trade must be a mapping")
        strategy = row.get(STRATEGY_FIELD)
        if not isinstance(strategy, str) or not strategy.strip():
            raise ValueError("strategy is required")
        version = row.get(VERSION_FIELD)
        if not isinstance(version, str) or not version.strip():
            raise ValueError("strategy_version is required and must be a non-empty string")
        cell = _identity(row, CELL_FIELDS)
        _number(row.get(value_key), value_key)
        grouped.setdefault((strategy.strip(), version.strip()) + cell, []).append(row)

    comparisons = max(1, len(grouped))
    reports = []
    for (strategy, strategy_version, *cell), rows in sorted(grouped.items()):
        values, trade_count = _clustered_values(rows, value_key)
        stats = _stats(values, comparisons=comparisons, alpha=alpha)
        enough = trade_count >= min_trades and stats["independent_cluster_count"] >= min_independent_clusters
        lower = stats["adjusted_lower_bound_r"]
        if not enough:
            status = "INSUFFICIENT_EVIDENCE"
        elif lower is not None and lower > edge:
            status = "RESEARCH_CANDIDATE"
        else:
            status = "EXCLUDE_THIS_CELL"
        reports.append({
            "strategy": strategy,
            "strategy_version": strategy_version,
            **dict(zip(CELL_FIELDS, cell)),
            "trade_count": trade_count,
            **stats,
            "status": status,
            "research_only": True,
            "orders_submitted": False,
        })

    # Retain every evidence-qualified specialist in an exact cell. The
    # conditional orchestrator, not this discovery stage, decides which one
    # should be assigned as conditions change. Removing alternatives here
    # would make a real challenger/switching policy impossible to evaluate.
    assignments = [
        {
            **{field: report[field] for field in CELL_FIELDS},
            "strategy": report["strategy"],
            "strategy_version": report["strategy_version"],
            "training_lower_bound_r": report["adjusted_lower_bound_r"],
            "training_expectancy_r_per_cluster": report["expectancy_r_per_cluster"],
            "training_independent_cluster_count": report["independent_cluster_count"],
            "training_trade_count": report["trade_count"],
            "status": "RESEARCH_CANDIDATE",
            "research_only": True,
            "execution_enabled": False,
        }
        for report in reports if report["status"] == "RESEARCH_CANDIDATE"
    ]

    return {
        "version": "specialist-discovery-0.1",
        "cell_fields": list(CELL_FIELDS),
        "candidate_cells": assignments,
        "strategy_cell_results": reports,
        "excluded_strategy_cells": [
            {field: row[field] for field in ("strategy", "strategy_version") + CELL_FIELDS}
            for row in reports if row["status"] == "EXCLUDE_THIS_CELL"
        ],
        "insufficient_evidence_cells": [
            {field: row[field] for field in ("strategy",) + CELL_FIELDS}
            for row in reports if row["status"] == "INSUFFICIENT_EVIDENCE"
        ],
        "policy": "retain_all_evidence_qualified_specialists_per_exact_cell; bonferroni_adjusted_clustered_confidence; training_data_only",
        "research_only": True,
        "orders_submitted": False,
    }


def validate_specialist_assignments(
    training_trades,
    validation_trades,
    *,
    validation_min_trades=None,
    validation_min_independent_clusters=None,
    **discovery_options,
):
    """Fit specialists on training data and score only matching later holdout cells.

    Validation never changes the training selection. A candidate without enough
    independent holdout clusters remains UNVERIFIED; a negative holdout lower
    bound is FAILED_VALIDATION for that cell only.
    """
    shortlist = discover_specialists(training_trades, **discovery_options)
    selected = {(tuple(row[field] for field in CELL_FIELDS), row["strategy"], row["strategy_version"]): row
                for row in shortlist["candidate_cells"]}
    grouped = {}
    for row in validation_trades:
        if not isinstance(row, dict):
            raise ValueError("each validation trade must be a mapping")
        cell = _identity(row, CELL_FIELDS)
        strategy = row.get("strategy")
        if not isinstance(strategy, str) or not strategy.strip():
            raise ValueError("validation strategy is required")
        version = row.get(VERSION_FIELD)
        if not isinstance(version, str) or not version.strip():
            raise ValueError("validation strategy_version is required")
        key = (cell, strategy.strip(), version.strip())
        if key in selected:
            grouped.setdefault(key, []).append(row)

    min_trades = (discovery_options.get("min_trades", 48) if validation_min_trades is None
                  else validation_min_trades)
    min_clusters = (discovery_options.get("min_independent_clusters", 30)
                    if validation_min_independent_clusters is None
                    else validation_min_independent_clusters)
    alpha = discovery_options.get("alpha", 0.01)
    value_key = discovery_options.get("value_key", "net_r")
    comparisons = max(1, len(selected))
    results = []
    for cell, strategy, strategy_version in sorted(selected):
        rows = grouped.get((cell, strategy, strategy_version), [])
        values, trade_count = _clustered_values(rows, value_key)
        stats = _stats(values, comparisons=comparisons, alpha=alpha)
        risk_metrics = _validation_risk_metrics(rows, value_key)
        enough = trade_count >= min_trades and stats["independent_cluster_count"] >= min_clusters
        lower = stats["adjusted_lower_bound_r"]
        status = ("UNVERIFIED" if not enough else
                  "VALIDATED_FOR_THIS_CELL" if lower is not None and lower > 0 else
                  "FAILED_VALIDATION_FOR_THIS_CELL")
        results.append({
            "strategy": strategy, "strategy_version": strategy_version,
            **dict(zip(CELL_FIELDS, cell)),
            "trade_count": trade_count, **stats, **risk_metrics, "status": status,
            "research_only": True, "execution_enabled": False,
        })
    validated = [
        {field: row[field] for field in ("strategy", "strategy_version") + CELL_FIELDS}
        for row in results if row["status"] == "VALIDATED_FOR_THIS_CELL"
    ]
    failed = [
        {field: row[field] for field in ("strategy", "strategy_version") + CELL_FIELDS}
        for row in results if row["status"] == "FAILED_VALIDATION_FOR_THIS_CELL"
    ]
    unverified = [
        {field: row[field] for field in ("strategy", "strategy_version") + CELL_FIELDS}
        for row in results if row["status"] == "UNVERIFIED"
    ]
    return {
        "version": "specialist-validation-0.2",
        "training_candidate_count": len(selected),
        "validation_results": results,
        "validated_specialist_cells": validated,
        "failed_validation_cells": failed,
        "unverified_candidate_cells": unverified,
        "unseen_candidate_cells": sum(1 for row in results if row["trade_count"] == 0),
        "policy": "holdout_only; failed_cells_do_not_disable_strategy_elsewhere",
        "research_only": True,
        "orders_submitted": False,
    }
