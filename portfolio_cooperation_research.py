"""Risk- and position-aware pairwise strategy cooperation replay.

The replay combines already-simulated strategy outcomes. It is a research
counterfactual, not an order simulator: costs remain the supplied spread-only
proxy and no broker execution or capital-currency conversion is inferred.
"""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations
from math import isfinite


def _finite(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise ValueError(f"{field} must be finite")
    return float(value)


def _partition(rows):
    ordered = sorted(rows, key=lambda r: (
        int(r["signal_timestamp"]), str(r.get("strategy", r.get("event_id", "")))
    ))
    times = sorted({int(r["signal_timestamp"]) for r in ordered})
    if len(times) < 5:
        ranges = {"training": (times[0], times[-1]) if times else None,
                  "validation": None, "holdout": None}
        return {"training": ordered, "validation": [], "holdout": [],
                "ranges": ranges, "purged_groups": 0, "purged_group_ids": set(),
                "status": "INSUFFICIENT_CHRONOLOGICAL_EVENTS"}
    a, b = max(1, int(len(times) * 0.60)), max(2, int(len(times) * 0.80))
    b = min(b, len(times) - 1)
    ranges = {
        "training": (times[0], times[a - 1]),
        "validation": (times[a], times[b - 1]) if b > a else None,
        "holdout": (times[b], times[-1]),
    }
    group_parts = defaultdict(set)
    for name, bounds in ranges.items():
        if bounds is None:
            continue
        start, end = bounds
        for row in ordered:
            timestamp = int(row["signal_timestamp"])
            if start <= timestamp <= end:
                group = str(row.get("independence_group") or "UNCLUSTERED")
                group_parts[group].add(name)
    shared = {group for group, parts in group_parts.items() if len(parts) > 1}
    result = {}
    for name, bounds in ranges.items():
        if bounds is None:
            result[name] = []
            continue
        start, end = bounds
        result[name] = [
            row for row in ordered
            if start <= int(row["signal_timestamp"]) <= end
            and str(row.get("independence_group") or "UNCLUSTERED") not in shared
        ]
    return {**result, "ranges": ranges, "purged_groups": len(shared),
            "purged_group_ids": shared, "status": "CHRONOLOGICAL_GROUP_PURGED"}


def _portfolio_metrics(events, *, max_concurrent_positions, risk_budget_r):
    """One position per accepted event; realize P&L only at chronological exit."""
    ordered = sorted(events, key=lambda r: (r["entry_timestamp"], r["exit_timestamp"], r["event_id"]))
    active = []
    slot_risk = risk_budget_r / max_concurrent_positions
    accepted, blocked_overlap, blocked_opposite = [], 0, 0
    same_entry_directions = defaultdict(set)
    for row in ordered:
        same_entry_directions[int(row["entry_timestamp"])].add(row["direction"])
    ambiguous_entry_times = {
        timestamp for timestamp, directions in same_entry_directions.items()
        if len(directions) > 1
    }
    for row in ordered:
        entry, exit_ = int(row["entry_timestamp"]), int(row["exit_timestamp"])
        active = [p for p in active if p["exit_timestamp"] > entry]
        if entry in ambiguous_entry_times:
            blocked_opposite += 1
            continue
        if any(p["direction"] != row["direction"] for p in active):
            blocked_opposite += 1
            continue
        if len(active) >= max_concurrent_positions:
            blocked_overlap += 1
            continue
        weighted = float(row["net_r"]) * slot_risk
        accepted.append({**row, "allocated_risk_r": slot_risk, "portfolio_net_r": weighted})
        active.append({"exit_timestamp": exit_, "direction": row["direction"]})
    # Realized equity and drawdown follow exits, not entries. This prevents
    # future trade outcomes from appearing in equity before the position closes.
    realized = sorted(accepted, key=lambda r: (r["exit_timestamp"], r["event_id"]))
    values = [r["portfolio_net_r"] for r in realized]
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    gains = sum(v for v in values if v > 0)
    losses = -sum(v for v in values if v < 0)
    days = {int(r["entry_timestamp"]) // 86400 for r in accepted}
    return {
        "candidate_events": len(events), "accepted_positions": len(accepted),
        "accepted_event_ids": [str(r["event_id"]) for r in accepted],
        "blocked_by_position_limit": blocked_overlap,
        "blocked_by_opposite_direction_overlap": blocked_opposite,
        "wins": sum(v > 0 for v in values), "losses": sum(v < 0 for v in values),
        "net_portfolio_r": round(sum(values), 8),
        "expectancy_portfolio_r_per_accepted_position": round(sum(values) / len(values), 8) if values else None,
        "profit_factor_portfolio_r": round(gains / losses, 8) if losses else ("INF" if gains else None),
        "max_drawdown_portfolio_r": round(drawdown, 8),
        "positions_per_observed_day": round(len(accepted) / len(days), 8) if days else None,
        "risk_budget_r": risk_budget_r,
        "max_concurrent_positions": max_concurrent_positions,
        "per_position_risk_r": round(slot_risk, 8),
        "all_in_cost_status": "UNKNOWN_SPREAD_PROXY_ONLY",
    }


def _make_events(rows, strategy_a, strategy_b, mode):
    by_event = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["strategy"] in (strategy_a, strategy_b):
            by_event[int(row["signal_timestamp"])][row["strategy"]].append(row)
    events, conflict_count = [], 0
    for signal_time, members in sorted(by_event.items()):
        a_rows, b_rows = members.get(strategy_a, []), members.get(strategy_b, [])
        if mode == "AND" and (not a_rows or not b_rows):
            continue
        present_groups = [group for group in (a_rows, b_rows) if group]
        # Multiple exit variants at one signal are not independent votes or
        # separate positions. Abstain rather than arbitrarily choosing one.
        if any(len({str(r["exit_profile"]) for r in group}) != 1 for group in present_groups):
            conflict_count += 1
            continue
        present = [group[0] for group in present_groups]
        directions = {r["direction"] for r in present}
        regimes = {r["regime"] for r in present}
        profiles = {str(r["exit_profile"]) for r in present}
        groups = {str(r.get("independence_group") or "UNCLUSTERED") for r in present}
        if len(directions) != 1 or len(regimes) != 1 or len(profiles) != 1 or len(groups) != 1:
            conflict_count += 1
            continue
        net_r = sum(float(r["net_r"]) for r in present) / len(present)
        entry = max(int(r["entry_timestamp"]) for r in present)
        exit_ = max(int(r["exit_timestamp"]) for r in present)
        if exit_ <= entry:
            continue
        events.append({
            "event_id": f"{signal_time}:{next(iter(profiles))}",
            "signal_timestamp": signal_time, "entry_timestamp": entry,
            "exit_timestamp": exit_, "symbol": str(present[0]["symbol"]).upper(),
            "direction": present[0]["direction"], "regime": present[0]["regime"],
            "exit_profile": next(iter(profiles)), "net_r": net_r,
            "independence_group": present[0].get("independence_group"),
            "source_count": len(present),
        })
    return events, conflict_count


def build_portfolio_cooperation_report(trades, *, strategy_universe=None,
                                       max_concurrent_positions=3, risk_budget_r=1.0):
    if isinstance(max_concurrent_positions, bool) or not isinstance(max_concurrent_positions, int) or max_concurrent_positions < 1:
        raise ValueError("max_concurrent_positions must be a positive integer")
    budget = _finite(risk_budget_r, "risk_budget_r")
    if budget <= 0:
        raise ValueError("risk_budget_r must be positive")
    rows = []
    for source in trades:
        if not isinstance(source, dict) or not isinstance(source.get("net_r"), (int, float)):
            continue
        row = dict(source)
        required = ("strategy", "symbol", "direction", "regime", "signal_timestamp",
                    "entry_timestamp", "exit_timestamp", "exit_profile")
        if any(row.get(key) is None for key in required):
            continue
        _finite(row["net_r"], "net_r")
        if row["direction"] not in ("BUY", "SELL") or int(row["exit_timestamp"]) <= int(row["entry_timestamp"]):
            continue
        rows.append(row)
    strategies = tuple(sorted(set(strategy_universe or ()) | {r["strategy"] for r in rows}))
    symbols = sorted({str(r["symbol"]).upper() for r in rows})
    reports = []
    for symbol in symbols:
        symbol_rows = [r for r in rows if str(r["symbol"]).upper() == symbol]
        for left, right in combinations(strategies, 2):
            pair_rows = [r for r in symbol_rows if r["strategy"] in (left, right)]
            if not pair_rows:
                continue
            for exit_profile in sorted({str(r["exit_profile"]) for r in pair_rows}):
                profile_rows = [r for r in pair_rows if str(r["exit_profile"]) == exit_profile]
                for mode in ("AND", "OR"):
                    events, signal_conflicts = _make_events(profile_rows, left, right, mode)
                    if not events and not signal_conflicts:
                        continue
                    # Partition on the full union of both strategies' signals,
                    # not only the AND intersection; this keeps baselines aligned.
                    split = _partition(profile_rows)
                    partition_events = {}
                    partitions = {}
                    for name in ("training", "validation", "holdout"):
                        bounds = split["ranges"][name]
                        if bounds is None:
                            partition_events[name] = []
                        else:
                            start_time, end_time = bounds
                            partition_events[name] = [
                                event for event in events
                                if start_time <= int(event["signal_timestamp"]) <= end_time
                                and str(event.get("independence_group") or "UNCLUSTERED")
                                not in split["purged_group_ids"]
                            ]
                        partitions[name] = _portfolio_metrics(
                            partition_events[name], max_concurrent_positions=max_concurrent_positions,
                            risk_budget_r=budget,
                        )
                    constituent = {}
                    constituent_by_partition = {}
                    for strategy in (left, right):
                        own = [r for r in profile_rows if r["strategy"] == strategy]
                        own_events = [{
                            "event_id": "{}:{}:{}".format(r["signal_timestamp"], exit_profile, strategy),
                            "entry_timestamp": int(r["entry_timestamp"]),
                            "exit_timestamp": int(r["exit_timestamp"]),
                            "direction": r["direction"], "net_r": float(r["net_r"]),
                        } for r in own]
                        constituent[strategy] = _portfolio_metrics(
                            own_events, max_concurrent_positions=max_concurrent_positions,
                            risk_budget_r=budget,
                        )
                        constituent_by_partition[strategy] = {}
                        for partition_name in ("training", "validation", "holdout"):
                            own_partition = [{
                                "event_id": "{}:{}:{}".format(r["signal_timestamp"], exit_profile, strategy),
                                "entry_timestamp": int(r["entry_timestamp"]),
                                "exit_timestamp": int(r["exit_timestamp"]),
                                "direction": r["direction"], "net_r": float(r["net_r"]),
                            } for r in split[partition_name] if r["strategy"] == strategy]
                            constituent_by_partition[strategy][partition_name] = _portfolio_metrics(
                                own_partition, max_concurrent_positions=max_concurrent_positions,
                                risk_budget_r=budget,
                            )
                    no_combination = _portfolio_metrics(
                        [], max_concurrent_positions=max_concurrent_positions, risk_budget_r=budget
                    )
                    cell_breakdown = []
                    for direction in ("BUY", "SELL"):
                        for regime in sorted({str(e["regime"]) for e in events}):
                            cell_events = [e for e in events
                                           if e["direction"] == direction and e["regime"] == regime]
                            if cell_events:
                                cell_breakdown.append({
                                    "direction": direction, "regime": regime,
                                    "metrics": _portfolio_metrics(
                                        cell_events, max_concurrent_positions=max_concurrent_positions,
                                        risk_budget_r=budget,
                                    ),
                                    "aggregation_note": "CELL_LOCAL_DIAGNOSTIC_NOT_ADDITIVE_TO_SYMBOL_PORTFOLIO",
                                })
                    no_combination_by_partition = {
                        name: _portfolio_metrics(
                            [], max_concurrent_positions=max_concurrent_positions,
                            risk_budget_r=budget,
                        ) for name in ("training", "validation", "holdout")
                    }
                    holdout_a = constituent_by_partition[left]["holdout"]
                    holdout_b = constituent_by_partition[right]["holdout"]
                    holdout_policy = partitions["holdout"]
                    holdout_scorable = bool(holdout_policy["accepted_positions"])
                    holdout_comparison = {
                        "status": "SCORABLE_HOLDOUT" if holdout_scorable else "INSUFFICIENT_HOLDOUT_POSITIONS",
                        "policy_net_portfolio_r": holdout_policy["net_portfolio_r"] if holdout_scorable else None,
                        "standalone_a_net_portfolio_r": holdout_a["net_portfolio_r"] if holdout_scorable else None,
                        "standalone_b_net_portfolio_r": holdout_b["net_portfolio_r"] if holdout_scorable else None,
                        "no_combination_net_portfolio_r": 0.0 if holdout_scorable else None,
                        "delta_vs_a_r": round(holdout_policy["net_portfolio_r"] - holdout_a["net_portfolio_r"], 8) if holdout_scorable else None,
                        "delta_vs_b_r": round(holdout_policy["net_portfolio_r"] - holdout_b["net_portfolio_r"], 8) if holdout_scorable else None,
                    }
                    reports.append({
                        "symbol": symbol, "strategy_a": left, "strategy_b": right,
                        "exit_profile": exit_profile, "policy": mode, "event_count": len(events),
                        "signal_conflicts_abstained": signal_conflicts,
                        "chronological_partitions": {
                            "method": "60_20_20_signal_time_with_cross_partition_group_purge",
                            "purged_shared_independence_groups": split["purged_groups"],
                            "status": split["status"],
                            "training": partitions["training"],
                            "validation": partitions["validation"],
                            "untouched_later_holdout": partitions["holdout"],
                        },
                        "full_period_diagnostic": _portfolio_metrics(
                            events, max_concurrent_positions=max_concurrent_positions,
                            risk_budget_r=budget,
                        ),
                        "standalone_full_period": constituent,
                        "standalone_by_partition": constituent_by_partition,
                        "no_combination_baseline": no_combination,
                        "no_combination_by_partition": no_combination_by_partition,
                        "pair_direction_regime_breakdown": cell_breakdown,
                        "holdout_comparison": holdout_comparison,
                        "holdout_comparison_status": holdout_comparison["status"],
                        "primary_identity": "PAIR_STRATEGY_PAIR_WITH_DIRECTION_REGIME_CELL_BREAKDOWN",
                        "cost_status": "SPREAD_PROXY_ONLY_COMMISSION_SLIPPAGE_FINANCING_CONVERSION_UNKNOWN",
                        "research_only": True, "execution_enabled": False,
                        "orders_submitted": False, "promotion_authorized": False,
                    })
    return {
        "status": "PORTFOLIO_REPLAY_AVAILABLE" if reports else "NO_PORTFOLIO_REPLAY_EVENTS",
        "policy_count": len(reports), "policies": reports,
        "portfolio_model": {
            "risk_budget_r": budget, "max_concurrent_positions": max_concurrent_positions,
            "risk_budget_scope": "PER_SYMBOL_STRATEGY_PAIR_EXIT_PROFILE_REPLAY_NOT_GLOBAL_ACCOUNT_BUDGET",
            "equal_risk_slot_allocation": True,
            "same_event_same_direction_signals": "ONE_POSITION_EQUAL_WEIGHT_OUTCOME",
            "opposite_direction_or_regime_conflict": "ABSTAIN",
            "overlapping_positions": "CAP_BY_MAX_CONCURRENT_POSITIONS",
            "position_sizing": "FIXED_RISK_FRACTION_IN_R_UNITS_NOT_ACCOUNT_CURRENCY",
        },
        "limitations": [
            "Uses completed constituent trade outcomes; it is not tick-level execution or a broker fill simulation.",
            "No portfolio margin, leverage, currency conversion, or account-currency equity curve is inferred.",
            "Commission, actual slippage, financing/swap and conversion remain unknown; results are spread-proxy only.",
            "The later holdout is reported separately; this diagnostic does not authorize promotion.",
        ],
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False, "promotion_authorized": False,
    }
