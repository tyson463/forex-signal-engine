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


def _normalize_cell_fields(fields):
    """Validate the specialist scope; defaults preserve the legacy full context."""
    if fields is None:
        return CELL_FIELDS
    if not isinstance(fields, (list, tuple)) or not fields:
        raise ValueError("cell_fields must be a non-empty list or tuple")
    normalized = tuple(fields)
    if len(set(normalized)) != len(normalized) or any(
        field not in CELL_FIELDS for field in normalized
    ):
        raise ValueError("cell_fields must contain unique supported fields")
    if not {"symbol", "direction", "regime"} <= set(normalized):
        raise ValueError("cell_fields must include symbol, direction and regime")
    return normalized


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


def discover_specialists(trades, *, min_trades=48, min_independent_clusters=30,
                         min_edge_r=0.0, value_key="net_r", alpha=0.01,
                         cell_fields=None):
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

    fields = _normalize_cell_fields(cell_fields)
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
        cell = _identity(row, fields)
        _number(row.get(value_key), value_key)
        grouped.setdefault((strategy.strip(), version.strip()) + cell, []).append(row)

    # Count only cells that satisfy the predeclared evidence floor.
    # Underpowered cells stay in the report but are not confirmatory tests.
    eligible_family = [
        rows for rows in grouped.values()
        if len(rows) >= min_trades
        and len({row.get("independence_group") for row in rows
                 if isinstance(row.get("independence_group"), str)
                 and row["independence_group"].strip()}) >= min_independent_clusters
    ]
    comparisons = max(1, len(eligible_family))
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
            **dict(zip(fields, cell)),
            "trade_count": trade_count,
            **stats,
            "status": status,
            "research_only": True,
            "orders_submitted": False,
        })

    # One specialist per exact cell; retain every losing candidate in reports.
    by_cell = {}
    for report in reports:
        key = tuple(report[field] for field in fields)
        if report["status"] == "RESEARCH_CANDIDATE":
            by_cell.setdefault(key, []).append(report)
    assignments = []
    for key, candidates in sorted(by_cell.items()):
        winner = max(candidates, key=lambda item: (
            item["adjusted_lower_bound_r"], item["expectancy_r_per_cluster"],
            item["strategy"], item["strategy_version"],
        ))
        assignments.append({
            **dict(zip(fields, key)),
            "strategy": winner["strategy"],
            "strategy_version": winner["strategy_version"],
            "training_lower_bound_r": winner["adjusted_lower_bound_r"],
            "status": "RESEARCH_CANDIDATE",
            "research_only": True,
            "execution_enabled": False,
        })

    return {
        "version": "specialist-discovery-0.2",
        "cell_fields": list(fields),
        "candidate_cells": assignments,
        "strategy_cell_results": reports,
        "excluded_strategy_cells": [
            {field: row[field] for field in ("strategy", "strategy_version") + fields}
            for row in reports if row["status"] == "EXCLUDE_THIS_CELL"
        ],
        "insufficient_evidence_cells": [
            {field: row[field] for field in ("strategy",) + fields}
            for row in reports if row["status"] == "INSUFFICIENT_EVIDENCE"
        ],
        "inference_family": {
            "definition": "strategy cells meeting predeclared trade and independent-group minima before outcome inspection",
            "eligible_hypothesis_count": len(eligible_family),
            "multiplicity_method": "bonferroni_familywise_99_percent",
            "underpowered_cells_retained_in_report_but_excluded_from_test_family": True,
        },
        "policy": "cell_specific_only; bonferroni_adjusted_clustered_confidence; training_data_only",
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
    fields = tuple(shortlist["cell_fields"])
    selected = {(tuple(row[field] for field in fields), row["strategy"], row["strategy_version"]): row
                for row in shortlist["candidate_cells"]}
    grouped = {}
    for row in validation_trades:
        if not isinstance(row, dict):
            raise ValueError("each validation trade must be a mapping")
        cell = _identity(row, fields)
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
        enough = trade_count >= min_trades and stats["independent_cluster_count"] >= min_clusters
        lower = stats["adjusted_lower_bound_r"]
        status = ("UNVERIFIED" if not enough else
                  "VALIDATED_FOR_THIS_CELL" if lower is not None and lower > 0 else
                  "FAILED_VALIDATION_FOR_THIS_CELL")
        risk_rows = [
            row for row in rows
            if isinstance(row.get("entry_timestamp"), (int, float))
            and not isinstance(row.get("entry_timestamp"), bool)
            and isinstance(row.get(value_key), (int, float))
            and not isinstance(row.get(value_key), bool)
        ]
        risk_complete = bool(rows) and len(risk_rows) == len(rows)
        ordered = sorted(risk_rows, key=lambda row: int(row["entry_timestamp"]))
        returns = [float(row[value_key]) for row in ordered]
        gross_profit = sum(value for value in returns if value > 0)
        gross_loss = -sum(value for value in returns if value < 0)
        equity = peak = drawdown = 0.0
        for value in returns:
            equity += value
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        results.append({
            "strategy": strategy, "strategy_version": strategy_version,
            **dict(zip(fields, cell)),
            "trade_count": trade_count, **stats, "status": status,
            "profit_factor": (round(gross_profit / gross_loss, 6)
                              if gross_loss else ("INF" if gross_profit else None)),
            "max_drawdown_r": round(drawdown, 6) if risk_complete else None,
            "risk_metrics_status": "COMPLETE_SPREAD_PROXY_ONLY" if risk_complete else "INCOMPLETE",
            "risk_metrics_cost_coverage": "SPREAD_ONLY; COMMISSION_SLIPPAGE_FINANCING_UNKNOWN",
            "research_only": True, "execution_enabled": False,
        })
    validated = [
        {field: row[field] for field in ("strategy", "strategy_version") + fields}
        for row in results if row["status"] == "VALIDATED_FOR_THIS_CELL"
    ]
    failed = [
        {field: row[field] for field in ("strategy", "strategy_version") + fields}
        for row in results if row["status"] == "FAILED_VALIDATION_FOR_THIS_CELL"
    ]
    unverified = [
        {field: row[field] for field in ("strategy", "strategy_version") + fields}
        for row in results if row["status"] == "UNVERIFIED"
    ]
    return {
        "version": "specialist-validation-0.3",
        "cell_fields": list(fields),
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
