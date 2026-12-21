"""Research-only measure of whether the engine's chosen direction beats its opposite.

Each sample is a paired outcome from the same candle. The caller aggregates
signals into hourly blocks before evaluation to reduce M1 serial clustering.
"""
from __future__ import annotations

from math import isfinite
from statistics import mean, stdev

VERSION = "paired-engine-directional-skill-0.1"
MIN_HOURLY_BLOCKS = 48
MIN_ABSOLUTE_EDGE_PIPS = 1.5
CONFIDENCE_Z = 2.576


def evaluate_engine_directional_skill(rows, *, min_samples=MIN_HOURLY_BLOCKS,
                                      min_edge_pips=MIN_ABSOLUTE_EDGE_PIPS):
    """Evaluate chosen-side minus opposite-side pips across independent-ish hours."""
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
    signal_count = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each hourly result must be a mapping.")
        try:
            chosen = float(row["chosen_pips"])
            opposite = float(row["opposite_pips"])
            count = int(row.get("signals", 0))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Chosen and opposite outcomes are required.") from exc
        if not isfinite(chosen) or not isfinite(opposite) or count < 0:
            raise ValueError("Outcomes and signal counts must be finite and non-negative.")
        differences.append(chosen - opposite)
        signal_count += count

    n = len(differences)
    avg = mean(differences) if differences else None
    result = {
        "version": VERSION,
        "status": "INSUFFICIENT_SAMPLE",
        "hourly_blocks": n,
        "signals": signal_count,
        "minimum_hourly_blocks": min_samples,
        "minimum_absolute_edge_pips": min_edge_pips,
        "mean_chosen_minus_opposite_pips": round(avg, 4) if avg is not None else None,
        "confidence_level": 0.99,
        "confidence_interval_pips": None,
        "skill_assessment": "UNPROVEN",
        "research_only": True,
        "execution_enabled": False,
        "signal_count_impact": 0,
        "warning": "Hourly aggregation reduces, but does not eliminate, dependence.",
    }
    if n < min_samples:
        return result

    standard_error = stdev(differences) / (n ** 0.5)
    low, high = avg - CONFIDENCE_Z * standard_error, avg + CONFIDENCE_Z * standard_error
    result["confidence_interval_pips"] = [round(low, 4), round(high, 4)]
    if low > 0 and avg >= min_edge_pips:
        result.update({"status": "CLEAR_POSITIVE_MODEL_EDGE", "skill_assessment": "POSITIVE"})
    elif high < 0 and avg <= -min_edge_pips:
        result.update({"status": "CLEAR_NEGATIVE_MODEL_EDGE", "skill_assessment": "NEGATIVE"})
    else:
        result["status"] = "NO_CLEAR_MODEL_EDGE"
    return result
