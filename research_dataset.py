"""Build and score a leakage-aware dataset from stored directional markouts."""
from __future__ import annotations

from math import isfinite

HORIZONS_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400}


def build_clustered_markout_dataset(rows, *, horizon="15m", cluster_seconds=None):
    """Greedily de-overlap forward labels within pair/strategy/side.

    Regime is retained as a label, not used as an independence partition:
    otherwise one market interval can be counted more than once when regime
    labels change between overlapping observations.
    """
    if horizon not in HORIZONS_SECONDS:
        raise ValueError("horizon must be one of 5m, 15m, 1h or 4h")
    minimum = HORIZONS_SECONDS[horizon]
    width = minimum if cluster_seconds is None else cluster_seconds
    if isinstance(width, bool) or not isinstance(width, int) or width < minimum:
        raise ValueError("cluster_seconds must be an integer at least as large as the outcome horizon")
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a list or tuple")

    field = f"outcome_{horizon}_pips"
    grouped = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be a mapping")
        symbol, version, side = row.get("symbol"), row.get("strategy_version"), row.get("side")
        timestamp, outcome = row.get("candle_timestamp"), row.get(field)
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
            raise ValueError(f"{field} must be finite when present")
        context = row.get("decision_context") or {}
        if not isinstance(context, dict):
            raise ValueError("decision_context must be a mapping")
        assessment = context.get("direction_assessment") or {}
        if not isinstance(assessment, dict):
            assessment = {}
        regime = str(assessment.get("market_regime") or "UNKNOWN").upper()
        key = (str(symbol).upper(), str(version), side)
        grouped.setdefault(key, []).append((timestamp, float(outcome), regime))

    samples = []
    for (symbol, version, side), observations in sorted(grouped.items()):
        observations.sort(key=lambda item: item[0])
        next_allowed = 0
        seen_timestamps = set()
        for timestamp, outcome, regime in observations:
            if timestamp < next_allowed or timestamp in seen_timestamps:
                continue
            seen_timestamps.add(timestamp)
            samples.append({
                "strategy": version,
                "regime": f"{symbol}|{side}|{regime}",
                "symbol": symbol,
                "direction": side,
                "market_regime": regime,
                "net_pips": outcome,
                # Same pair/side/time gets same group across strategy versions.
                "independence_group": f"{symbol}|{side}|{horizon}|{timestamp}",
                "entry_timestamp": timestamp,
                "label_end_timestamp": timestamp + minimum,
                "horizon": horizon,
                "research_only": True,
                "orders_submitted": False,
            })
            next_allowed = timestamp + width

    samples.sort(key=lambda item: (
        item["entry_timestamp"], item["symbol"], item["direction"],
        item["strategy"], item["market_regime"],
    ))
    return {
        "dataset_version": "nonoverlap-markouts-0.3",
        "horizon": horizon,
        "minimum_label_spacing_seconds": width,
        "raw_observation_count": len(rows),
        "independent_sample_count": len(samples),
        "rows": samples,
        "research_only": True,
        "orders_submitted": False,
    }


def evaluate_clustered_markouts(rows, *, horizon="15m", cluster_seconds=None,
                                min_trades=30, confidence_z=1.96):
    """Run the same clustered samples through the research tournament selector.

    This is an evaluation adapter, not a training/deployment command. It does
    not write data, call a broker, or alter the production signal engine.
    """
    from research_tournament import evaluate_tournament, fit_regime_selector

    dataset = build_clustered_markout_dataset(
        rows, horizon=horizon, cluster_seconds=cluster_seconds
    )
    samples = dataset["rows"]
    return {
        "dataset": dataset,
        "tournament": evaluate_tournament(samples),
        "selector": fit_regime_selector(
            samples, min_trades=min_trades, confidence_z=confidence_z
        ),
        "research_only": True,
        "orders_submitted": False,
    }

 
def build_paired_strategy_dataset(rows, *, horizon="15m", cluster_seconds=None):
    """Keep only identical pair/side/time/regime samples shared by strategies.

    This complete-case panel prevents strategy versions from being compared on
    different market moments. Timestamps missing from any strategy are not
    used for paired comparisons.
    """
    dataset = build_clustered_markout_dataset(
        rows, horizon=horizon, cluster_seconds=cluster_seconds
    )
    buckets = {}
    for sample in dataset["rows"]:
        key = (
            sample["symbol"], sample["direction"], sample["horizon"],
            sample["entry_timestamp"], sample["market_regime"],
        )
        buckets.setdefault(key, []).append(sample)

    paired = []
    for members in buckets.values():
        by_strategy = {}
        for member in members:
            by_strategy.setdefault(member["strategy"], member)
        if len(by_strategy) < 2:
            continue
        paired.extend(by_strategy[name] for name in sorted(by_strategy))

    return {
        **dataset,
        "dataset_version": "paired-nonoverlap-markouts-0.4",
        "rows": paired,
        "independent_sample_count": len(paired),
        "paired_market_moments": len({
            (item["symbol"], item["direction"], item["horizon"],
             item["entry_timestamp"], item["market_regime"])
            for item in paired
        }),
        "strategy_names": sorted({item["strategy"] for item in paired}),
    }



_CONTEXT_NUMERIC_FEATURES = (
    "atr_price", "atr_fast_to_slow_ratio", "ema_separation_atr",
    "ema20_slope_5bar_atr", "directional_efficiency_10bar", "rsi14",
    "close_position_20bar_range", "body_to_range", "upper_wick_to_range",
    "lower_wick_to_range", "utc_hour", "utc_weekday",
)


def build_context_supervised_dataset(trades, *, min_abs_net_pips=0.0, min_abs_net_r=0.0):
    """Create leakage-controlled labels from simulated outcomes and causal context.

    Only an explicit allowlist of decision-time market_context fields becomes
    model input. P&L, exit details, timestamps and post-entry excursions are
    metadata/labels only and can never enter the feature vector.
    """
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    if (isinstance(min_abs_net_pips, bool)
            or not isinstance(min_abs_net_pips, (int, float))
            or not isfinite(float(min_abs_net_pips))
            or min_abs_net_pips < 0):
        raise ValueError("min_abs_net_pips must be finite and non-negative")

    if (isinstance(min_abs_net_r, bool)
            or not isinstance(min_abs_net_r, (int, float))
            or not isfinite(float(min_abs_net_r)) or min_abs_net_r < 0):
        raise ValueError("min_abs_net_r must be finite and non-negative")

    samples = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"trade {index} must be a mapping")
        outcome = trade.get("net_pips")
        if (isinstance(outcome, bool) or not isinstance(outcome, (int, float))
                or not isfinite(float(outcome))):
            continue
        outcome = float(outcome)
        if abs(outcome) <= float(min_abs_net_pips):
            continue
        risk_pips = trade.get("risk_pips")
        if (isinstance(risk_pips, bool) or not isinstance(risk_pips, (int, float))
                or not isfinite(float(risk_pips)) or float(risk_pips) <= 0):
            continue
        net_r = outcome / float(risk_pips)
        if abs(net_r) <= float(min_abs_net_r):
            continue
        context = trade.get("market_context")
        if not isinstance(context, dict):
            continue

        features = {}
        valid = True
        for name in _CONTEXT_NUMERIC_FEATURES:
            value = context.get(name)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not isfinite(float(value))):
                valid = False
                break
            features[name] = float(value)
        candle_direction = context.get("candle_direction")
        if candle_direction not in {"UP", "DOWN", "FLAT"}:
            valid = False
        # Direction is known at decision time and must be an input: without it,
        # the classifier pools BUY and SELL outcomes and cannot learn side-specific
        # conditional success probabilities.
        candidate_direction = trade.get("direction")
        if candidate_direction not in {"BUY", "SELL"}:
            valid = False
        candidate_strategy = trade.get("strategy")
        market_regime = trade.get("regime")
        if not isinstance(candidate_strategy, str) or not candidate_strategy.strip():
            valid = False
        if not isinstance(market_regime, str) or not market_regime.strip():
            valid = False
        if not valid:
            continue

        timestamp = trade.get("entry_timestamp")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
            continue
        group = trade.get("independence_group")
        if not isinstance(group, str) or not group:
            continue
        label_end_timestamp = trade.get("exit_timestamp")
        if (isinstance(label_end_timestamp, bool)
                or not isinstance(label_end_timestamp, int)
                or label_end_timestamp <= timestamp):
            continue
        samples.append({
            "features": {
                **features,
                "candle_direction": candle_direction,
                "candidate_direction": candidate_direction,
                "candidate_strategy": candidate_strategy,
                "market_regime": market_regime,
            },
            "target": 1 if net_r > 0 else 0,
            "net_pips": outcome,
            "net_r": round(net_r, 8),
            "stress_net_r_1_5x_spread": (
                float(trade["stress_net_r_1_5x_spread"])
                if trade.get("stress_net_r_1_5x_spread") is not None else None
            ),
            "stress_net_r_2x_spread": (
                float(trade["stress_net_r_2x_spread"])
                if trade.get("stress_net_r_2x_spread") is not None else None
            ),
            "symbol": str(trade.get("symbol") or "UNKNOWN"),
            "strategy": str(trade.get("strategy") or "UNKNOWN"),
            "regime": str(trade.get("regime") or "UNKNOWN"),
            "direction": str(trade.get("direction") or "UNKNOWN"),
            "entry_timestamp": timestamp,
            "label_end_timestamp": label_end_timestamp,
            "independence_group": group,
        })

    samples.sort(key=lambda item: (
        item["entry_timestamp"], item["symbol"], item["strategy"],
        item["direction"],
    ))
    # Multiple strategies/pairs inside one overlapping market block are not
    # independent training votes. Give each block total weight 1.0 so a busy
    # block cannot dominate a model fit merely by producing more candidates.
    cluster_sizes = {}
    for sample in samples:
        group = sample["independence_group"]
        cluster_sizes[group] = cluster_sizes.get(group, 0) + 1
    for sample in samples:
        sample["cluster_sample_weight"] = round(
            1.0 / cluster_sizes[sample["independence_group"]], 8
        )
    return {
        "dataset_version": "causal-context-supervised-0.4",
        "feature_names": [
            *_CONTEXT_NUMERIC_FEATURES, "candle_direction", "candidate_direction",
            "candidate_strategy", "market_regime",
        ],
        "target_definition": "1=positive net R; 0=negative net R; rows inside min_abs_net_r are excluded",
        "label_count": len(samples),
        "independent_group_count": len({item["independence_group"] for item in samples}),
        "rows": samples,
        "training_performed": False,
        "research_only": True,
        "orders_submitted": False,
    }


def count_overlapping_market_groups(trades):
    """Count transitive overlap components without copying trade dictionaries."""
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    ordered = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"trade {index} must be a mapping")
        start, end = trade.get("entry_timestamp"), trade.get("exit_timestamp")
        if (isinstance(start, bool) or not isinstance(start, int) or start <= 0
                or isinstance(end, bool) or not isinstance(end, int) or end <= start):
            raise ValueError("each trade needs a valid positive entry/exit interval")
        ordered.append((start, end, index))
    ordered.sort(key=lambda item: (item[0], item[1], item[2]))
    component_count = 0
    component_end = None
    for start, end, _ in ordered:
        if component_end is None or start > component_end:
            component_count += 1
            component_end = end
        else:
            component_end = max(component_end, end)
    return component_count


def assign_overlapping_market_groups(trades):
    """Assign one independence group to every transitively overlapping label interval.

    Unlike fixed UTC buckets, interval components cannot split correlated
    cross-symbol trades merely because they straddle a clock boundary.
    """
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    ordered = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"trade {index} must be a mapping")
        start, end = trade.get("entry_timestamp"), trade.get("exit_timestamp")
        if (isinstance(start, bool) or not isinstance(start, int) or start <= 0
                or isinstance(end, bool) or not isinstance(end, int) or end <= start):
            raise ValueError("each trade needs a valid positive entry/exit interval")
        ordered.append((start, end, index))
    ordered.sort(key=lambda item: (item[0], item[1], item[2]))

    groups = {}
    component_index = -1
    component_start = None
    component_end = None
    for start, end, original_index in ordered:
        if component_end is None or start > component_end:
            component_index += 1
            component_start = start
            component_end = end
        else:
            component_end = max(component_end, end)
        groups[original_index] = f"OVERLAP_BLOCK|{component_index}|{component_start}"
    return [
        {**trade, "independence_group": groups[index]}
        for index, trade in enumerate(trades)
    ]



def assign_time_block_market_groups(trades, *, block_seconds):
    """Cluster model observations into bounded, shared UTC market blocks.

    Unlike transitive interval components, a chain of overlapping labels cannot
    merge an entire multi-day segment into one cluster. All symbols and strategies
    in the same UTC block share one group, and the walk-forward evaluator still
    applies a label-horizon embargo and purges groups shared with validation.
    """
    if isinstance(block_seconds, bool) or not isinstance(block_seconds, int) or block_seconds < 1:
        raise ValueError("block_seconds must be a positive integer")
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    grouped = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"trade {index} must be a mapping")
        timestamp = trade.get("entry_timestamp")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
            raise ValueError("each trade needs a valid positive entry_timestamp")
        block_start = timestamp - (timestamp % block_seconds)
        grouped.append({
            **trade,
            "independence_group": f"UTC_TIME_BLOCK|{block_seconds}|{block_start}",
        })
    return grouped
