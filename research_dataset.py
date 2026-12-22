"""Convert stored two-sided markouts into non-overlapping research samples.

The source journal records minute-level snapshots. Those snapshots are not
independent trades, so this adapter collapses each pair/side/strategy/horizon
into fixed, non-overlapping time blocks before statistical selection.
"""
from __future__ import annotations

from math import isfinite


HORIZONS_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}


def build_clustered_markout_dataset(rows, *, horizon="15m", cluster_seconds=None):
    """Return one mean outcome per symbol/side/strategy/regime time cluster.

    Each input row is a mapping from directional_outcome_observations. The
    cluster width defaults to the outcome horizon; callers may use a larger
    width, but cannot use a smaller width than the label horizon because that
    would allow overlapping labels into separate supposedly independent bins.

    The output is suitable for fit_regime_selector after the caller has
    reserved chronological validation/holdout periods. It is not a substitute
    for candidate-level stop/target backtesting.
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
    clusters = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be a mapping")
        symbol = row.get("symbol")
        version = row.get("strategy_version")
        side = row.get("side")
        timestamp = row.get("candle_timestamp")
        outcome = row.get(outcome_field)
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
        symbol = str(symbol).upper()
        version = str(version)
        cluster_start = (timestamp // width) * width
        regime = f"{symbol}|{side}|{market_regime}"
        key = (symbol, version, side, market_regime, cluster_start)
        bucket = clusters.setdefault(key, {"values": [], "timestamps": []})
        bucket["values"].append(float(outcome))
        bucket["timestamps"].append(timestamp)

    dataset = []
    for (symbol, version, side, market_regime, cluster_start), bucket in sorted(clusters.items()):
        values = bucket["values"]
        dataset.append({
            "strategy": version,
            "regime": f"{symbol}|{side}|{market_regime}",
            "symbol": symbol,
            "direction": side,
            "market_regime": market_regime,
            "net_pips": sum(values) / len(values),
            "independence_group": f"{symbol}|{side}|{version}|{horizon}|{cluster_start}",
            "cluster_start_timestamp": cluster_start,
            "cluster_end_timestamp": cluster_start + width,
            "first_observation_timestamp": min(bucket["timestamps"]),
            "last_observation_timestamp": max(bucket["timestamps"]),
            "observations_collapsed": len(values),
            "horizon": horizon,
            "research_only": True,
            "orders_submitted": False,
        })
    return {
        "dataset_version": "clustered-markouts-0.1",
        "horizon": horizon,
        "cluster_seconds": width,
        "raw_observation_count": len(rows),
        "resolved_observation_count": sum(len(item["values"]) for item in clusters.values()),
        "independent_cluster_count": len(dataset),
        "rows": dataset,
        "research_only": True,
        "orders_submitted": False,
    }
