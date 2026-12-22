"""Build a non-overlapping markout sample from minute-level outcome snapshots.

The source journal records frequent snapshots whose forward labels overlap.
This adapter greedily spaces retained observations by at least the label
horizon, separately by pair, strategy version, side and observed regime.
"""
from __future__ import annotations

from math import isfinite


HORIZONS_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}


def build_clustered_markout_dataset(rows, *, horizon="15m", cluster_seconds=None):
    """Return greedily de-overlapped markout samples.

    cluster_seconds is retained as a compatibility option for wider spacing.
    It must be at least the label horizon. Rows with unresolved outcomes are
    excluded. Each retained sample receives a stable independence_group that
    aligns the same market timestamp across strategy versions.
    """
    if horizon not in HORIZONS_SECONDS:
        raise ValueError("horizon must be one of 5m, 15m, 1h or 4h")
    minimum_cluster = HORIZONS_SECONDS[horizon]
    width = minimum_cluster if cluster_seconds is None else cluster_seconds
    if isinstance(width, bool) or not isinstance(width, int) or width < minimum_cluster:
        raise ValueError("cluster_seconds must be an integer at least as large as the outcome horizon")
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a list or tuple")

    outcome_field = f"outcome_{horizon}_pips"
    grouped = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be a mapping")
        symbol, version, side = row.get("symbol"), row.get("strategy_version"), row.get("side")
        timestamp, outcome = row.get("candle_timestamp"), row.get(outcome_field)
        if not symbol or not version or side not in {"BUY", "SELL"}:
            raise ValueError("each row needs symbol, strategy_version and BUY/SELL side")
        if isinstance(timestamp, bool):
            raise ValueError("candle_timestamp must be a positive integer")
        try:
            timestamp = int(timestamp)
        except (TypeError, ValueError):
            raise ValueError("candle_timestamp must be a positive integer")
        if timestamp <= 0:
            raise ValueError("candle_timestamp must be a positive integer")
        if outcome is None:
            continue
        if isinstance(outcome, bool) or not isinstance(outcome, (int, float)) or not isfinite(float(outcome)):
            raise ValueError(f"{outcome_field} must be finite when present")

        context = row.get("decision_context") or {}
        if not isinstance(context, dict):
            raise ValueError("decision_context must be a mapping")
        assessment = context.get("direction_assessment") or {}
        if not isinstance(assessment, dict):
            assessment = {}
        market_regime = str(assessment.get("market_regime") or "UNKNOWN").upper()
        symbol, version = str(symbol).upper(), str(version)
        key = (symbol, version, side, market_regime)
        grouped.setdefault(key, []).append((timestamp, float(outcome)))

    dataset = []
    for (symbol, version, side, market_regime), observations in sorted(grouped.items()):
        observations.sort(key=lambda item: item[0])
        next_allowed_timestamp = 0
        for timestamp, outcome in observations:
            if timestamp < next_allowed_timestamp:
                continue
            group_id = f"{symbol}|{side}|{horizon}|{timestamp}"
            dataset.append({
                "strategy": version,
                "regime": f"{symbol}|{side}|{market_regime}",
                "symbol": symbol,
                "direction": side,
                "market_regime": market_regime,
                "net_pips": outcome,
                "independence_group": group_id,
                "entry_timestamp": timestamp,
                "label_end_timestamp": timestamp + minimum_cluster,
                "horizon": horizon,
                "research_only": True,
                "orders_submitted": False,
            })
            next_allowed_timestamp = timestamp + width

    dataset.sort(key=lambda item: (
        item["entry_timestamp"], item["symbol"], item["direction"],
        item["strategy"], item["market_regime"],
    ))
    return {
        "dataset_version": "nonoverlap-markouts-0.2",
        "horizon": horizon,
        "minimum_label_spacing_seconds": width,
        "raw_observation_count": len(rows),
        "independent_sample_count": len(dataset),
        "rows": dataset,
        "research_only": True,
        "orders_submitted": False,
    }
