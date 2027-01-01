"""Complete, honest per-pair and SATAN research reporting.

This module summarizes already-simulated research trades only. It never creates
signals, changes eligibility, routes trades, or treats unknown costs as zero.
"""
from __future__ import annotations

from collections import defaultdict
from strategy_interaction_research import build_strategy_interaction_report
from market_intelligence_research import build_market_intelligence_report
from cooperation_policy_research import build_cooperation_policy_report
from portfolio_cooperation_research import build_portfolio_cooperation_report
from datetime import datetime, timezone
from math import isfinite

REPORT_VERSION = "full-ecosystem-report-1.0"
CANONICAL_STRATEGY_UNIVERSE = (
    "atr_extension_snapback", "liquidity_sweep_reversal",
    "three_bar_momentum", "range_breakout", "rsi_divergence_reversal",
    "impulse_continuation", "ema_reclaim", "inside_bar_breakout",
    "trend_pullback", "volatility_expansion_breakout", "range_reversion",
    "session_opening_range_breakout_new_york",
    "session_opening_range_breakout_london",
    # The intended inventory is 16 strategy families overall, with SATAN
    # included in that total: 13 non-SATAN and 3 SATAN families.
    "satan_displacement_retest", "satan_trend_acceleration",
    "satan_failed_break_reclaim",
)
SATAN_STRATEGIES = (
    "satan_displacement_retest",
    "satan_trend_acceleration",
    "satan_failed_break_reclaim",
)
# The candidate generator currently provides three SATAN families. Their
# original-parent mapping is not encoded in its candidate schema, so this
# report deliberately compares each family with same-cell non-SATAN baselines
# and labels the parent comparison unavailable instead of inventing lineage.
SATAN_PARENT_MAPPING_STATUS = "NOT_DECLARED_IN_CANDIDATE_SCHEMA"
MIN_REPORT_TRADES = 48
MIN_REPORT_GROUPS = 30


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(float(value))


def _max_drawdown(values):
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return round(drawdown, 6)


def _metrics(rows):
    rows = sorted(rows, key=lambda r: int(r.get("entry_timestamp", 0) or 0))
    gross = [float(r.get("gross_pips", 0.0)) for r in rows]
    net = [float(r.get("net_pips", 0.0)) for r in rows]
    net_r = [float(r.get("net_r", 0.0)) for r in rows]
    wins = sum(v > 0 for v in net)
    losses = sum(v < 0 for v in net)
    gross_profit = sum(v for v in net if v > 0)
    gross_loss = -sum(v for v in net if v < 0)
    groups = {str(r.get("independence_group")) for r in rows
              if r.get("independence_group")}
    days = {datetime.fromtimestamp(int(r["entry_timestamp"]), timezone.utc).date().isoformat()
            for r in rows if _finite(r.get("entry_timestamp"))}
    return {
        "sample_count": len(rows),
        "independent_group_count": len(groups),
        "wins": wins, "losses": losses,
        "breakeven": len(rows) - wins - losses,
        "win_rate": round(wins / len(rows), 6) if rows else None,
        "expectancy_net_r": round(sum(net_r) / len(net_r), 8) if net_r else None,
        "profit_factor_net_pips": round(gross_profit / gross_loss, 6) if gross_loss else ("INF" if gross_profit else None),
        "gross_pips": round(sum(gross), 6),
        "net_spread_proxy_pips": round(sum(net), 6),
        "max_drawdown_net_pips": _max_drawdown(net),
        "trades_per_observed_utc_day": round(len(rows) / len(days), 6) if days else None,
        "observed_utc_days": len(days),
        "cost_coverage": {
            "spread_proxy_present": all(_finite(r.get("costs_pips")) for r in rows) if rows else False,
            "commission": "UNKNOWN",
            "actual_slippage": "UNKNOWN",
            "financing_swap": "UNKNOWN",
            "account_currency_conversion": "UNKNOWN",
            "net_result_label": "SPREAD_ONLY_PROXY_NOT_ALL_IN_NET",
        },
    }


def _satan_oos_folds(rolling_oos, *, symbol, strategy, direction, regime):
    """Extract exact-cell fold evidence from the existing purged OOS report."""
    if not isinstance(rolling_oos, dict):
        return {"status": "NO_ROLLING_OOS_REPORT", "folds": []}
    folds = []
    for fold in rolling_oos.get("folds", []):
        train = next((row for row in fold.get("training_rankings", [])
                      if row.get("symbol", "").upper() == symbol
                      and row.get("strategy") == strategy
                      and row.get("direction") == direction
                      and row.get("regime") == regime), None)
        oos = next((row for row in fold.get("out_of_sample_rankings", [])
                    if row.get("symbol", "").upper() == symbol
                    and row.get("strategy") == strategy
                    and row.get("direction") == direction
                    and row.get("regime") == regime), None)
        folds.append({
            "fold": fold.get("fold"),
            "training": train,
            "out_of_sample": oos,
            "purged_shared_group_count": fold.get("purged_shared_group_count"),
        })
    return {
        "status": "FOLD_EVIDENCE_AVAILABLE" if folds else "NO_FOLDS",
        "fold_count": len(folds),
        "folds": folds,
        "source": "existing_rolling_purged_oos_exact_pair_direction_regime_cell",
        "research_only": True,
    }


def build_full_ecosystem_report(trades, *, rejected_candidates=None,
                                strategy_universe=None, rolling_oos=None,
                                symbols=None, regimes=None):
    """Build pair-isolated strategy matrices and a dedicated SATAN section.

    No pooled statistic is used to qualify a pair. Every reported strategy
    cell is sourced from that pair's own rows. Underpowered cells remain
    visible. This report is descriptive, not a promotion or execution gate.
    """
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    rows = [dict(row) for row in trades if isinstance(row, dict)]
    for row in rows:
        for field in ("symbol", "strategy", "regime"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise ValueError(f"trade {field} is required")
        if row.get("direction") not in ("BUY", "SELL"):
            raise ValueError("trade direction must be BUY or SELL")
        for field in ("gross_pips", "net_pips", "net_r"):
            if not _finite(row.get(field)):
                raise ValueError(f"trade {field} must be finite")
    universe = tuple(dict.fromkeys(strategy_universe or CANONICAL_STRATEGY_UNIVERSE))
    satan_ids = tuple(name for name in SATAN_STRATEGIES if name in universe or any(r["strategy"] == name for r in rows))
    pairs = sorted({r["symbol"].upper() for r in rows} | {str(s).upper() for s in (symbols or [])})
    regime_universe = tuple(regimes or ("TREND", "RANGE_OR_MIXED", "VOLATILITY_COMPRESSION"))
    regime_universe = tuple(sorted(set(regime_universe) | {r["regime"] for r in rows}))
    indexed = defaultdict(list)
    for row in rows:
        indexed[(row["symbol"].upper(), row["strategy"], row["direction"], row["regime"])].append(row)

    pair_reports = []
    for pair in pairs:
        matrix = []
        for strategy in universe:
            for direction in ("BUY", "SELL"):
                for regime in regime_universe:
                    members = indexed.get((pair, strategy, direction, regime), [])
                    stats = _metrics(members)
                    enough = stats["sample_count"] >= MIN_REPORT_TRADES and stats["independent_group_count"] >= MIN_REPORT_GROUPS
                    matrix.append({
                        "strategy": strategy, "direction": direction, "regime": regime,
                        "status": "DESCRIPTIVE_EVIDENCE_FLOOR_MET" if enough else "INSUFFICIENT_EVIDENCE",
                        **stats,
                    })
        pair_reports.append({
            "symbol": pair,
            "strategy_cell_count": len(matrix),
            "no_trade_pairs_are_retained": True,
            "strategy_cells": matrix,
            "pair_isolation": True,
        })

    satan_reports = []
    for pair in pairs:
        for satan in satan_ids:
            for direction in ("BUY", "SELL"):
                for regime in regime_universe:
                    satan_rows = indexed.get((pair, satan, direction, regime), [])
                    comparison_rows = [
                        r for r in rows if r["symbol"].upper() == pair
                        and r["direction"] == direction and r["regime"] == regime
                        and r["strategy"] not in SATAN_STRATEGIES
                    ]
                    stats = _metrics(satan_rows)
                    satan_reports.append({
                        "symbol": pair, "strategy": satan, "direction": direction,
                        "regime": regime,
                        "status": ("INSUFFICIENT_EVIDENCE" if
                                   stats["sample_count"] < MIN_REPORT_TRADES or
                                   stats["independent_group_count"] < MIN_REPORT_GROUPS
                                   else "DESCRIPTIVE_EVIDENCE_FLOOR_MET"),
                        **stats,
                        "same_cell_non_satan_baseline": _metrics(comparison_rows),
                        "comparison_method": "UNPAIRED_SAME_CELL_REFERENCE_NOT_IDENTICAL_EVENT_COMPARISON",
                        "original_parent": None,
                        "parent_comparison_status": SATAN_PARENT_MAPPING_STATUS,
                        "oos_fold_evidence": _satan_oos_folds(
                            rolling_oos, symbol=pair, strategy=satan,
                            direction=direction, regime=regime,
                        ),
                        "promotion_status": "NOT_ELIGIBLE_FROM_THIS_REPORT",
                    })

    rejected = rejected_candidates or []
    rejection_counts = defaultdict(int)
    for item in rejected:
        if isinstance(item, dict):
            key = (str(item.get("symbol", "UNKNOWN")).upper(),
                   str(item.get("strategy", "UNKNOWN")),
                   str(item.get("direction", "UNKNOWN")),
                   str(item.get("regime", "UNKNOWN")),
                   str(item.get("reason", "UNKNOWN")))
            rejection_counts[key] += 1
    return {
        "version": REPORT_VERSION,
        "pair_count": len(pairs),
        "pairs": pair_reports,
        "strategy_cooperation_and_relationships": build_strategy_interaction_report(rows, strategy_universe=universe),
        "cooperation_policy_proxies": build_cooperation_policy_report(rows, strategy_universe=universe),
        "portfolio_cooperation_replay": build_portfolio_cooperation_report(rows, strategy_universe=universe),
        "market_intelligence": build_market_intelligence_report(rows),
        "satan": {
            "status": "RESULTS_PRESENT" if any(r["strategy"] in SATAN_STRATEGIES for r in rows) else "NO_SATAN_OUTCOMES",
            "family_count": len(satan_ids),
            "families": list(satan_ids),
            "per_pair_cells": satan_reports,
            "parent_lineage_status": SATAN_PARENT_MAPPING_STATUS,
            "oos_fold_attribution": "NOT_IMPLEMENTED",
            "important_limit": (
                "These are simulated M15 spread-proxy outcomes from this run. "
                "The candidate schema does not declare SATAN parent lineage; "
                "same-cell non-SATAN baselines are shown instead. Commission, "
                "actual slippage, financing and conversion remain unknown."
            ),
        },
        "rejections_by_pair_strategy_direction_regime_reason": [
            {"symbol": k[0], "strategy": k[1], "direction": k[2],
             "regime": k[3], "reason": k[4], "count": v}
            for k, v in sorted(rejection_counts.items())
        ],
        "strategy_universe": list(universe),
        "strategy_inventory_reconciliation": {
            "branch_declared_strategy_count": len(universe),
            "non_satan_strategy_count": sum(name not in SATAN_STRATEGIES for name in universe),
            "verified_original_strategy_count": sum(name not in SATAN_STRATEGIES for name in universe),
            "expected_original_strategy_count": 13,
            "unresolved_original_strategy_count": max(0, 13 - sum(name not in SATAN_STRATEGIES for name in universe)),
            "satan_strategy_count": sum(name in SATAN_STRATEGIES for name in universe),
            "sixteen_total_including_satan_verified": (len(universe) == 16 and sum(name in SATAN_STRATEGIES for name in universe) == 3),
            "status": "16_TOTAL_13_NON_SATAN_PLUS_3_SATAN" if len(universe) == 16 and sum(name in SATAN_STRATEGIES for name in universe) == 3 else "INVENTORY_REQUIRES_RECONCILIATION",
        },
        "rolling_oos_available": bool(rolling_oos),
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "promotion_authorized": False,
    }
