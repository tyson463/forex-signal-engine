"""Descriptive strategy interaction research; never synthesizes or routes trades.

Pairs are evaluated only on identical signal events. The intersection is an
observed co-emission subset, not a counterfactual combined strategy backtest.
"""
from __future__ import annotations

from itertools import combinations
from math import sqrt


def _corr(xs, ys):
    if len(xs) < 3:
        return None
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0 or vy <= 0:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sqrt(vx * vy), 6)


def _summary(rows):
    values = [float(r["net_r"]) for r in rows]
    groups = {str(r.get("independence_group")) for r in rows if r.get("independence_group")}
    return {
        "observations": len(values),
        "independent_groups": len(groups),
        "wins": sum(v > 0 for v in values),
        "losses": sum(v < 0 for v in values),
        "mean_net_r": round(sum(values) / len(values), 6) if values else None,
        "positive_rate": round(sum(v > 0 for v in values) / len(values), 6) if values else None,
    }


def build_strategy_interaction_report(trades, *, strategy_universe=None):
    """Compare strategy overlap, same-event outcomes and directional conflicts."""
    rows = [dict(r) for r in trades]
    strategies = tuple(sorted(set(strategy_universe or ()) | {r["strategy"] for r in rows}))
    pairs = sorted({str(r["symbol"]).upper() for r in rows})
    regimes = sorted({str(r["regime"]) for r in rows})
    profiles = sorted({str(r.get("exit_profile", "UNKNOWN")) for r in rows})
    # Index once by exact market event, then compare strategy pairs within each
    # pair/regime/exit cell. This avoids rescanning the full trade history for
    # every strategy pair.
    event_cells = {}
    for row in rows:
        if not isinstance(row.get("net_r"), (int, float)):
            continue
        symbol = str(row["symbol"]).upper()
        event = (symbol, int(row.get("signal_timestamp", row["entry_timestamp"])))
        cell = (symbol, str(row["regime"]), str(row.get("exit_profile", "UNKNOWN")))
        strategies_at_event = event_cells.setdefault(cell, {}).setdefault(event, {})
        strategies_at_event.setdefault(str(row["strategy"]), row)

    interactions = []
    conflicts = []
    for (symbol, regime, profile), events in sorted(event_cells.items()):
        strategy_events = {name: {} for name in strategies}
        for event, by_strategy in events.items():
            for name, row in by_strategy.items():
                strategy_events.setdefault(name, {})[event] = row
        for left, right in combinations(strategies, 2):
            left_rows = strategy_events.get(left, {})
            right_rows = strategy_events.get(right, {})
            left_events, right_events = set(left_rows), set(right_rows)
            common = sorted(left_events & right_events)
            matched_left = [left_rows[e] for e in common]
            matched_right = [right_rows[e] for e in common]
            left_values = [float(r["net_r"]) for r in matched_left]
            right_values = [float(r["net_r"]) for r in matched_right]
            both_win = sum(a > 0 and b > 0 for a, b in zip(left_values, right_values))
            both_lose = sum(a < 0 and b < 0 for a, b in zip(left_values, right_values))
            interactions.append({
                "symbol": symbol, "regime": regime, "exit_profile": profile,
                "strategy_a": left, "strategy_b": right,
                "union_event_count": len(left_events | right_events),
                "shared_event_count": len(common),
                "jaccard_overlap": round(len(common) / len(left_events | right_events), 6)
                    if left_events | right_events else None,
                "a_only_events": len(left_events - right_events),
                "b_only_events": len(right_events - left_events),
                "matched_a_outcomes": _summary(matched_left),
                "matched_b_outcomes": _summary(matched_right),
                "matched_outcome_correlation": _corr(left_values, right_values),
                "both_profitable_events": both_win,
                "both_losing_events": both_lose,
                "failure_correlation_status": "INSUFFICIENT_MATCHED_EVENTS"
                    if len(common) < 3 else "DESCRIPTIVE_ONLY",
                "interpretation": "OBSERVED_SAME_EVENT_OVERLAP_NOT_A_TESTED_COMBINED_STRATEGY",
            })
            for event in sorted(left_events & right_events):
                a, b = left_rows[event], right_rows[event]
                if a["direction"] != b["direction"]:
                    conflicts.append({
                        "symbol": symbol, "regime": regime, "exit_profile": profile,
                        "signal_timestamp": event[1], "strategy_a": left,
                        "direction_a": a["direction"], "strategy_b": right,
                        "direction_b": b["direction"],
                        "outcome_a_net_r": a.get("net_r"), "outcome_b_net_r": b.get("net_r"),
                        "status": "DIRECTIONAL_CONFLICT_REQUIRES_DECISION_POLICY_REPLAY",
                    })
    return {
        "strategy_universe": list(strategies),
        "pair_count": len(pairs),
        "interaction_count": len(interactions),
        "interactions": interactions,
        "directional_conflicts": conflicts,
        "limitations": [
            "Observed co-emission is not proof that a combined strategy improves performance.",
            "Same-event outcomes are descriptive and may share entry, price path and event cluster.",
            "No votes, synthetic signals, trade routing or promotion decisions are produced.",
            "A true cooperation experiment must replay explicit AND/OR/weighted/context policies on untouched chronological holdouts.",
        ],
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }
