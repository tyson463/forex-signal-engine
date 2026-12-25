"""Shadow-only strategy switching proposals; never routes or changes broker orders."""
from __future__ import annotations
from math import isfinite

SATAN_FAMILY = (
    "satan_displacement_retest",
    "satan_failed_break_reclaim",
    "satan_trend_acceleration",
)

def propose_shadow_switch(*, active_strategy, candidates, symbol, regime,
                          minimum_score=0.0, event_sink=None):
    """Rank contemporaneous research candidates and record a hypothetical switch.

    Candidate schema: strategy, side, score, eligible (bool), evidence_id (optional).
    A proposal is informational only. It cannot enable execution or alter the active
    production strategy. Equal scores preserve the current strategy when possible.
    """
    if not isinstance(candidates, (list, tuple)) or not symbol or not regime:
        raise ValueError("candidates, symbol and regime are required")
    if isinstance(minimum_score, bool) or not isinstance(minimum_score, (int, float)) or not isfinite(float(minimum_score)):
        raise ValueError("minimum_score must be finite")
    valid = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        score = item.get("score")
        if (item.get("eligible") is True and item.get("side") in {"BUY", "SELL"}
                and isinstance(item.get("strategy"), str) and item["strategy"]
                and isinstance(score, (int, float)) and not isinstance(score, bool)
                and isfinite(float(score)) and float(score) >= float(minimum_score)):
            valid.append(item)
    valid.sort(key=lambda x: (float(x["score"]), x["strategy"] == active_strategy), reverse=True)
    winner = valid[0] if valid else None
    changed = bool(winner and winner["strategy"] != active_strategy)
    event = {
        "event_type": "SHADOW_SWITCH_PROPOSED" if changed else "SHADOW_SWITCH_NO_CHANGE",
        "symbol": str(symbol).upper(), "regime": str(regime),
        "active_strategy": active_strategy,
        "proposed_strategy": winner["strategy"] if winner else active_strategy,
        "proposed_side": winner["side"] if winner else None,
        "score": float(winner["score"]) if winner else None,
        "evidence_id": winner.get("evidence_id") if winner else None,
        "shadow_only": True, "execution_enabled": False, "orders_submitted": False,
    }
    if event_sink is not None:
        event_sink(event)
    return event
