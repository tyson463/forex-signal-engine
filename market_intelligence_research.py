"""Descriptive market-context stratification using signal-time features only."""
from __future__ import annotations

FEATURES = (
    "atr_fast_to_slow_ratio", "ema_separation_atr", "ema20_slope_5bar_atr",
    "directional_efficiency_10bar", "rsi14", "close_position_20bar_range",
    "body_to_range", "upper_wick_to_range", "lower_wick_to_range",
)


def _outcomes(rows):
    values = [float(r["net_r"]) for r in rows]
    return {
        "observations": len(values),
        "wins": sum(v > 0 for v in values),
        "losses": sum(v < 0 for v in values),
        "mean_net_r": round(sum(values) / len(values), 6) if values else None,
    }


def build_market_intelligence_report(trades):
    rows = [r for r in trades if isinstance(r.get("market_context"), dict)
            and isinstance(r.get("net_r"), (int, float))]
    cells = {}
    for row in rows:
        key = (str(row["symbol"]).upper(), row["strategy"], row["direction"],
               row["regime"], str(row.get("session", "UNKNOWN")))
        cells.setdefault(key, []).append(row)
    reports = []
    for key, members in sorted(cells.items()):
        feature_summaries = {}
        for feature in FEATURES:
            observations = sorted(
                (float(r["market_context"][feature]), float(r["net_r"]))
                for r in members
                if isinstance(r["market_context"].get(feature), (int, float))
            )
            n = len(observations)
            if not n:
                feature_summaries[feature] = {"status": "NO_FEATURE_DATA", "buckets": []}
                continue
            # Tercile thresholds are descriptive and learned from this cell's
            # feature distribution only; do not use them as routing cutoffs.
            lo = observations[(n - 1) // 3][0]
            hi = observations[(2 * (n - 1)) // 3][0]
            buckets = {"LOW": [], "MID": [], "HIGH": []}
            for value, outcome in observations:
                label = "LOW" if value <= lo else "HIGH" if value >= hi else "MID"
                buckets[label].append(outcome)
            feature_summaries[feature] = {
                "status": "DESCRIPTIVE_ONLY",
                "tercile_boundaries": {"low_upper": lo, "high_lower": hi},
                "buckets": [
                    {"bucket": label, **_outcomes([{"net_r": v} for v in values])}
                    for label, values in buckets.items()
                ],
            }
        reports.append({
            "symbol": key[0], "strategy": key[1], "direction": key[2],
            "regime": key[3], "session": key[4],
            "sample_count": len(members),
            "context_features": feature_summaries,
        })
    return {
        "status": "FEATURE_CONTEXT_AVAILABLE" if rows else "NO_MARKET_CONTEXT_OUTCOMES",
        "feature_source": "candidate_generator_signal_time_completed_bar_context",
        "cell_count": len(reports),
        "cells": reports,
        "limitations": [
            "All features are descriptive summaries; no classifier is fitted and no cutoffs are authorized for routing.",
            "Tercile buckets are in-sample diagnostics, not out-of-sample evidence.",
            "News/disruption and order-book/liquidity data are not present in this candle-only dataset.",
            "Any market-state specialist must be validated on chronological holdouts before use.",
        ],
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }
