"""Research-only strategy tournament with conservative OHLC trade simulation.

This module never connects to a broker or submits orders. Strategy candidates
must be generated using information available at their entry timestamp. The
tournament scores candidates on subsequent completed candles only.
"""
from math import isfinite, sqrt


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def simulate_candidate(candidate, candles, *, pip_size=0.0001, costs_pips=0.0):
    """Simulate one candidate; if SL and TP occur in one bar, assume SL first.

    Candidate fields: strategy, regime, direction, entry_index, entry_price,
    stop_price, target_price, max_holding_bars. Entry is assumed to have
    occurred at entry_price at entry_index; caller must supply executable-side
    pricing or account for spread in costs_pips.
    """
    if not isinstance(candidate, dict) or not isinstance(candles, (list, tuple)):
        raise ValueError("candidate and candles have invalid types")
    strategy = candidate.get("strategy")
    regime = candidate.get("regime")
    direction = candidate.get("direction")
    if not isinstance(strategy, str) or not strategy.strip():
        raise ValueError("strategy is required")
    if not isinstance(regime, str) or not regime.strip():
        raise ValueError("regime is required")
    if direction not in {"BUY", "SELL"}:
        raise ValueError("direction must be BUY or SELL")
    entry_index = candidate.get("entry_index")
    max_holding = candidate.get("max_holding_bars")
    if isinstance(entry_index, bool) or not isinstance(entry_index, int) or entry_index < 0:
        raise ValueError("entry_index must be a non-negative integer")
    if isinstance(max_holding, bool) or not isinstance(max_holding, int) or max_holding < 1:
        raise ValueError("max_holding_bars must be a positive integer")
    pip_size = _finite(pip_size, "pip_size")
    costs_pips = _finite(costs_pips, "costs_pips")
    entry = _finite(candidate.get("entry_price"), "entry_price")
    stop = _finite(candidate.get("stop_price"), "stop_price")
    target = _finite(candidate.get("target_price"), "target_price")
    if pip_size <= 0 or costs_pips < 0 or entry <= 0:
        raise ValueError("pip_size and entry_price must be positive; costs cannot be negative")
    if direction == "BUY" and not stop < entry < target:
        raise ValueError("BUY requires stop < entry < target")
    if direction == "SELL" and not target < entry < stop:
        raise ValueError("SELL requires target < entry < stop")
    if entry_index >= len(candles):
        return None

    entry_bar_index = candidate.get("entry_bar_index")
    if entry_bar_index is None:
        entry_bar_index = entry_index + 1
    elif (isinstance(entry_bar_index, bool) or not isinstance(entry_bar_index, int)
          or entry_bar_index < 1):
        raise ValueError("entry_bar_index must be a positive integer")
    if entry_bar_index >= len(candles):
        return None
    end = min(len(candles), entry_bar_index + max_holding)
    exit_price = None
    exit_index = None
    exit_reason = None
    observed_high = None
    observed_low = None
    for index in range(entry_bar_index, end):
        bar = candles[index]
        if not isinstance(bar, dict):
            raise ValueError(f"candle {index} must be a mapping")
        o = _finite(bar.get("open"), f"candle {index} open")
        h = _finite(bar.get("high"), f"candle {index} high")
        l = _finite(bar.get("low"), f"candle {index} low")
        c = _finite(bar.get("close"), f"candle {index} close")
        if min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
            raise ValueError(f"candle {index} has invalid OHLC")
        observed_high = h if observed_high is None else max(observed_high, h)
        observed_low = l if observed_low is None else min(observed_low, l)
        if direction == "BUY":
            stop_hit, target_hit = l <= stop, h >= target
            if stop_hit:  # Conservative tie-break, including bars touching both.
                exit_price = min(o, stop)
                exit_reason = "STOP"
            elif target_hit:
                exit_price = max(o, target)
                exit_reason = "TARGET"
        else:
            stop_hit, target_hit = h >= stop, l <= target
            if stop_hit:
                exit_price = max(o, stop)
                exit_reason = "STOP"
            elif target_hit:
                exit_price = min(o, target)
                exit_reason = "TARGET"
        if exit_price is not None:
            exit_index = index
            break

    if exit_price is None:
        exit_index = end - 1
        exit_price = _finite(candles[exit_index].get("close"), "time-stop close")
        exit_reason = "TIME"
    sign = 1.0 if direction == "BUY" else -1.0
    gross = sign * (exit_price - entry) / pip_size
    net = gross - costs_pips
    risk_pips = abs(entry - stop) / pip_size
    gross_r = gross / risk_pips
    net_r = net / risk_pips
    costs_r = costs_pips / risk_pips
    if direction == "BUY":
        mfe = (observed_high - entry) / pip_size
        mae = (observed_low - entry) / pip_size
    else:
        mfe = (entry - observed_low) / pip_size
        mae = (entry - observed_high) / pip_size
    result = {
        "entry_price": round(entry, 10),
        "exit_price": round(exit_price, 10),
        "strategy": strategy,
        "regime": regime,
        "direction": direction,
        "entry_index": entry_bar_index,
        "signal_index": candidate.get("signal_index", entry_index),
        "exit_index": exit_index,
        "exit_reason": exit_reason,
        "gross_pips": round(gross, 6),
        "costs_pips": round(costs_pips, 6),
        "net_pips": round(net, 6),
        "risk_pips": round(risk_pips, 6),
        "gross_r": round(gross_r, 8),
        "costs_r": round(costs_r, 8),
        "net_r": round(net_r, 8),
        "max_favorable_excursion_pips": round(mfe, 6),
        "max_adverse_excursion_pips": round(mae, 6),
        "holding_bars": exit_index - entry_bar_index + 1,
        "research_only": True,
        "orders_submitted": False,
    }
    if "independence_group" in candidate:
        result["independence_group"] = str(candidate["independence_group"])
    context = candidate.get("market_context")
    if isinstance(context, dict):
        result["market_context"] = dict(context)
    return result


def _metrics(rows):
    values = [float(row["net_pips"]) for row in rows]
    wins = [value for value in values if value > 0]
    losses = [-value for value in values if value < 0]
    gross_profit, gross_loss = sum(wins), sum(losses)
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    mean = sum(values) / len(values) if values else 0.0
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1) if len(values) > 1 else 0.0
    return {
        "trade_count": len(values),
        "win_rate": round(len(wins) / len(values), 4) if values else 0.0,
        "net_pips": round(sum(values), 4),
        "expectancy_pips": round(mean, 4),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (float("inf") if gross_profit else 0.0),
        "max_drawdown_pips": round(drawdown, 4),
        "standard_error_pips": round(sqrt(variance / len(values)), 6) if values else 0.0,
    }


def evaluate_tournament(trades, *, value_key="net_pips"):
    """Rank strategy/regime combinations using a selected completed outcome field."""
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    groups = {}
    for trade in trades:
        if not isinstance(trade, dict) or not {"strategy", "regime", "net_pips"} <= trade.keys():
            raise ValueError("each trade needs strategy, regime and net_pips")
        value = _finite(trade.get(value_key), value_key)
        key = (str(trade["strategy"]), str(trade["regime"]))
        # Keep only the metric value: copying each full trade/context dict into
        # the grouping structure multiplies peak memory on large tournaments.
        groups.setdefault(key, []).append({"net_pips": value})
    results = []
    for (strategy, regime), rows in sorted(groups.items()):
        results.append({"strategy": strategy, "regime": regime, **_metrics(rows)})
    return {"groups": results, "research_only": True, "orders_submitted": False}


def evaluate_directional_tournament(trades, *, value_key="net_r"):
    """Compare BUY and SELL outcomes per strategy/regime using independent R clusters."""
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    grouped = {}
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict) or not {
            "strategy", "regime", "direction", value_key
        } <= trade.keys():
            raise ValueError("directional trades need strategy, regime, direction and net_r")
        direction = trade["direction"]
        if direction not in {"BUY", "SELL"}:
            raise ValueError("direction must be BUY or SELL")
        value = _finite(trade[value_key], value_key)
        group = trade.get("independence_group")
        if not isinstance(group, str) or not group.strip():
            # Missing provenance is one unknown cluster, never independent rows.
            group = "UNCLUSTERED"
        raw_time = trade.get("entry_timestamp", trade.get("entry_index", index))
        timestamp = _finite(raw_time, "entry timestamp")
        key = (str(trade["strategy"]), str(trade["regime"]), direction, group)
        grouped.setdefault(key, []).append((value, timestamp))

    buckets = {}
    for (strategy, regime, direction, group), observations in grouped.items():
        cluster_value = sum(value for value, _ in observations) / len(observations)
        cluster_time = min(timestamp for _, timestamp in observations)
        buckets.setdefault((strategy, regime, direction), []).append(
            (cluster_time, cluster_value)
        )
    rows = []
    for (strategy, regime, direction), observations in sorted(buckets.items()):
        # Drawdown is path-dependent, so evaluate cluster outcomes chronologically.
        values = [value for _, value in sorted(observations)]
        metric_rows = [{"net_pips": value} for value in values]
        metrics = _metrics(metric_rows)
        rows.append({
            "strategy": strategy,
            "regime": regime,
            "direction": direction,
            "independent_cluster_count": len(values),
            "metrics_r": {
                "cluster_count": metrics["trade_count"],
                "win_rate": metrics["win_rate"],
                "net_r": round(metrics["net_pips"], 6),
                "expectancy_r": round(metrics["expectancy_pips"], 6),
                "profit_factor": metrics["profit_factor"],
                "max_drawdown_r": round(metrics["max_drawdown_pips"], 6),
                "standard_error_r": round(metrics["standard_error_pips"], 8),
            },
            "metric_unit": "R_per_independence_cluster",
        })
    return {
        "groups": rows,
        "research_only": True,
        "orders_submitted": False,
    }


def fit_regime_selector(trades, *, min_trades=48, confidence_z=2.576,
                         min_edge_pips=1.5):
    """Fit a strict regime selector from independent TRAINING clusters only.

    Minute-level rows are never treated as independent trades. A strategy is
    eligible only with enough distinct independence groups and a 99% lower
    confidence bound greater than the required net edge. Otherwise it is WAIT.
    """
    if isinstance(min_trades, bool) or not isinstance(min_trades, int) or min_trades < 2:
        raise ValueError("min_trades must be an integer >= 2")
    z = _finite(confidence_z, "confidence_z")
    edge = _finite(min_edge_pips, "min_edge_pips")
    if z <= 0 or edge <= 0:
        raise ValueError("confidence_z and min_edge_pips must be positive")
    report = evaluate_tournament(trades)
    by_regime = {}
    uncertainty = {}
    for row in report["groups"]:
        matching = [t for t in trades
                    if str(t["strategy"]) == row["strategy"]
                    and str(t["regime"]) == row["regime"]]
        grouped = {}
        for trade in matching:
            group = trade.get("independence_group")
            if group is not None and str(group).strip():
                grouped.setdefault(str(group), []).append(
                    _finite(trade["net_pips"], "net_pips"))
        if grouped:
            cluster_means = [sum(values) / len(values) for values in grouped.values()]
            sample_size = len(cluster_means)
            mean = sum(cluster_means) / sample_size
            variance = (sum((value - mean) ** 2 for value in cluster_means)
                        / (sample_size - 1)) if sample_size > 1 else 0.0
            standard_error = sqrt(variance / sample_size) if sample_size > 1 else float("inf")
            method = "independence_group_clustered"
        else:
            sample_size = 0
            mean = row["expectancy_pips"]
            standard_error = float("inf")
            method = "independence_groups_required"
        lower_bound = mean - z * standard_error if isfinite(standard_error) else None
        uncertainty[f'{row["strategy"]}|{row["regime"]}'] = {
            "sample_size": sample_size, "method": method,
            "standard_error": round(standard_error, 6)
            if isfinite(standard_error) else None,
            "lower_bound_pips": round(lower_bound, 6)
            if lower_bound is not None else None,
        }
        if sample_size < min_trades or lower_bound is None:
            continue
        if lower_bound > edge:
            by_regime.setdefault(row["regime"], []).append((lower_bound, row["strategy"]))
    selected = {
        regime: max(options, key=lambda item: (item[0], item[1]))[1]
        for regime, options in by_regime.items()
    }
    return {
        "selector_version": "regime-tournament-0.3",
        "strategy_by_regime": selected,
        "untrained_regimes": sorted({str(row["regime"]) for row in trades} - set(selected)),
        "uncertainty": uncertainty,
        "min_trades": min_trades,
        "confidence_z": z,
        "min_edge_pips": edge,
        "policy": "independent_clusters_99pct_lower_bound_above_1.5_pips",
        "research_only": True,
        "orders_submitted": False,
    }

def walk_forward_folds(total_bars, *, min_train_bars, validation_bars, step_bars=None, embargo_bars=4):
    """Return chronological expanding-window folds with a purge/embargo gap."""
    values = (total_bars, min_train_bars, validation_bars, embargo_bars)
    if any(isinstance(v, bool) or not isinstance(v, int) for v in values):
        raise ValueError("fold sizes must be integers")
    if total_bars < 1 or min_train_bars < 1 or validation_bars < 1 or embargo_bars < 0:
        raise ValueError("invalid fold sizes")
    step = validation_bars if step_bars is None else step_bars
    if isinstance(step, bool) or not isinstance(step, int) or step < 1:
        raise ValueError("step_bars must be a positive integer")
    folds = []
    validation_start = min_train_bars + embargo_bars
    while validation_start + validation_bars <= total_bars:
        folds.append({
            "train_start": 0,
            "train_end": validation_start - embargo_bars,
            "validation_start": validation_start,
            "validation_end": validation_start + validation_bars,
        })
        validation_start += step
    return folds


def evaluate_walk_forward(trades, *, total_bars, min_train_bars,
                          validation_bars, step_bars=None, embargo_bars=4,
                          min_trades=48, confidence_z=2.576,
                          min_edge_pips=1.5):
    """Fit on past outcomes, then score only later unseen validation outcomes.

    Each trade needs entry_index and label_end_index. The latter is the final
    candle used to determine its outcome, so overlapping labels are purged.
    """
    if not isinstance(trades, (list, tuple)):
        raise ValueError("trades must be a list or tuple")
    for trade in trades:
        if not isinstance(trade, dict) or not {
            "strategy", "regime", "net_pips", "entry_index", "label_end_index"
        } <= trade.keys():
            raise ValueError("walk-forward trades need strategy, regime, net_pips, entry_index and label_end_index")
        start, end = trade["entry_index"], trade["label_end_index"]
        if (isinstance(start, bool) or not isinstance(start, int)
                or isinstance(end, bool) or not isinstance(end, int)
                or start < 0 or end < start or end >= total_bars):
            raise ValueError("trade indices are invalid")
    folds = walk_forward_folds(
        total_bars, min_train_bars=min_train_bars,
        validation_bars=validation_bars, step_bars=step_bars,
        embargo_bars=embargo_bars,
    )
    results = []
    for fold in folds:
        training = [t for t in trades if t["label_end_index"] < fold["train_end"]]
        validation = [t for t in trades
                      if fold["validation_start"] <= t["entry_index"] < fold["validation_end"]
                      and t["label_end_index"] < fold["validation_end"]]
        selector = fit_regime_selector(
            training, min_trades=min_trades,
            confidence_z=confidence_z, min_edge_pips=min_edge_pips,
        )
        chosen = selector["strategy_by_regime"]
        selected = [t for t in validation
                    if chosen.get(str(t["regime"])) == str(t["strategy"])]

        # Correlated symbols/signals in one independence block are one
        # validation observation, not several votes for the same market move.
        # Use the block mean so a burst of duplicate candidates cannot inflate
        # validation trade count or dominate the reported expectancy.
        validation_clusters = {}
        for trade in selected:
            group = trade.get("independence_group")
            if not isinstance(group, str) or not group.strip():
                group = f"UNCLUSTERED|{trade.get('symbol', '')}|{trade['entry_index']}"
            key = (str(trade["strategy"]), str(trade["regime"]), group)
            validation_clusters.setdefault(key, []).append(trade)
        independent_selected = []
        for (strategy, regime, group), members in sorted(validation_clusters.items()):
            representative = dict(members[0])
            representative["net_pips"] = sum(
                _finite(member["net_pips"], "net_pips") for member in members
            ) / len(members)
            representative["cluster_member_count"] = len(members)
            if all("net_r" in member for member in members):
                representative["net_r"] = sum(
                    _finite(member["net_r"], "net_r") for member in members
                ) / len(members)
            independent_selected.append(representative)

        r_observations = [
            {**trade, "net_pips": _finite(trade["net_r"], "net_r")}
            for trade in independent_selected if "net_r" in trade
        ]
        results.append({
            **fold,
            "training_trade_count": len(training),
            "training_independent_cluster_count": len({
                (str(t["strategy"]), str(t["regime"]), str(t["independence_group"]))
                for t in training
                if isinstance(t.get("independence_group"), str)
                and t["independence_group"].strip()
            }),
            "validation_candidate_count": len(validation),
            "selected_trade_count": len(selected),
            "selected_independent_cluster_count": len(independent_selected),
            "wait_count": len(validation) - len(selected),
            "selected_strategies": chosen,
            "validation_metrics": _metrics(independent_selected),
            "validation_metric_unit": "mean_net_pips_per_independence_cluster",
            "validation_metrics_r": _metrics(r_observations),
            "validation_r_cluster_count": len(r_observations),
            "validation_r_metric_unit": "mean_net_r_per_independence_cluster",
            "research_only": True,
        })
    return {"folds": results, "research_only": True, "orders_submitted": False}
