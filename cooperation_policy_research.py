"""Observed-event AND/OR cooperation diagnostics for strategy pairs.

These are research proxies over the constituent simulations, not executable
portfolio backtests. Common events are counted once and constituent returns
are equally averaged when both emit.
"""
from __future__ import annotations

from itertools import combinations
from datetime import datetime, timezone


def _metrics(values):
    ordered = sorted(values, key=lambda row: (row["timestamp"], row["event_id"]))
    returns = [float(row["net_r"]) for row in ordered]
    gains = sum(value for value in returns if value > 0)
    losses = -sum(value for value in returns if value < 0)
    groups = {str(row.get("independence_group")) for row in ordered
              if row.get("independence_group")}
    days = {
        datetime.fromtimestamp(row["timestamp"], timezone.utc).date().isoformat()
        for row in ordered
    }
    equity = peak = drawdown = 0.0
    for value in returns:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return {
        "opportunities": len(returns),
        "independent_groups": len(groups),
        "wins": sum(v > 0 for v in returns),
        "losses": sum(v < 0 for v in returns),
        "expectancy_net_r": round(sum(returns) / len(returns), 6) if returns else None,
        "profit_factor_net_r": round(gains / losses, 6) if losses else ("INF" if gains else None),
        "net_r_sum": round(sum(returns), 6),
        "max_drawdown_r": round(drawdown, 6),
        "opportunities_per_utc_day": round(len(returns) / len(days), 6) if days else None,
    }


def build_cooperation_policy_report(trades, *, strategy_universe=None):
    rows = [row for row in trades if isinstance(row.get("net_r"), (int, float))]
    strategies = tuple(sorted(set(strategy_universe or ()) | {row["strategy"] for row in rows}))
    # Keep each exit profile separate. A strategy emits at most one row for a
    # strategy/event/exit cell in the current candidate generator.
    cells = {}
    for row in rows:
        cell = (
            str(row["symbol"]).upper(), str(row["direction"]), str(row["regime"]),
            str(row.get("exit_profile", "UNKNOWN")),
        )
        event_id = (int(row.get("signal_timestamp", row["entry_timestamp"])),)
        event_map = cells.setdefault(cell, {}).setdefault(event_id, {})
        event_map.setdefault(row["strategy"], row)

    reports = []
    for cell, events in sorted(cells.items()):
        for left, right in combinations(strategies, 2):
            a_events = {event: values[left] for event, values in events.items() if left in values}
            b_events = {event: values[right] for event, values in events.items() if right in values}
            if not a_events and not b_events:
                continue
            common = set(a_events) & set(b_events)
            union = set(a_events) | set(b_events)
            and_rows, or_rows = [], []
            for event in sorted(common):
                a, b = a_events[event], b_events[event]
                timestamp = int(a.get("entry_timestamp", a.get("signal_timestamp")))
                and_rows.append({
                    "event_id": str(event[0]), "timestamp": timestamp,
                    "net_r": (float(a["net_r"]) + float(b["net_r"])) / 2.0,
                    "independence_group": a.get("independence_group"),
                })
            for event in sorted(union):
                a, b = a_events.get(event), b_events.get(event)
                source = [row for row in (a, b) if row is not None]
                timestamp = int(source[0].get("entry_timestamp", source[0].get("signal_timestamp")))
                or_rows.append({
                    "event_id": str(event[0]), "timestamp": timestamp,
                    "net_r": sum(float(row["net_r"]) for row in source) / len(source),
                    "independence_group": source[0].get("independence_group"),
                })
            reports.append({
                "symbol": cell[0], "direction": cell[1], "regime": cell[2],
                "exit_profile": cell[3], "strategy_a": left, "strategy_b": right,
                "and_intersection": _metrics(and_rows),
                "or_union": _metrics(or_rows),
                "standalone_a": _metrics([
                    {"event_id": str(event[0]), "timestamp": int(row["entry_timestamp"]),
                     "net_r": float(row["net_r"]), "independence_group": row.get("independence_group")}
                    for event, row in a_events.items()
                ]),
                "standalone_b": _metrics([
                    {"event_id": str(event[0]), "timestamp": int(row["entry_timestamp"]),
                     "net_r": float(row["net_r"]), "independence_group": row.get("independence_group")}
                    for event, row in b_events.items()
                ]),
                "shared_event_count": len(common),
                "union_event_count": len(union),
                "a_only_event_count": len(set(a_events) - set(b_events)),
                "b_only_event_count": len(set(b_events) - set(a_events)),
                "outcome_method": "EQUAL_WEIGHT_CONSTITUENT_SIMULATION_PROXY",
                "status": "DESCRIPTIVE_POLICY_REPLAY_ONLY_NOT_OOS_QUALIFIED",
            })
    return {
        "status": "POLICY_PROXIES_AVAILABLE" if reports else "NO_PAIRWISE_POLICY_EVENTS",
        "policy_count": len(reports),
        "policies": reports,
        "limitations": [
            "AND/OR outputs average observed constituent simulations; they are not broker-executable combined portfolios.",
            "No risk aggregation, position overlap, capital allocation, or portfolio-level drawdown is modeled.",
            "These are in-sample diagnostics; promotion requires independent chronological holdout replay.",
            "All results inherit the spread-only cost model; commission, slippage, financing and conversion are unknown.",
        ],
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "promotion_authorized": False,
    }
