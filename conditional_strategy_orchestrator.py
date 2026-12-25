"""Research-only conditional strategy assignment controller.

Evaluates specialist assignment changes in shadow mode. It has no broker,
order, account, database, or execution dependencies. Callers supply fresh
context and independently validated cell evidence. Decisions are diagnostic
only and can never authorize an order.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite

CELL_FIELDS = ("symbol", "direction", "regime", "session", "exit_profile")
IDENTITY_FIELDS = ("strategy", "strategy_version")


def _finite(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field} must be finite")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be finite") from exc
    if not isfinite(number):
        raise ValueError(f"{field} must be finite")
    return number


def _identity(row, fields):
    values = []
    for field in fields:
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} is required")
        value = value.strip()
        values.append(value.upper() if field in {"symbol", "direction", "regime", "session"} else value)
    return tuple(values)


def _utc_seconds(value, field):
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a UTC timestamp")
    if isinstance(value, (int, float)) and isfinite(float(value)):
        return float(value)
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field} must be a UTC timestamp") from exc
        if stamp.tzinfo is None:
            raise ValueError(f"{field} must include a timezone")
        return stamp.astimezone(timezone.utc).timestamp()
    raise ValueError(f"{field} must be a UTC timestamp")


def _validate_config(config):
    if not isinstance(config, dict) or config.get("walk_forward_verified") is not True:
        raise ValueError("walk-forward-verified switch config is required")
    for field in ("calibration_id", "validation_data_hash"):
        if not isinstance(config.get(field), str) or not config[field].strip():
            raise ValueError(f"{field} is required")
    confirmations = config.get("confirmation_cycles")
    clusters = config.get("minimum_independent_clusters")
    trades = config.get("minimum_trades")
    if isinstance(confirmations, bool) or not isinstance(confirmations, int) or confirmations < 1:
        raise ValueError("confirmation_cycles must be a positive integer")
    if isinstance(clusters, bool) or not isinstance(clusters, int) or clusters < 2:
        raise ValueError("minimum_independent_clusters must be >= 2")
    if isinstance(trades, bool) or not isinstance(trades, int) or trades < 1:
        raise ValueError("minimum_trades must be positive")
    return {
        "switch_margin_r": _finite(config.get("switch_margin_r"), "switch_margin_r"),
        "minimum_dwell_seconds": _finite(config.get("minimum_dwell_seconds"), "minimum_dwell_seconds"),
        "maximum_evidence_age_seconds": _finite(config.get("maximum_evidence_age_seconds"), "maximum_evidence_age_seconds"),
        "maximum_drawdown_r": _finite(config.get("maximum_drawdown_r"), "maximum_drawdown_r"),
        "confirmation_cycles": confirmations,
        "minimum_independent_clusters": clusters,
        "minimum_trades": trades,
        "calibration_id": config["calibration_id"].strip(),
        "validation_data_hash": config["validation_data_hash"].strip(),
    }


def _candidate_identity(candidate):
    return _identity(candidate, IDENTITY_FIELDS)


def _eligible_candidates(candidates, cell, config, now_seconds):
    eligible, rejected = [], []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            rejected.append({"reason": "INVALID_CANDIDATE"})
            continue
        try:
            key = _candidate_identity(candidate)
            candidate_cell = _identity(candidate, CELL_FIELDS)
        except ValueError:
            rejected.append({"reason": "INCOMPLETE_CANDIDATE_IDENTITY"})
            continue
        if candidate_cell != cell:
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "CELL_MISMATCH"})
            continue
        if candidate.get("status") != "VALIDATED_FOR_THIS_CELL":
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "NOT_INDEPENDENTLY_VALIDATED"})
            continue
        if candidate.get("validation_data_hash") != config["validation_data_hash"]:
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "VALIDATION_DATA_MISMATCH"})
            continue
        try:
            validated_at = _utc_seconds(candidate.get("validated_at"), "validated_at")
            lower = _finite(candidate.get("adjusted_lower_bound_r"), "adjusted_lower_bound_r")
            expectancy = _finite(candidate.get("expectancy_r_per_cluster"), "expectancy_r_per_cluster")
            drawdown = _finite(candidate.get("max_drawdown_r"), "max_drawdown_r")
            profit_factor = _finite(candidate.get("profit_factor"), "profit_factor")
        except ValueError:
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "INVALID_OR_MISSING_EVIDENCE"})
            continue
        age = now_seconds - validated_at
        if age < 0 or age > config["maximum_evidence_age_seconds"]:
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "STALE_OR_FUTURE_EVIDENCE"})
            continue
        if lower <= 0 or expectancy <= 0 or profit_factor <= 1 or drawdown < 0 or drawdown > config["maximum_drawdown_r"]:
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "EVIDENCE_NOT_QUALIFIED"})
            continue
        clusters, trades = candidate.get("independent_cluster_count"), candidate.get("trade_count")
        if (isinstance(clusters, bool) or not isinstance(clusters, int)
                or clusters < config["minimum_independent_clusters"]
                or isinstance(trades, bool) or not isinstance(trades, int)
                or trades < config["minimum_trades"]):
            rejected.append({"strategy": key[0], "strategy_version": key[1], "reason": "INSUFFICIENT_SAMPLE"})
            continue
        eligible.append({**candidate, "_lower": lower, "_expectancy": expectancy,
                         "_drawdown": drawdown, "_age": age})
    eligible.sort(key=lambda row: (-row["_lower"], -row["_expectancy"],
                                   row["_drawdown"], row["strategy"], row["strategy_version"]))
    return eligible, rejected


def _public(row):
    if not isinstance(row, dict):
        return None
    return {key: value for key, value in row.items() if not key.startswith("_")}


def _decision(status, selected, incumbent, reason, eligible, rejected, config,
              *, pending=None, confirmations=0, margin=None, dwell=None):
    return {
        "status": status,
        "reason": reason,
        "incumbent": _public(incumbent),
        "selected": _public(selected),
        "eligible_candidate_count": len(eligible),
        "eligible_candidates": [_public(row) for row in eligible],
        "rejected_candidates": rejected,
        "pending_challenger": pending,
        "consecutive_confirmations": confirmations,
        "measured_switch_margin_r": margin,
        "incumbent_dwell_seconds": dwell,
        "calibration_id": config["calibration_id"],
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
    }


def evaluate_strategy_switch(*, context, candidates, current_assignment=None,
                             switch_state=None, now, config):
    """Evaluate one exact pair/direction/regime/session/exit-profile cell.

    The caller persists switch_state. Direction is taken from context and is
    never inferred or reversed by the selector. The result is shadow-only.
    """
    cfg = _validate_config(config)
    if not isinstance(context, dict):
        raise ValueError("context is required")
    cell = _identity(context, CELL_FIELDS)
    now_seconds = _utc_seconds(now, "now")
    if context.get("data_quality_ok") is not True or context.get("quotes_fresh") is not True:
        return _decision("NO_QUALIFIED_STRATEGY", None, current_assignment,
                         "CONTEXT_DATA_QUALITY_OR_FRESHNESS_FAILED", [], [], cfg)
    confidence = _finite(context.get("regime_confidence"), "regime_confidence")
    minimum_confidence = _finite(context.get("minimum_regime_confidence"), "minimum_regime_confidence")
    if not 0 <= confidence <= 1 or confidence < minimum_confidence:
        return _decision("NO_QUALIFIED_STRATEGY", None, current_assignment,
                         "REGIME_CLASSIFICATION_UNCERTAIN", [], [], cfg)
    if not isinstance(candidates, (list, tuple)):
        raise ValueError("candidates must be a list or tuple")

    eligible, rejected = _eligible_candidates(candidates, cell, cfg, now_seconds)
    incumbent = None
    if current_assignment is not None:
        if not isinstance(current_assignment, dict):
            raise ValueError("current_assignment must be a mapping")
        try:
            key = _candidate_identity(current_assignment)
            incumbent = next((row for row in eligible if _candidate_identity(row) == key), None)
        except ValueError:
            incumbent = None
    if not eligible:
        return _decision("NO_QUALIFIED_STRATEGY", None, current_assignment,
                         "NO_ELIGIBLE_VALIDATED_SPECIALIST", [], rejected, cfg)

    best = eligible[0]
    if incumbent is not None and _candidate_identity(best) == _candidate_identity(incumbent):
        return _decision("RETAIN", incumbent, current_assignment,
                         "INCUMBENT_REMAINS_BEST_QUALIFIED_SPECIALIST", eligible, rejected, cfg)
    incumbent_lower = incumbent["_lower"] if incumbent else None
    margin = best["_lower"] - incumbent_lower if incumbent_lower is not None else None
    if incumbent is not None and margin < cfg["switch_margin_r"]:
        return _decision("RETAIN", incumbent, current_assignment,
                         "CHALLENGER_DOES_NOT_CLEAR_SWITCHING_MARGIN", eligible, rejected, cfg,
                         margin=margin)

    state = switch_state if isinstance(switch_state, dict) else {}
    challenger_key = list(_candidate_identity(best))
    previous = state.get("pending_challenger")
    prior_count = state.get("consecutive_confirmations", 0)
    confirmations = (max(0, prior_count) + 1
                     if previous == challenger_key and isinstance(prior_count, int)
                     and not isinstance(prior_count, bool) else 1)
    dwell = None
    if incumbent is not None and state.get("incumbent_assigned_at") is not None:
        dwell = max(0.0, now_seconds - _utc_seconds(state["incumbent_assigned_at"], "incumbent_assigned_at"))
    if confirmations < cfg["confirmation_cycles"]:
        return _decision("HOLD_CANDIDATE", incumbent or current_assignment, current_assignment,
                         "AWAITING_SWITCH_CONFIRMATION", eligible, rejected, cfg,
                         pending=challenger_key, confirmations=confirmations, margin=margin, dwell=dwell)
    if incumbent is not None and dwell is not None and dwell < cfg["minimum_dwell_seconds"]:
        return _decision("HOLD_CANDIDATE", incumbent, current_assignment,
                         "MINIMUM_DWELL_NOT_MET", eligible, rejected, cfg,
                         pending=challenger_key, confirmations=confirmations, margin=margin, dwell=dwell)
    status = "PROPOSE_SWITCH" if incumbent is not None else "PROPOSE_INITIAL_ASSIGNMENT"
    reason = "QUALIFIED_CHALLENGER_CLEARS_MARGIN" if incumbent is not None else "NO_VALID_INCUMBENT"
    return _decision(status, best, current_assignment, reason, eligible, rejected, cfg,
                     pending=challenger_key, confirmations=confirmations, margin=margin, dwell=dwell)
