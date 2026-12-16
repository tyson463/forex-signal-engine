"""Conservative combined-profit exit selection for two DEMO positions."""
from __future__ import annotations

from math import isfinite

PROFIT_FLOOR = 7.0
PROFIT_CEILING = 10.0
MIN_SAMPLE_SECONDS = 60.0
MIN_VELOCITY_GAP = 0.0005  # account-currency units per second


def choose_weaker_position(snapshot: dict, history: dict, now_ms: int):
    """Return a position id only when two fresh positions have comparable history.

    history maps position_id to [(timestamp_ms, net_pnl), ...].
    Missing/stale/ambiguous evidence always means HOLD.
    """
    if not isinstance(snapshot, dict) or snapshot.get("mode") != "DEMO":
        return {"action": "HOLD", "reason": "unverified_demo_snapshot"}
    if snapshot.get("open_positions_count") != 2:
        return {"action": "HOLD", "reason": "requires_exactly_two_positions"}
    positions = snapshot.get("open_positions")
    if not isinstance(positions, list) or len(positions) != 2:
        return {"action": "HOLD", "reason": "position_snapshot_incomplete"}
    try:
        combined = float(snapshot["net_unrealized_pnl"])
        if not isfinite(combined):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return {"action": "HOLD", "reason": "combined_pnl_unavailable"}

    try:
        position_total = sum(float(row["net_unrealized_pnl"]) for row in positions)
        if not isfinite(position_total) or abs(position_total - combined) > 0.02:
            return {"action": "HOLD", "reason": "combined_and_individual_pnl_do_not_match"}
    except (KeyError, TypeError, ValueError):
        return {"action": "HOLD", "reason": "individual_pnl_unavailable"}

    scored = []
    for row in positions:
        try:
            pid = int(row["position_id"])
            pnl = float(row["net_unrealized_pnl"])
            opened = int(row["open_timestamp_ms"])
            samples = sorted((int(t), float(v)) for t, v in history.get(pid, []))
            if not isfinite(pnl) or not samples or not isfinite(samples[-1][1]):
                raise ValueError
            latest_t, latest_pnl = samples[-1]
            if abs(latest_pnl - pnl) > 0.02:
                raise ValueError
            first = next((sample for sample in samples[:-1]
                          if latest_t - sample[0] >= MIN_SAMPLE_SECONDS * 1000), None)
            if first is None or latest_t > now_ms or now_ms - latest_t > 120_000:
                raise ValueError
            elapsed = (latest_t - first[0]) / 1000.0
            velocity = (latest_pnl - first[1]) / elapsed
            age_seconds = (now_ms - opened) / 1000.0
            # Require the measured trend to belong to this position's actual
            # lifetime; do not compare pre-entry or stale history.
            if age_seconds < MIN_SAMPLE_SECONDS or first[0] < opened or latest_t - opened < MIN_SAMPLE_SECONDS * 1000:
                raise ValueError
            scored.append({"position_id": pid, "pnl": pnl,
                           "velocity": velocity, "age_seconds": age_seconds})
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"action": "HOLD", "reason": "insufficient_or_invalid_position_history"}

    if scored[0]["position_id"] == scored[1]["position_id"]:
        return {"action": "HOLD", "reason": "duplicate_position_id"}
    a, b = scored
    # Require a material momentum difference. Do not close a trade merely because
    # it is older or temporarily contributes less profit.
    # Early profit protection is independent of the $7-$10 combined target:
    # close only a position that is still individually profitable and has a
    # meaningful negative PnL slope, while the other position is not falling.
    falling = [row for row in scored if row["pnl"] > 0 and row["velocity"] <= -MIN_VELOCITY_GAP]
    if falling:
        candidate = min(falling, key=lambda row: row["velocity"])
        keeper = b if candidate is a else a
        if keeper["velocity"] >= 0:
            return {
                "action": "CLOSE_WEAKER",
                "position_id": candidate["position_id"],
                "keep_position_id": keeper["position_id"],
                "combined_pnl": combined,
                "weaker_velocity": candidate["velocity"],
                "stronger_velocity": keeper["velocity"],
                "weaker_age_seconds": candidate["age_seconds"],
                "stronger_age_seconds": keeper["age_seconds"],
                "exit_trigger": "EARLY_PROFIT_PROTECTION",
            }

    # The combined target remains a separate exit trigger. Below $7, hold
    # unless the early-reversal rule above has been met.
    if combined < PROFIT_FLOOR:
        return {"action": "HOLD", "reason": "below_combined_profit_trigger",
                "combined_pnl": combined}
    if abs(a["velocity"] - b["velocity"]) < MIN_VELOCITY_GAP:
        return {"action": "HOLD", "reason": "no_clear_momentum_winner"}
    weaker = a if a["velocity"] < b["velocity"] else b
    stronger = b if weaker is a else a
    if stronger["velocity"] <= 0:
        return {"action": "HOLD", "reason": "no_positive_momentum_to_preserve"}
    # A slower trade that has already banked more floating profit is not
    # automatically the weaker one. Close it only if its momentum has turned
    # negative; otherwise wait for clearer evidence.
    if weaker["pnl"] > stronger["pnl"] and weaker["velocity"] >= 0:
        return {"action": "HOLD", "reason": "higher_profit_contribution_not_clearly_weaker"}
    return {
        "action": "CLOSE_WEAKER",
        "position_id": weaker["position_id"],
        "keep_position_id": stronger["position_id"],
        "combined_pnl": combined,
        "weaker_velocity": weaker["velocity"],
        "stronger_velocity": stronger["velocity"],
        "weaker_age_seconds": weaker["age_seconds"],
        "stronger_age_seconds": stronger["age_seconds"],
        "exit_trigger": "COMBINED_PROFIT_TARGET",
    }
