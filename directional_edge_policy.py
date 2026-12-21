"""Regime-aware paired BUY/SELL outcome assessment.

This module evaluates spread-adjusted, same-candle BUY-versus-SELL markouts.
It is diagnostic only: it never changes a signal or authorizes execution.
"""
from __future__ import annotations

from math import isfinite
from statistics import mean, stdev

VERSION = "regime-paired-direction-edge-0.1"
MIN_HOURLY_BLOCKS = 48
MIN_ABSOLUTE_EDGE_PIPS = 1.5
CONFIDENCE_Z = 2.576  # 99% normal-approximation interval.


def evaluate_paired_direction_edge(rows, *, min_samples=MIN_HOURLY_BLOCKS,
                                   min_edge_pips=MIN_ABSOLUTE_EDGE_PIPS):
    """Assess BUY minus SELL 1h markout using paired hourly blocks.

    Each row must contain buy_pips and sell_pips for the same market hour.
    Grouping is performed by the caller so consecutive M1 observations do not
    masquerade as independent samples. A clear edge requires both a material
    mean difference and a 99% interval that excludes zero.
    """
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 2:
        raise ValueError("min_samples must be an integer of at least two.")
    if isinstance(min_edge_pips, bool) or not isinstance(min_edge_pips, (int, float)):
        raise ValueError("min_edge_pips must be numeric.")
    min_edge_pips = float(min_edge_pips)
    if not isfinite(min_edge_pips) or min_edge_pips < 0:
        raise ValueError("min_edge_pips must be finite and non-negative.")
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a list or tuple.")

    differences = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each paired outcome must be a mapping.")
        try:
            buy = float(row["buy_pips"])
            sell = float(row["sell_pips"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Both BUY and SELL outcomes are required.") from exc
        if not isfinite(buy) or not isfinite(sell):
            raise ValueError("Paired outcomes must be finite.")
        differences.append(buy - sell)

    n = len(differences)
    base = {
        "version": VERSION,
        "samples": n,
        "minimum_samples": min_samples,
        "minimum_absolute_edge_pips": min_edge_pips,
        "preferred_side": None,
        "status": "INSUFFICIENT_SAMPLE",
        "mean_buy_minus_sell_pips": round(mean(differences), 4) if differences else None,
        "confidence_level": 0.99,
        "confidence_interval_buy_minus_sell_pips": None,
        "execution_enabled": False,
        "signal_count_impact": 0,
        "research_only": True,
        "warning": "Hourly blocks reduce M1 serial clustering but do not eliminate dependence.",
    }
    if n < min_samples:
        return base

    avg = mean(differences)
    standard_error = stdev(differences) / (n ** 0.5)
    low, high = avg - CONFIDENCE_Z * standard_error, avg + CONFIDENCE_Z * standard_error
    base["confidence_interval_buy_minus_sell_pips"] = [round(low, 4), round(high, 4)]
    if low > 0 and avg >= min_edge_pips:
        base.update({"status": "CLEAR_BUY_EDGE", "preferred_side": "BUY"})
    elif high < 0 and avg <= -min_edge_pips:
        base.update({"status": "CLEAR_SELL_EDGE", "preferred_side": "SELL"})
    else:
        base["status"] = "NO_CLEAR_EDGE"
    return base
