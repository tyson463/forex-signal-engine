"""Hard gates for the complete 11-pair historical research track.

These checks are deliberately independent of strategy outcomes: a research
run cannot proceed on a partial symbol universe or on an unverified spread
checkpoint.
"""
from __future__ import annotations

import json
from math import isfinite


def evaluate_spread_coverage(
    spread_result: dict, *, required_symbols, minimum_paired_quotes: int = 500,
) -> dict:
    """Return an auditable pass/fail manifest for every required pair."""
    symbols = tuple(sorted(set(str(item).upper() for item in required_symbols)))
    if not symbols:
        raise ValueError("required_symbols cannot be empty")
    if (isinstance(minimum_paired_quotes, bool)
            or not isinstance(minimum_paired_quotes, int)
            or minimum_paired_quotes < 1):
        raise ValueError("minimum_paired_quotes must be a positive integer")
    if not isinstance(spread_result, dict):
        raise ValueError("spread_result must be a mapping")

    costs = spread_result.get("spreads_pips")
    reports = spread_result.get("reports")
    errors = spread_result.get("errors")
    if not isinstance(costs, dict):
        costs = {}
    if not isinstance(reports, dict):
        reports = {}
    if not isinstance(errors, dict):
        errors = {}

    per_symbol = {}
    passed_symbols = []
    for symbol in symbols:
        report = reports.get(symbol)
        cost = costs.get(symbol)
        reason = None
        paired = None
        if not isinstance(report, dict):
            reason = str(errors.get(symbol) or "spread_report_missing")
        else:
            paired = report.get("paired_quote_count")
            if (isinstance(paired, bool) or not isinstance(paired, int)
                    or paired < minimum_paired_quotes):
                reason = f"paired_quotes_below_minimum:{paired}/{minimum_paired_quotes}"
            elif report.get("history_exhaustion_verified") is not True:
                reason = "historical_quote_history_not_exhaustion_verified"
            elif report.get("source") not in (
                "historical_demo_bid_ask_ticks",
                "historical_dukascopy_bid_ask_ticks",
            ):
                reason = "spread_source_not_verified_historical_bid_ask_ticks"
            elif (report.get("source") == "historical_dukascopy_bid_ask_ticks"
                  and report.get("provider_download_complete") is not True):
                reason = "dukascopy_provider_download_not_verified_complete"
            elif (report.get("source") == "historical_dukascopy_bid_ask_ticks"
                  and (report.get("provider") != "Dukascopy"
                       or not report.get("provider_version")
                       or not isinstance(report.get("source_file_sha256"), str)
                       or len(report.get("source_file_sha256")) != 64
                       or any(char not in "0123456789abcdef" for char in report.get("source_file_sha256", "").lower()))):
                reason = "dukascopy_source_provenance_incomplete"
            elif (report.get("source") == "historical_dukascopy_bid_ask_ticks"
                  and (report.get("bid_count") != paired
                       or report.get("ask_count") != paired)):
                reason = "dukascopy_bid_ask_pair_count_mismatch"
            elif (isinstance(cost, bool) or not isinstance(cost, (int, float))
                  or not isfinite(float(cost)) or float(cost) <= 0):
                reason = "positive_empirical_spread_cost_missing"
            elif report.get("spread_cost_pips_p90") != cost:
                reason = "spread_cost_and_report_p90_mismatch"
        if reason is None:
            passed_symbols.append(symbol)
        per_symbol[symbol] = {
            "passed": reason is None,
            "paired_quote_count": paired,
            "minimum_paired_quotes": minimum_paired_quotes,
            "spread_cost_pips_p90": cost,
            "bid_count": report.get("bid_count") if isinstance(report, dict) else None,
            "ask_count": report.get("ask_count") if isinstance(report, dict) else None,
            "history_exhaustion_verified": (
                report.get("history_exhaustion_verified") is True
                if isinstance(report, dict) else False
            ),
            "provider": report.get("provider") if isinstance(report, dict) else None,
            "source": report.get("source") if isinstance(report, dict) else None,
            "reason": reason,
        }

    missing = [symbol for symbol in symbols if symbol not in passed_symbols]
    return {
        "status": "PASSED" if not missing else "BLOCKED",
        "passed": not missing,
        "required_symbol_count": len(symbols),
        "passed_symbol_count": len(passed_symbols),
        "required_symbols": list(symbols),
        "passed_symbols": passed_symbols,
        "missing_or_ineligible_symbols": missing,
        "minimum_paired_quotes_per_symbol": minimum_paired_quotes,
        "per_symbol": per_symbol,
        "partial_universe_research_allowed": False,
        "research_only": True,
        "orders_submitted": False,
    }


def require_complete_spread_coverage(
    spread_result: dict, *, required_symbols, minimum_paired_quotes: int = 500,
) -> dict:
    """Raise with the full machine-readable manifest unless every pair passes."""
    manifest = evaluate_spread_coverage(
        spread_result,
        required_symbols=required_symbols,
        minimum_paired_quotes=minimum_paired_quotes,
    )
    if not manifest["passed"]:
        raise ValueError(
            "research_spread_universe_incomplete:"
            + json.dumps(manifest, sort_keys=True, separators=(",", ":"))
        )
    return manifest

REQUIRED_TOURNAMENT_REPORT_KEYS = (
    "full_ecosystem_report", "global_portfolio_risk_report",
    "symbols", "trade_count", "tournament", "directional_tournament",
    "daily_performance", "rejected_candidate_count", "rejected_candidates",
    "daily_rejection_performance", "rejection_diagnostics",
    "independence_grouping_diagnostics",
    "specialist_discovery", "specialist_rankings", "specialist_rolling_oos",
    "specialist_promotion_gate", "specialist_validation",
    "conditional_strategy_switching_replay", "specialist_partition_counts",
    "cost_sensitivity", "directional_cost_sensitivity", "cost_model",
    "totals", "supervised_dataset_summary", "supervised_model_evaluation",
)


def select_complete_tournament_report(tournament: dict) -> dict:
    """Preserve every decision-grade downstream output or fail closed."""
    if not isinstance(tournament, dict):
        raise ValueError("research tournament report must be a mapping")
    missing = [key for key in REQUIRED_TOURNAMENT_REPORT_KEYS if key not in tournament]
    if missing:
        raise ValueError(
            "research_tournament_report_incomplete:" + ",".join(missing)
        )
    return {key: tournament[key] for key in REQUIRED_TOURNAMENT_REPORT_KEYS}
