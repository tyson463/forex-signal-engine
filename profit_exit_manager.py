"""Conservative DEMO exit decisions using broker PnL history."""
from __future__ import annotations
from math import isfinite

PROFIT_FLOOR = 7.0
MAX_COMBINED_UNREALIZED_LOSS = -8.0
MIN_VELOCITY_GAP = 0.0005
ADVERSE_CONFIRM_SECONDS = 120.0
STAGNATION_SECONDS = 3600.0
LOSING_STAGNATION_SECONDS = 900.0
MIN_FORWARD_PROGRESS = 0.50
PROFIT_PROTECTION_RETRACE_FRACTION = 0.35
PROFIT_EXIT_SAMPLE_RETENTION_MS = 30 * 24 * 60 * 60 * 1000
ENGINE_POSITION_LABEL = "ForexSignalEngine-DEMO"


def managed_position_snapshot(snapshot: dict) -> dict:
    """Limit autonomous exits to positions carrying our exact broker label."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("open_positions"), list):
        raise ValueError("A verified account position list is required.")
    managed = [
        row for row in snapshot["open_positions"]
        if isinstance(row, dict) and row.get("label") == ENGINE_POSITION_LABEL
    ]
    pnl_values = []
    for row in managed:
        try:
            value = float(row["net_unrealized_pnl"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Engine-owned position PnL is unavailable.") from exc
        if not isfinite(value):
            raise ValueError("Engine-owned position PnL is invalid.")
        pnl_values.append(value)
    return {
        **snapshot,
        "open_positions": managed,
        "open_positions_count": len(managed),
        "net_unrealized_pnl": round(sum(pnl_values), 8),
    }


def choose_weaker_position(snapshot: dict, history: dict, now_ms: int, peak_pnl: dict | None = None):
    """Exit on sustained adverse movement, one-hour stagnation, or the verified profit floor."""
    if not isinstance(snapshot, dict) or snapshot.get("mode") != "DEMO":
        return {"action": "HOLD", "reason": "unverified_demo_snapshot"}
    positions = snapshot.get("open_positions")
    count = snapshot.get("open_positions_count")
    if not isinstance(positions, list) or count != len(positions) or count not in (1, 2):
        return {"action": "HOLD", "reason": "requires_one_or_two_verified_positions"}
    # A missing broker stop-loss is a protection failure, not an ordinary exit.
    # Close the unprotected position if any retained position is fully protected;
    # if multiple positions are unprotected, stop entries and require intervention.
    unprotected = []
    for row in positions:
        try:
            stop = float(row.get("stop_loss"))
            if not isfinite(stop) or stop <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            unprotected.append(row)
    if unprotected:
        if len(unprotected) == 1:
            target = unprotected[0]
            keeper = next((row for row in positions if row is not target), None)
            keeper_protected = False
            if keeper is not None:
                try:
                    keeper_sl = float(keeper.get("stop_loss"))
                    keeper_tp = float(keeper.get("take_profit"))
                    keeper_protected = isfinite(keeper_sl) and keeper_sl > 0 and isfinite(keeper_tp) and keeper_tp > 0
                except (TypeError, ValueError, OverflowError):
                    keeper_protected = False
            if keeper is None or keeper_protected:
                try:
                    position_id = int(target["position_id"])
                    target_pnl = float(target["net_unrealized_pnl"])
                    if position_id <= 0 or not isfinite(target_pnl):
                        raise ValueError
                    return {
                        "action": "CLOSE_WEAKER", "position_id": position_id,
                        "keep_position_id": int(keeper["position_id"]) if keeper else None,
                        "combined_pnl": float(snapshot.get("net_unrealized_pnl", 0.0)),
                        "target_pnl": target_pnl,
                        "exit_trigger": "MISSING_BROKER_STOP_LOSS",
                    }
                except (KeyError, TypeError, ValueError, OverflowError):
                    return {"action": "PROTECTION_INTERVENTION_REQUIRED",
                            "reason": "unprotected_position_identity_or_pnl_invalid"}
        return {
            "action": "PROTECTION_INTERVENTION_REQUIRED",
            "reason": "multiple_engine_positions_missing_broker_stop_loss",
            "unprotected_position_ids": [row.get("position_id") for row in unprotected],
        }
    try:
        combined = float(snapshot["net_unrealized_pnl"])
        total = sum(float(row["net_unrealized_pnl"]) for row in positions)
        if not isfinite(combined) or not isfinite(total) or abs(total-combined) > 0.02:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return {"action": "HOLD", "reason": "pnl_snapshot_incomplete"}
    if combined >= PROFIT_FLOOR and count == 1:
        try:
            target = positions[0]
            position_id = int(target["position_id"])
            target_pnl = float(target["net_unrealized_pnl"])
            if not isfinite(target_pnl) or abs(target_pnl - combined) > 0.02:
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"action": "HOLD", "reason": "single_position_profit_snapshot_invalid"}
        return {
            "action": "CLOSE_WEAKER", "position_id": position_id,
            "keep_position_id": None, "combined_pnl": combined,
            "target_pnl": target_pnl,
            "exit_trigger": "COMBINED_PROFIT_TARGET",
        }
    if combined <= MAX_COMBINED_UNREALIZED_LOSS:
        try:
            loss_rows = [
                {"position_id": int(row["position_id"]), "pnl": float(row["net_unrealized_pnl"])}
                for row in positions
            ]
            if any(not isfinite(row["pnl"]) for row in loss_rows):
                raise ValueError
            target = min(loss_rows, key=lambda row: row["pnl"])
            keeper = next((row for row in loss_rows if row["position_id"] != target["position_id"]), None)
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"action": "HOLD", "reason": "hard_loss_position_snapshot_invalid"}
        if len({row["position_id"] for row in loss_rows}) != len(loss_rows):
            return {"action": "HOLD", "reason": "duplicate_position_id"}
        return {
            "action": "CLOSE_WEAKER", "position_id": target["position_id"],
            "keep_position_id": keeper["position_id"] if keeper else None,
            "combined_pnl": combined, "target_pnl": target["pnl"],
            "exit_trigger": "HARD_COMBINED_LOSS_LIMIT",
            "max_combined_loss": MAX_COMBINED_UNREALIZED_LOSS,
        }
    peak_pnl = peak_pnl or {}
    # PnL progress is expressed in the account deposit currency. Scale the
    # recovery threshold with account size so a small account is not judged
    # against a fixed half-unit recovery requirement.
    try:
        balance = float(snapshot.get("balance", 0.0))
    except (TypeError, ValueError):
        balance = 0.0
    min_forward_progress = (
        max(0.01, min(MIN_FORWARD_PROGRESS, balance * 0.0005))
        if isfinite(balance) and balance > 0 else MIN_FORWARD_PROGRESS
    )
    scored = []
    for row in positions:
        try:
            pid, pnl, opened = int(row["position_id"]), float(row["net_unrealized_pnl"]), int(row["open_timestamp_ms"])
            samples = sorted((int(t), float(v)) for t, v in history.get(pid, []))
            if not isfinite(pnl) or not samples or not isfinite(samples[-1][1]):
                raise ValueError
            latest_t, latest_pnl = samples[-1]
            if abs(latest_pnl-pnl) > 0.02 or latest_t > now_ms or now_ms-latest_t > 120_000 or opened <= 0 or latest_t < opened:
                raise ValueError
            # Use the closest valid baseline, not the oldest sample in the
            # retention window. An old baseline can hide a fresh reversal.
            first2 = max(
                (s for s in samples[:-1]
                 if latest_t-s[0] >= ADVERSE_CONFIRM_SECONDS*1000 and s[0] >= opened),
                key=lambda s: s[0], default=None,
            )
            first1h = max(
                (s for s in samples[:-1]
                 if latest_t-s[0] >= STAGNATION_SECONDS*1000 and s[0] >= opened),
                key=lambda s: s[0], default=None,
            )
            loss_window = [s for s in samples[:-1]
                           if latest_t-s[0] >= LOSING_STAGNATION_SECONDS*1000 and s[0] >= opened]
            loss_baseline = max(loss_window, key=lambda s: s[0]) if loss_window else None
            velocity = (latest_pnl-first2[1])/((latest_t-first2[0])/1000) if first2 else None
            age = max(0.0, (now_ms-opened)/1000)
            delta1h = latest_pnl-first1h[1] if first1h else None
            loss_recovery = latest_pnl-loss_baseline[1] if loss_baseline else None
            peak = max(pnl, float(peak_pnl.get(pid, pnl)))
            if not isfinite(peak):
                raise ValueError
            scored.append({"position_id":pid,"pnl":pnl,"peak_pnl":peak,"velocity":velocity,
                           "age_seconds":age,"delta1h":delta1h,"loss_recovery":loss_recovery,
                           "loss_baseline_pnl":loss_baseline[1] if loss_baseline else None,
                           "adverse_baseline_pnl":first2[1] if first2 else None,
                           "stagnation_baseline_pnl":first1h[1] if first1h else None})
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"action":"HOLD","reason":"insufficient_or_invalid_position_history"}
    if len({x["position_id"] for x in scored}) != len(scored):
        return {"action":"HOLD","reason":"duplicate_position_id"}
    protected = [
        x for x in scored
        if x["peak_pnl"] > 0
        and x["peak_pnl"] - x["pnl"] >= x["peak_pnl"] * PROFIT_PROTECTION_RETRACE_FRACTION
    ]
    adverse = [x for x in scored if x["velocity"] is not None and x["velocity"] <= -MIN_VELOCITY_GAP]
    stagnant = [x for x in scored if x["age_seconds"] >= STAGNATION_SECONDS and x["delta1h"] is not None and x["delta1h"] < min_forward_progress]
    loss_not_recovering = [
        x for x in scored
        if x["pnl"] < 0 and x["age_seconds"] >= LOSING_STAGNATION_SECONDS
        and x["loss_recovery"] is not None
        and x["loss_recovery"] < min_forward_progress
    ]
    # Capital protection takes priority: an actively deteriorating losing trade
    # must not be left open while the manager closes a merely fading winner.
    loss_adverse = [x for x in adverse if x["pnl"] < 0]
    loss_stagnant = [x for x in stagnant if x["pnl"] < 0]
    candidates = loss_adverse or loss_stagnant or loss_not_recovering or protected or adverse or stagnant
    if candidates:
        target = min(candidates, key=lambda x:(x["velocity"] if x["velocity"] is not None else 0.0,x["pnl"]))
        keeper = next((x for x in scored if x["position_id"] != target["position_id"]), None)
        return {"action":"CLOSE_WEAKER","position_id":target["position_id"],
                "keep_position_id":keeper["position_id"] if keeper else None,
                "combined_pnl":combined,"weaker_velocity":target["velocity"],
                "weaker_age_seconds":target["age_seconds"],
                "exit_trigger":(
                    "EARLY_PROFIT_PROTECTION" if target in protected
                    else "SUSTAINED_ADVERSE_MOVEMENT" if target in adverse
                    else "LOSS_NOT_RECOVERING" if target in loss_not_recovering
                    else "ONE_HOUR_STAGNATION"
                ),
                "loss_recovery":target["loss_recovery"],
                "loss_baseline_pnl":target["loss_baseline_pnl"],
                "recheck_baseline_pnl": (
                    target["adverse_baseline_pnl"] if target in adverse
                    else target["stagnation_baseline_pnl"] if target in stagnant
                    else target["pnl"]
                ),
                "target_pnl":target["pnl"],
                "profit_protection_threshold": (
                    target["peak_pnl"] * (1.0 - PROFIT_PROTECTION_RETRACE_FRACTION)
                    if target["peak_pnl"] > 0 else None
                ),
                "min_forward_progress":min_forward_progress}
    if len(scored) != 2 or combined < PROFIT_FLOOR:
        return {"action":"HOLD","reason":"no_risk_exit_and_profit_below_target","combined_pnl":combined}
    a,b=scored
    if a["velocity"] is None or b["velocity"] is None or abs(a["velocity"]-b["velocity"]) < MIN_VELOCITY_GAP:
        return {"action":"HOLD","reason":"no_clear_momentum_winner"}
    weaker = a if a["velocity"] < b["velocity"] else b
    stronger = b if weaker is a else a
    if stronger["velocity"] <= 0 or (weaker["pnl"] > stronger["pnl"] and weaker["velocity"] >= 0):
        return {"action":"HOLD","reason":"no_clear_weaker_trade_to_rotate"}
    return {"action":"CLOSE_WEAKER","position_id":weaker["position_id"],
            "keep_position_id":stronger["position_id"],"combined_pnl":combined,
            "weaker_velocity":weaker["velocity"],"weaker_age_seconds":weaker["age_seconds"],
            "exit_trigger":"COMBINED_PROFIT_TARGET"}



def fresh_exit_still_valid(decision: dict, *, fresh_target_pnl: float, fresh_combined_pnl: float) -> bool:
    """Return whether a previously selected exit still holds on a fresh broker snapshot."""
    try:
        target_pnl = float(fresh_target_pnl)
        combined_pnl = float(fresh_combined_pnl)
        progress = float(decision.get("min_forward_progress", MIN_FORWARD_PROGRESS))
        if not all(isfinite(value) for value in (target_pnl, combined_pnl, progress)) or progress < 0:
            return False
        trigger = decision.get("exit_trigger")
        if trigger == "MISSING_BROKER_STOP_LOSS":
            # The caller separately verifies the broker still reports no SL.
            return True
        if trigger == "HARD_COMBINED_LOSS_LIMIT":
            return combined_pnl <= float(decision.get("max_combined_loss", MAX_COMBINED_UNREALIZED_LOSS))
        if trigger == "LOSS_NOT_RECOVERING":
            baseline = decision.get("loss_baseline_pnl")
            if baseline is None or target_pnl >= 0:
                return False
            return target_pnl - float(baseline) < progress
        if trigger == "EARLY_PROFIT_PROTECTION":
            floor = decision.get("profit_protection_threshold")
            if floor is None:
                return False
            return target_pnl <= float(floor)
        if trigger in {"SUSTAINED_ADVERSE_MOVEMENT", "ONE_HOUR_STAGNATION"}:
            baseline = decision.get("recheck_baseline_pnl")
            if baseline is None:
                return False
            return target_pnl - float(baseline) < progress
        if trigger == "COMBINED_PROFIT_TARGET":
            return combined_pnl >= PROFIT_FLOOR
        return False
    except (TypeError, ValueError, OverflowError):
        return False
