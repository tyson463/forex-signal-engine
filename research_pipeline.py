"""Research-only orchestration from paginated candle history to simulated outcomes."""

# Validation trigger: exercise production quote paging and market-data lease safeguards.
from __future__ import annotations

from candidate_generator import generate_research_candidates
PERIOD_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
from research_tournament import (evaluate_directional_tournament, evaluate_tournament,
                                  evaluate_walk_forward, simulate_candidate)
from research_dataset import (assign_overlapping_market_groups, assign_time_block_market_groups, build_context_supervised_dataset)
from research_model import evaluate_supervised_walk_forward
from specialist_strategy_discovery import (discover_specialists, validate_specialist_assignments)
from research_promotion_gate import (DEFAULT_STRATEGIES, promotion_gate, rank_strategy_cells, rolling_purged_oos)
from full_ecosystem_report import build_full_ecosystem_report


def _utc_session(timestamp):
    """Stable UTC session buckets, not DST-aware local sessions."""
    from datetime import datetime, timezone
    hour = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).hour
    if hour < 7:
        return "ASIA_UTC"
    if hour < 12:
        return "LONDON_UTC"
    if hour < 16:
        return "LONDON_NY_OVERLAP_UTC"
    if hour < 21:
        return "NEW_YORK_UTC"
    return "ROLLOVER_UTC"


def run_research_tournament(history_result, *, pip_sizes, spreads_pips,
                            max_holding_bars=16, spreads_pips_by_utc_hour=None,
                            checkpoint=None):
    """Simulate candidates only inside complete contiguous candle segments.

    Candidates without their full maximum holding window are excluded rather
    than given artificially short time exits. Spread is charged once. This
    function has no broker execution or database-write path.
    """
    if not isinstance(history_result, dict) or not isinstance(history_result.get("history"), dict):
        raise ValueError("history_result must contain a history mapping")
    if not isinstance(pip_sizes, dict) or not isinstance(spreads_pips, dict):
        raise ValueError("pip_sizes and spreads_pips must be mappings")
    if spreads_pips_by_utc_hour is not None and not isinstance(spreads_pips_by_utc_hour, dict):
        raise ValueError("spreads_pips_by_utc_hour must be a mapping")
    if (isinstance(max_holding_bars, bool) or not isinstance(max_holding_bars, int)
            or max_holding_bars < 1):
        raise ValueError("max_holding_bars must be a positive integer")

    def check(stage):
        if checkpoint is not None:
            checkpoint(stage)

    all_trades = []
    segment_lengths = {}
    symbol_reports = {}
    totals = {"segments_seen": 0, "segments_used": 0, "candidates": 0,
              "simulated": 0, "incomplete_horizon_skipped": 0,
              "rejected_candidates": 0}
    for symbol, item in sorted(history_result["history"].items()):
        check("before_symbol")
        if not isinstance(item, dict):
            continue
        period = item.get("timeframe")
        if period not in PERIOD_SECONDS:
            symbol_reports[symbol] = {"error": "unsupported timeframe"}
            continue
        if symbol not in pip_sizes or symbol not in spreads_pips:
            symbol_reports[symbol] = {"error": "pip size or spread is missing"}
            continue
        segments = item.get("segments")
        if not isinstance(segments, list):
            symbol_reports[symbol] = {"error": "contiguous segments are missing"}
            continue

        symbol_trades = []
        symbol_rejections = []
        walk_forward_segments = []
        for segment_number, candles in enumerate(segments):
            check("before_segment")
            totals["segments_seen"] += 1
            if not isinstance(candles, list) or len(candles) < 62:
                continue
            totals["segments_used"] += 1
            segment_lengths[(symbol, segment_number)] = len(candles)
            generated = generate_research_candidates(
                candles, symbol=symbol,
                timeframe_seconds=PERIOD_SECONDS[period],
                pip_size=pip_sizes[symbol],
                spread_pips=spreads_pips[symbol],
                spread_pips_by_utc_hour=(spreads_pips_by_utc_hour or {}).get(symbol),
                max_holding_bars=max_holding_bars,
            )
            totals["candidates"] += generated["candidate_count"]
            totals["rejected_candidates"] += generated.get("rejected_candidate_count", 0)
            symbol_rejections.extend(generated.get("rejections", []))
            segment_trades = []
            for candidate in generated["candidates"]:
                check("before_candidate_simulation")
                if candidate["entry_index"] + max_holding_bars > len(candles):
                    totals["incomplete_horizon_skipped"] += 1
                    totals["rejected_candidates"] += 1
                    symbol_rejections.append({
                        "reason": "insufficient_forward_holding_window",
                        "symbol": symbol, "strategy": candidate["strategy"],
                        "direction": candidate["direction"],
                        "regime": candidate.get("regime"),
                        "utc_session": candidate.get("utc_session"),
                        "entry_timestamp": int(candidate["entry_timestamp"]),
                        "available_bars": max(0, len(candles) - candidate["entry_index"]),
                        "required_bars": max_holding_bars,
                    })
                    continue
                # Compare alternative fixed-R exits on the same entry signal.
                # All variants share the same event cluster so they cannot inflate
                # independent evidence against one another.
                entry = float(candidate["entry_price"])
                stop = float(candidate["stop_price"])
                risk_distance = abs(entry - stop)
                for exit_profile, target_r in (
                    ("fixed_1r", 1.0),
                    ("fixed_1_5r", 1.5),
                    ("fixed_2r", 2.0),
                ):
                    profile_candidate = dict(candidate)
                    profile_candidate["target_price"] = (
                        entry + risk_distance * target_r
                        if candidate["direction"] == "BUY"
                        else entry - risk_distance * target_r
                    )
                    trade = simulate_candidate(
                        profile_candidate, candles, pip_size=pip_sizes[symbol],
                        costs_pips=candidate["costs_pips"],
                    )
                    if trade is None:
                        continue
                    entry_ts = int(candidate["entry_timestamp"])
                    exit_ts = int(candles[trade["exit_index"]]["timestamp"]) + PERIOD_SECONDS[period]
                    spread_cost = float(candidate["costs_pips"])
                    trade["stress_net_pips_1_5x_spread"] = round(
                        float(trade["gross_pips"]) - 1.5 * spread_cost, 6)
                    trade["stress_net_pips_2x_spread"] = round(
                        float(trade["gross_pips"]) - 2.0 * spread_cost, 6)
                    risk_pips = float(trade["risk_pips"])
                    trade["stress_net_r_1_5x_spread"] = round(
                        trade["stress_net_pips_1_5x_spread"] / risk_pips, 8)
                    trade["stress_net_r_2x_spread"] = round(
                        trade["stress_net_pips_2x_spread"] / risk_pips, 8)
                    trade["cost_model"] = "per_trade_spread_only_proxy"
                    trade.update({
                        "symbol": symbol, "timeframe": period,
                        "strategy": candidate["strategy"],
                        "regime": candidate["regime"],
                        "entry_price": float(candidate["entry_price"]),
                        "timeframe": period,
                        "direction": candidate["direction"],
                        "market_context": candidate.get("market_context"),
                        "strategy_version": candidate["strategy_version"],
                        "signal_timestamp": int(candidate["signal_timestamp"]),
                        "entry_timestamp": entry_ts, "exit_timestamp": exit_ts,
                        "segment_number": segment_number,
                        "session": _utc_session(entry_ts),
                        "exit_profile": exit_profile,
                        "label_end_index": trade["exit_index"],
                        "independence_group": f"PENDING_OVERLAP_CLUSTER|{entry_ts}",
                        "research_only": True, "orders_submitted": False,
                    })
                    symbol_trades.append(trade)
                    segment_trades.append(trade)
                    all_trades.append(trade)
                    totals["simulated"] += 1

            # Cluster overlapping outcome intervals before per-segment walk-forward
            # fitting. Otherwise repeated signals on the same market move can be
            # counted as independent training evidence. Cross-symbol clustering is
            # still applied globally below for the combined tournament.
            segment_trades = assign_overlapping_market_groups(segment_trades)

            # Each contiguous segment is validated independently. Local candle
            # indices never leak across real market gaps or weekend boundaries.
            if len(candles) >= 200:
                check("before_segment_walk_forward")
                train_bars = max(120, int(len(candles) * 0.50))
                validation_bars = max(60, int(len(candles) * 0.20))
                embargo_bars = max_holding_bars
                walk_forward_segments.append({
                    "segment_number": segment_number,
                    "bar_count": len(candles),
                    "baseline": evaluate_walk_forward(
                        segment_trades, total_bars=len(candles),
                        min_train_bars=train_bars,
                        validation_bars=validation_bars,
                        step_bars=validation_bars,
                        embargo_bars=embargo_bars,
                    ),
                    "spread_1_5x": evaluate_walk_forward(
                        [{**trade, "net_pips": trade["stress_net_pips_1_5x_spread"],
                      "net_r": trade["stress_net_r_1_5x_spread"]}
                         for trade in segment_trades],
                        total_bars=len(candles), min_train_bars=train_bars,
                        validation_bars=validation_bars,
                        step_bars=validation_bars, embargo_bars=embargo_bars,
                    ),
                    "spread_2x": evaluate_walk_forward(
                        [{**trade, "net_pips": trade["stress_net_pips_2x_spread"],
                      "net_r": trade["stress_net_r_2x_spread"]}
                         for trade in segment_trades],
                        total_bars=len(candles), min_train_bars=train_bars,
                        validation_bars=validation_bars,
                        step_bars=validation_bars, embargo_bars=embargo_bars,
                    ),
                    "research_only": True, "orders_submitted": False,
                })
                check("after_segment_walk_forward")
            else:
                walk_forward_segments.append({
                    "segment_number": segment_number,
                    "bar_count": len(candles),
                    "status": "insufficient_segment_length",
                    "research_only": True, "orders_submitted": False,
                })

        symbol_reports[symbol] = {
            "timeframe": period, "segments_seen": len(segments),
            "trade_count": len(symbol_trades),
            "rejected_candidate_count": len(symbol_rejections),
            "rejections": symbol_rejections,
            "rejection_reasons": {reason: sum(1 for item in symbol_rejections if item["reason"] == reason)
                                  for reason in sorted({item["reason"] for item in symbol_rejections})},
            "metrics": evaluate_tournament(symbol_trades),
            "walk_forward_segments": walk_forward_segments,
            "research_only": True, "orders_submitted": False,
        }

    check("before_global_validation")
    # Keep overlap components for the legacy per-segment diagnostics only.
    # Specialist discovery must use the same bounded, cross-symbol UTC market
    # blocks as the supervised dataset; transitive overlap chains can otherwise
    # collapse long runs of distinct opportunities into one evidence cluster.
    overlap_clustered_trades = assign_overlapping_market_groups(all_trades)
    # Preserve a daily audit trail for every simulated outcome. Values are in
    # pips and R; no account-currency conversion is implied by these metrics.
    from collections import defaultdict
    from datetime import datetime, timezone
    daily_signal_sets = defaultdict(set)
    cell_signal_sets = defaultdict(set)
    daily = defaultdict(lambda: {
        "trade_count": 0, "wins": 0, "losses": 0,
        "gross_profit_pips": 0.0, "gross_loss_pips": 0.0,
        "net_pips": 0.0, "net_r": 0.0, "cells": defaultdict(lambda: {
            "trade_count": 0, "wins": 0, "losses": 0,
            "gross_profit_pips": 0.0, "gross_loss_pips": 0.0,
            "net_pips": 0.0, "net_r": 0.0,
        }),
    })
    for trade in all_trades:
        day = datetime.fromtimestamp(int(trade["entry_timestamp"]), tz=timezone.utc).date().isoformat()
        cell_key = "|".join((trade["strategy"], trade["symbol"], trade["direction"], trade["exit_profile"]))
        signal_key = (trade["strategy"], trade["symbol"], trade["direction"], int(trade["entry_timestamp"]))
        daily_signal_sets[day].add(signal_key)
        cell_signal_sets[(day, cell_key)].add(signal_key)
        for target in (daily[day], daily[day]["cells"][cell_key]):
            net = float(trade["net_pips"])
            target["trade_count"] += 1
            target["wins"] += int(net > 0)
            target["losses"] += int(net < 0)
            target["gross_profit_pips"] += max(net, 0.0)
            target["gross_loss_pips"] += abs(min(net, 0.0))
            target["net_pips"] += net
            target["net_r"] += float(trade["net_r"])
    daily_performance = {}
    for day, values in sorted(daily.items()):
        cells = {}
        for key, metrics in sorted(values["cells"].items()):
            cells[key] = {name: round(value, 6) if isinstance(value, float) else value
                          for name, value in metrics.items()}
        daily_performance[day] = {
            **{name: round(value, 6) if isinstance(value, float) else value
               for name, value in values.items() if name != "cells"},
            "unique_signal_count": len(daily_signal_sets[day]),
            "by_strategy_symbol_direction_and_exit_profile": {
                key: {**metrics, "unique_signal_count": len(cell_signal_sets[(day, key)])}
                for key, metrics in cells.items()
            },
        }
    rejected_candidates = [
        rejection
        for report in symbol_reports.values()
        for rejection in report.get("rejections", [])
    ]
    rejection_breakdown = {}
    daily_rejection_performance = {}
    for rejection in rejected_candidates:
        dimensions = ("reason", "symbol", "strategy", "direction", "regime", "utc_session")
        key = "|".join(str(rejection.get(field) or "UNATTRIBUTED") for field in dimensions)
        rejection_breakdown[key] = rejection_breakdown.get(key, 0) + 1
        timestamp = rejection.get("entry_timestamp")
        if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
            day = datetime.fromtimestamp(int(timestamp), tz=timezone.utc).date().isoformat()
        else:
            day = "UNKNOWN_DATE"
        daily_cell_key = "|".join(str(rejection.get(field) or "UNATTRIBUTED") for field in (
            "symbol", "strategy", "direction", "regime", "utc_session", "reason"
        ))
        day_report = daily_rejection_performance.setdefault(day, {
            "rejected_candidate_count": 0, "by_pair_strategy_direction_regime_session_and_reason": {}
        })
        day_report["rejected_candidate_count"] += 1
        cells = day_report["by_pair_strategy_direction_regime_session_and_reason"]
        cells[daily_cell_key] = cells.get(daily_cell_key, 0) + 1
    maximum_period_seconds = max(
        (PERIOD_SECONDS.get(item.get("timeframe"), 0)
         for item in history_result["history"].values() if isinstance(item, dict)),
        default=0,
    )
    # Use one bounded UTC grouping definition for specialist discovery,
    # specialist ranking, rolling purged OOS validation and supervised learning.
    # Blocks are twice the maximum outcome horizon; downstream evaluators retain
    # their full-horizon embargo and shared-group purging.
    independence_block_seconds = max(1, 2 * max_holding_bars * maximum_period_seconds)
    time_blocked_trades = assign_time_block_market_groups(
        all_trades, block_seconds=independence_block_seconds,
    )
    supervised_trades = time_blocked_trades
    supervised_dataset = build_context_supervised_dataset(supervised_trades)
    overlap_group_count = len({
        trade["independence_group"] for trade in overlap_clustered_trades
    })
    time_block_group_count = len({
        trade["independence_group"] for trade in time_blocked_trades
    })

    # Complete cell matrix plus rolling purged OOS validation. All strategies
    # remain in the research universe; the promotion gate is a shortlist only.
    strategy_universe = tuple(dict.fromkeys(
        (*DEFAULT_STRATEGIES, *(trade["strategy"] for trade in all_trades))
    ))
    specialist_rankings = rank_strategy_cells(
        time_blocked_trades, strategies=strategy_universe,
        min_samples=48, min_independent_groups=30, alpha=0.01,
    )
    specialist_rolling_oos = rolling_purged_oos(
        time_blocked_trades, strategies=strategy_universe, folds=4,
        min_train_samples=48, min_train_groups=30,
        min_validation_samples=24, min_validation_groups=15, alpha=0.01,
    )
    specialist_promotion_gate = promotion_gate(
        specialist_rolling_oos, max_promotions=2, min_passing_folds=3,
    )

    # Fit on the first 70% of each contiguous segment; score only the untouched
    # final 30%. Training labels must finish before the split; holdout labels
    # must start and finish within the holdout. Gaps never join segments.
    specialist_training = []
    specialist_validation = []
    for trade in time_blocked_trades:
        segment_key = (trade["symbol"], trade["segment_number"])
        segment_length = segment_lengths.get(segment_key)
        if not segment_length:
            continue
        split = int(segment_length * 0.70)
        if trade["label_end_index"] < split:
            specialist_training.append(trade)
        elif trade["entry_index"] >= split and trade["label_end_index"] < segment_length:
            specialist_validation.append(trade)
    # Purge any holdout observation sharing a market-event cluster with training.
    training_cluster_ids = {
        trade.get("independence_group") for trade in specialist_training
        if trade.get("independence_group")
    }
    specialist_validation = [
        trade for trade in specialist_validation
        if trade.get("independence_group") not in training_cluster_ids
    ]
    specialist_discovery = discover_specialists(
        specialist_training, min_trades=48, min_independent_clusters=30,
        min_edge_r=0.0, value_key="net_r", alpha=0.01,
    )
    specialist_validation_report = validate_specialist_assignments(
        specialist_training, specialist_validation,
        min_trades=48, min_independent_clusters=30,
        validation_min_trades=24, validation_min_independent_clusters=15,
        min_edge_r=0.0, value_key="net_r", alpha=0.01,
    )
    supervised_rows = supervised_dataset["rows"]
    check("before_supervised_model_evaluation")
    supervised_model_evaluation = evaluate_supervised_walk_forward(
        supervised_rows,
        folds=3,
        min_train_groups=48,
        min_validation_groups=12,
        embargo_seconds=max_holding_bars * maximum_period_seconds,
    )
    supervised_groups = {}
    label_counts = {"positive": 0, "negative": 0}
    direction_counts = {}
    strategy_regime_counts = {}
    check("before_supervised_dataset_summary")
    for sample in supervised_rows:
        label = "positive" if sample["target"] == 1 else "negative"
        label_counts[label] += 1
        direction = sample["direction"]
        direction_counts.setdefault(direction, {"positive": 0, "negative": 0})
        direction_counts[direction][label] += 1
        group = sample["independence_group"]
        supervised_groups[group] = supervised_groups.get(group, 0.0) + sample["cluster_sample_weight"]
        key = sample["strategy"] + "|" + sample["regime"]
        strategy_regime_counts[key] = strategy_regime_counts.get(key, 0) + 1
    supervised_dataset_summary = {
        "dataset_version": supervised_dataset["dataset_version"],
        "feature_names": supervised_dataset["feature_names"],
        "eligible_label_count": supervised_dataset["label_count"],
        "independent_group_count": supervised_dataset["independent_group_count"],
        "independence_block_seconds": independence_block_seconds,
        "label_counts": label_counts,
        "direction_label_counts": direction_counts,
        "strategy_regime_sample_counts": strategy_regime_counts,
        "cluster_weight_sum_min": round(min(supervised_groups.values()), 8) if supervised_groups else None,
        "cluster_weight_sum_max": round(max(supervised_groups.values()), 8) if supervised_groups else None,
        "training_performed": supervised_model_evaluation["training_performed"],
        "model_evaluation_status": supervised_model_evaluation["status"],
        "research_gate_passed": supervised_model_evaluation.get("research_gate_passed", False),
        "promotion_eligible": False,
        "research_only": True,
        "orders_submitted": False,
    }

    full_ecosystem_report = build_full_ecosystem_report(
        all_trades, rejected_candidates=rejected_candidates,
        strategy_universe=strategy_universe, rolling_oos=specialist_rolling_oos,
        symbols=tuple(history_result["history"].keys()),
    )

    return {
        "full_ecosystem_report": full_ecosystem_report,
        "symbols": symbol_reports, "trade_count": len(all_trades),
        "trades": all_trades, "tournament": evaluate_tournament(all_trades),
        "directional_tournament": evaluate_directional_tournament(all_trades),
        "specialist_discovery": specialist_discovery,
        "specialist_rankings": specialist_rankings,
        "specialist_rolling_oos": specialist_rolling_oos,
        "specialist_promotion_gate": specialist_promotion_gate,
        "specialist_validation": specialist_validation_report,
        "cost_sensitivity": {
            "baseline": evaluate_tournament(all_trades),
            "spread_1_5x": evaluate_tournament(all_trades, value_key="stress_net_pips_1_5x_spread"),
            "spread_2x": evaluate_tournament(all_trades, value_key="stress_net_pips_2x_spread"),
        },
        "directional_cost_sensitivity": {
            "baseline": evaluate_directional_tournament(all_trades),
            "spread_1_5x": evaluate_directional_tournament(all_trades, value_key="stress_net_r_1_5x_spread"),
            "spread_2x": evaluate_directional_tournament(all_trades, value_key="stress_net_r_2x_spread"),
        },
        "cost_model": {
            "type": "per_trade_spread_only_proxy",
            "hourly_entry_profile_used": bool(spreads_pips_by_utc_hour),
            "spread_estimator": "utc_hour_empirical_p90_with_overall_p90_fallback" if spreads_pips_by_utc_hour else "caller_supplied_per_symbol_spread",
            "commission_included": False, "slippage_included": False,
            "swap_included": False, "production_eligible": False,
        },
        "totals": totals, "daily_performance": daily_performance,
        "rejected_candidate_count": len(rejected_candidates),
        "rejected_candidates": rejected_candidates,
        "daily_rejection_performance": daily_rejection_performance,
        "rejection_diagnostics": {
            "grouping_dimensions": [
                "reason", "symbol", "strategy", "direction", "regime", "utc_session"
            ],
            "counts_by_reason_pair_strategy_direction_regime_session": rejection_breakdown,
            "unattributed_legacy_rejections_retained": True,
        },
        "independence_grouping_diagnostics": {
            "method_used_for_specialist_discovery_ranking_and_oos": "bounded_utc_time_blocks",
            "method_used_for_per_segment_walk_forward": "transitive_overlapping_outcome_intervals",
            "block_seconds": independence_block_seconds,
            "overlap_component_group_count": overlap_group_count,
            "bounded_time_block_group_count": time_block_group_count,
            "trade_count": len(all_trades),
            "specialist_and_supervised_grouping_aligned": True,
        },
        "supervised_dataset_summary": supervised_dataset_summary,
        "supervised_model_evaluation": supervised_model_evaluation,
        "supervised_dataset": supervised_dataset,
        "research_only": True, "execution_enabled": False, "orders_submitted": False,
    }
