"""Capture two-sided, spread-aware forward outcomes for MTF candidates.

This is research-only. It records every fresh MTF candidate evaluation, including
WAIT outcomes, and never changes the candidate or submits an order.
"""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite

from directional_outcomes import (
    ensure_directional_outcome_schema,
    record_two_sided_observation,
    resolve_two_sided_observations,
)


STRATEGY_VERSION = "mtf-confluence-0.2"


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise ValueError(f"{label} must be finite numeric data.")
    return float(value)


def record_mtf_candidate_observation(
    conn, *, account_id, symbol, candidate, features_by_timeframe,
    bid, ask, pip_position, observed_at=None,
):
    """Journal one MTF decision as paired BUY/SELL counterfactual observations."""
    if not isinstance(candidate, dict):
        raise ValueError("candidate must be a mapping.")
    if candidate.get("orders_submitted") is not False:
        raise ValueError("MTF research journal accepts only non-submitted candidates.")
    if candidate.get("execution_enabled") is True:
        raise ValueError("MTF research journal must remain execution-disabled.")
    if not isinstance(features_by_timeframe, dict):
        raise ValueError("features_by_timeframe must be a mapping.")
    m15 = features_by_timeframe.get("M15")
    if not isinstance(m15, dict):
        raise ValueError("M15 features are required.")
    candle_timestamp = _number(m15.get("last_timestamp"), "M15 last_timestamp")
    bid, ask = _number(bid, "bid"), _number(ask, "ask")
    if bid <= 0 or ask < bid:
        raise ValueError("A valid executable bid/ask quote is required.")
    if isinstance(pip_position, bool) or not isinstance(pip_position, int) or not 1 <= pip_position <= 10:
        raise ValueError("Broker pip_position must be an integer from 1 to 10.")
    pip_size = 10 ** (-pip_position)
    now = observed_at or datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware.")

    candidate_signal = candidate.get("signal")
    engine_signal = candidate_signal if candidate.get("candidate") is True and candidate_signal in {"BUY", "SELL"} else "WAIT"
    strategy_gate = candidate.get("strategy_gate")
    strategy_gate = strategy_gate if isinstance(strategy_gate, dict) else {}
    intelligence = candidate.get("directional_intelligence")
    intelligence = intelligence if isinstance(intelligence, dict) else {}

    feature_snapshot = {}
    for frame in ("H4", "H1", "M15"):
        row = features_by_timeframe.get(frame)
        if not isinstance(row, dict):
            raise ValueError(f"{frame} features are required.")
        structure = row.get("market_structure")
        feature_snapshot[frame] = {
            key: row.get(key)
            for key in (
                "last_timestamp", "last_close", "ema50", "ema200",
                "rsi14", "atr14", "atr_pct", "completed_candles",
            )
        }
        feature_snapshot[frame]["market_structure"] = (
            {key: structure.get(key) for key in ("direction", "previous_high", "previous_low", "recent_high", "recent_low")}
            if isinstance(structure, dict) else None
        )

    context = {
        "candidate": bool(candidate.get("candidate")),
        "engine_signal": engine_signal,
        "mtf_required_direction": strategy_gate.get("required_direction"),
        "candidate_score": candidate.get("score"),
        "candidate_classification": candidate.get("classification"),
        "candidate_reasons": candidate.get("reasons", []),
        "strategy_gate": strategy_gate,
        "directional_intelligence": intelligence,
        "strategy_research": candidate.get("strategy_research"),
        "features_by_timeframe": feature_snapshot,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }

    ensure_directional_outcome_schema(conn)
    resolve_two_sided_observations(
        conn, account_id=account_id, symbol=symbol,
        bid=bid, ask=ask, now=now,
    )
    inserted = record_two_sided_observation(
        conn, account_id=account_id, symbol=symbol,
        strategy_version=STRATEGY_VERSION,
        candle_timestamp=int(candle_timestamp),
        bid=bid, ask=ask, pip_size=pip_size,
        observed_at=now, engine_signal=engine_signal,
        decision_context=context,
    )
    return {
        "inserted": inserted,
        "engine_signal": engine_signal,
        "candidate": bool(candidate.get("candidate")),
        "strategy_version": STRATEGY_VERSION,
        "candle_timestamp": int(candle_timestamp),
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }
