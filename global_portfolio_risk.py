"""Account-wide FX portfolio risk replay across currency pairs.

Research counterfactual over completed strategy outcomes; not a broker fill,
margin, leverage, or account-currency simulator. All sizing is in abstract R.
"""
from __future__ import annotations

from collections import defaultdict
from math import isfinite


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise ValueError(f"{name} must be finite")
    return float(value)


def _partition(events):
    ordered = sorted(events, key=lambda x: (x["signal_timestamp"], x["event_id"]))
    times = sorted({x["signal_timestamp"] for x in ordered})
    if len(times) < 5:
        return {
            "training": ordered, "validation": [], "holdout": [],
            "purged_group_count": 0, "status": "INSUFFICIENT_CHRONOLOGICAL_EVENTS",
        }
    a = max(1, int(len(times) * 0.60))
    b = min(max(a + 1, int(len(times) * 0.80)), len(times) - 1)
    ranges = {
        "training": (times[0], times[a - 1]),
        "validation": (times[a], times[b - 1]),
        "holdout": (times[b], times[-1]),
    }
    membership = defaultdict(set)
    for name, (lo, hi) in ranges.items():
        for event in ordered:
            if lo <= event["signal_timestamp"] <= hi:
                membership[event["independence_group"]].add(name)
    shared = {g for g, parts in membership.items() if len(parts) > 1}
    result = {}
    for name, (lo, hi) in ranges.items():
        result[name] = [
            e for e in ordered
            if lo <= e["signal_timestamp"] <= hi
            and e["independence_group"] not in shared
        ]
    return {**result, "purged_group_count": len(shared), "status": "CHRONOLOGICAL_GROUP_PURGED"}


def _currency_exposure(active, additions=()):
    net, gross = defaultdict(float), defaultdict(float)
    for position in (*active, *additions):
        base, quote = position["symbol"][:3], position["symbol"][3:]
        sign = 1.0 if position["direction"] == "BUY" else -1.0
        risk = position["allocated_risk_r"]
        net[base] += sign * risk
        net[quote] -= sign * risk
        gross[base] += risk
        gross[quote] += risk
    return net, gross


def _replay(events, *, risk_budget_r, max_concurrent_positions, currency_gross_limit_r):
    slot = risk_budget_r / max_concurrent_positions
    active, accepted = [], []
    blocked = defaultdict(int)
    peak_gross, peak_abs_net = defaultdict(float), defaultdict(float)
    by_entry = defaultdict(list)
    for event in events:
        by_entry[event["entry_timestamp"]].append(event)

    # Simultaneous entries are evaluated as one batch. If the batch breaches a
    # limit, reject the batch rather than making symbol-order-dependent choices.
    for entry_time in sorted(by_entry):
        active = [p for p in active if p["exit_timestamp"] > entry_time]
        batch = sorted(by_entry[entry_time], key=lambda x: x["event_id"])
        if len(active) + len(batch) > max_concurrent_positions:
            blocked["concurrent_position_limit"] += len(batch)
            continue
        additions = [{**e, "allocated_risk_r": slot} for e in batch]
        net, gross = _currency_exposure(active, additions)
        breached = sorted(c for c, amount in gross.items() if amount > currency_gross_limit_r + 1e-12)
        if breached:
            blocked["currency_gross_limit"] += len(batch)
            continue
        if (len(active) + len(batch)) * slot > risk_budget_r + 1e-12:
            blocked["global_risk_budget"] += len(batch)
            continue
        for p in additions:
            active.append(p)
            accepted.append(p)
        for currency, amount in gross.items():
            peak_gross[currency] = max(peak_gross[currency], amount)
        for currency, amount in net.items():
            peak_abs_net[currency] = max(peak_abs_net[currency], abs(amount))

    realized = sorted(accepted, key=lambda x: (x["exit_timestamp"], x["event_id"]))
    values = [p["net_r"] * slot for p in realized]
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    gains = sum(v for v in values if v > 0)
    losses = -sum(v for v in values if v < 0)
    days = {p["entry_timestamp"] // 86400 for p in accepted}
    return {
        "candidate_positions": len(events),
        "accepted_positions": len(accepted),
        "accepted_event_ids": [p["event_id"] for p in accepted],
        "blocked_positions": dict(blocked),
        "wins": sum(v > 0 for v in values),
        "losses": sum(v < 0 for v in values),
        "net_portfolio_r": round(sum(values), 8),
        "expectancy_r_per_position": round(sum(values) / len(values), 8) if values else None,
        "profit_factor": round(gains / losses, 8) if losses else ("INF" if gains else None),
        "max_drawdown_r": round(drawdown, 8),
        "positions_per_observed_day": round(len(accepted) / len(days), 8) if days else None,
        "risk_budget_r": risk_budget_r,
        "max_concurrent_positions": max_concurrent_positions,
        "per_position_risk_r": round(slot, 8),
        "currency_gross_limit_r": currency_gross_limit_r,
        "peak_currency_gross_r": {k: round(v, 8) for k, v in sorted(peak_gross.items())},
        "peak_absolute_currency_net_r": {k: round(v, 8) for k, v in sorted(peak_abs_net.items())},
        "cost_status": "SPREAD_PROXY_ONLY_OTHER_COSTS_UNKNOWN",
    }


def build_global_portfolio_risk_report(
    trades, *, risk_budget_r=1.0, max_concurrent_positions=3,
    currency_gross_limit_r=None,
):
    """Replay all FX symbols under one risk budget and shared currency caps.

    Input rows require symbol (six-letter FX pair), direction, regime,
    signal_timestamp, entry_timestamp, exit_timestamp, net_r, strategy and
    exit_profile. Multiple strategy emissions for one pair/signal are collapsed
    into one equal-weight event only when direction, regime, profile, event
    group, and entry/exit times agree. Ambiguity abstains.
    """
    budget = _number(risk_budget_r, "risk_budget_r")
    if budget <= 0:
        raise ValueError("risk_budget_r must be positive")
    if isinstance(max_concurrent_positions, bool) or not isinstance(max_concurrent_positions, int) or max_concurrent_positions < 1:
        raise ValueError("max_concurrent_positions must be a positive integer")
    currency_limit = budget if currency_gross_limit_r is None else _number(currency_gross_limit_r, "currency_gross_limit_r")
    if currency_limit <= 0:
        raise ValueError("currency_gross_limit_r must be positive")

    grouped = defaultdict(list)
    invalid_rows = 0
    for source in trades:
        if not isinstance(source, dict):
            invalid_rows += 1
            continue
        row = dict(source)
        symbol = str(row.get("symbol", "")).upper()
        required = ("strategy", "direction", "regime", "signal_timestamp",
                    "entry_timestamp", "exit_timestamp", "net_r", "exit_profile")
        if (len(symbol) != 6 or not symbol.isalpha()
                or any(row.get(k) is None for k in required)
                or row["direction"] not in ("BUY", "SELL")):
            invalid_rows += 1
            continue
        try:
            result = _number(row["net_r"], "net_r")
            signal, entry, exit_ = (int(row[k]) for k in ("signal_timestamp", "entry_timestamp", "exit_timestamp"))
        except (TypeError, ValueError, OverflowError):
            invalid_rows += 1
            continue
        if entry < signal or exit_ <= entry:
            invalid_rows += 1
            continue
        row.update(symbol=symbol, net_r=result, signal_timestamp=signal,
                   entry_timestamp=entry, exit_timestamp=exit_)
        grouped[(symbol, signal, str(row["exit_profile"]))].append(row)

    events, ambiguous = [], 0
    for (symbol, signal, profile), rows in sorted(grouped.items()):
        directions = {r["direction"] for r in rows}
        regimes = {str(r["regime"]) for r in rows}
        groups = {str(r.get("independence_group") or f"ungrouped:{symbol}:{signal}") for r in rows}
        entries = {r["entry_timestamp"] for r in rows}
        exits = {r["exit_timestamp"] for r in rows}
        if any(len(v) != 1 for v in (directions, regimes, groups, entries, exits)):
            ambiguous += 1
            continue
        events.append({
            "event_id": f"{symbol}:{signal}",
            "symbol": symbol, "direction": next(iter(directions)),
            "regime": next(iter(regimes)), "exit_profile": profile,
            "signal_timestamp": signal, "entry_timestamp": next(iter(entries)),
            "exit_timestamp": next(iter(exits)),
            "net_r": sum(r["net_r"] for r in rows) / len(rows),
            "independence_group": next(iter(groups)),
            "source_strategy_count": len(rows),
        })

    profiles = sorted({e["exit_profile"] for e in events})
    profile_reports = []
    for profile in profiles:
        profile_events = [e for e in events if e["exit_profile"] == profile]
        split = _partition(profile_events)
        metrics = {
            name: _replay(split[name], risk_budget_r=budget,
                          max_concurrent_positions=max_concurrent_positions,
                          currency_gross_limit_r=currency_limit)
            for name in ("training", "validation", "holdout")
        }
        profile_reports.append({
            "exit_profile": profile,
            "event_count": len(profile_events),
            "purged_shared_independence_groups": split["purged_group_count"],
            "partition_status": split["status"],
            "training": metrics["training"],
            "validation": metrics["validation"],
            "untouched_later_holdout": metrics["holdout"],
        })
    return {
        "status": "GLOBAL_PORTFOLIO_REPLAY_AVAILABLE" if events else "NO_VALID_GLOBAL_EVENTS",
        "event_count": len(events), "ambiguous_signal_groups_abstained": ambiguous,
        "invalid_rows_skipped": invalid_rows,
        "chronological_method": "60_20_20_SIGNAL_TIME_WITH_CROSS_PARTITION_GROUP_PURGE",
        "exit_profile_policy_reports": profile_reports,
        "global_portfolio_policy": {
            "one_shared_risk_budget_across_all_symbols_per_exit_profile": budget,
            "max_concurrent_positions_across_all_symbols_per_exit_profile": max_concurrent_positions,
            "currency_gross_exposure_cap_r": currency_limit,
            "same_pair_same_signal_and_exit_profile": "ONE_EQUAL_WEIGHT_COMPOSITE_EVENT",
            "simultaneous_entries": "BATCH_ACCEPT_ONLY_IF_ALL_GLOBAL_LIMITS_PASS",
            "exit_profiles": "SEPARATE_NON_ADDITIVE_POLICY_ALTERNATIVES",
            "risk_units": "ABSTRACT_R_NOT_ACCOUNT_CURRENCY",
        },
        "limitations": [
            "Completed trade outcomes are combined into a research counterfactual, not tick-level execution.",
            "Currency exposure is a simplified base/quote risk proxy; it is not notional, delta, margin, or leverage.",
            "Commission, actual slippage, financing/swap, conversion, and account-currency equity remain unknown.",
            "Exit-profile reports are alternative policies and must not be added together.",
            "The holdout is for review only and does not authorize promotion or execution.",
        ],
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False, "promotion_authorized": False,
    }
