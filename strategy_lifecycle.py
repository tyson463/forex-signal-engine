"""Evidence-gated strategy inventory transitions.

This module is deliberately pure: it never places, modifies, or closes orders.
Evidence is supplied by the independent validation pipeline; missing evidence
must result in HOLD rather than a guessed pass/fail decision.
"""

from __future__ import annotations

from typing import Any


STATES = {"RESEARCH_LAB", "ACTIVE_DEMO", "SPECIAL_CASE_LAB"}
POLICY_VERSION = "strategy-lifecycle-0.1"
PROMOTION_GATES = (
    "independent_validation_passed",
    "net_cost_validation_passed",
    "directional_stability_passed",
    "drawdown_limit_passed",
    "data_quality_passed",
)


def _bool(evidence: dict[str, Any], key: str) -> bool:
    value = evidence.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be an explicit boolean")
    return value


def _positive_int(evidence: dict[str, Any], key: str) -> int:
    value = evidence.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer")
    return value


def evaluate_lifecycle_transition(
    current_state: str,
    evidence: dict[str, Any],
    *,
    policy_version: str = POLICY_VERSION,
) -> dict[str, Any]:
    """Return a proposed inventory transition without performing side effects.

    Evidence must contain:
      evidence_complete, independent_cluster_count, required_cluster_count,
      and all PROMOTION_GATES. ACTIVE_DEMO additionally accepts explicit
      deterioration_confirmed and operational_safety_fault booleans.

    The caller is responsible for persisting an append-only decision event and
    requiring approval before changing execution eligibility.
    """
    if current_state not in STATES:
        raise ValueError("unknown strategy inventory state")
    if not isinstance(evidence, dict):
        raise ValueError("evidence must be a mapping")
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise ValueError("policy_version must be non-empty")

    complete = _bool(evidence, "evidence_complete")
    observed = _positive_int(evidence, "independent_cluster_count")
    required = _positive_int(evidence, "required_cluster_count")
    if required == 0:
        raise ValueError("required_cluster_count must be greater than zero")

    # A verified operational safety fault is independent of performance sample
    # size and must immediately remove DEMO eligibility. This still preserves
    # the strategy and its full research history.
    if current_state == "ACTIVE_DEMO" and _bool(evidence, "operational_safety_fault"):
        return {
            "current_state": current_state,
            "proposed_state": "SPECIAL_CASE_LAB",
            "decision": "DEMOTION_ELIGIBLE",
            "reason": "VERIFIED_OPERATIONAL_SAFETY_FAULT",
            "independent_cluster_count": observed,
            "required_cluster_count": required,
            "policy_version": policy_version,
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
        }

    # An incomplete or underpowered sample is never a negative performance
    # finding and must not trigger performance-based demotion or promotion.
    if not complete or observed < required:
        return {
            "current_state": current_state,
            "proposed_state": current_state,
            "decision": "HOLD",
            "reason": "INSUFFICIENT_EVIDENCE",
            "independent_cluster_count": observed,
            "required_cluster_count": required,
            "policy_version": policy_version,
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
        }

    gates = {name: _bool(evidence, name) for name in PROMOTION_GATES}
    all_gates_pass = all(gates.values())

    proposed = current_state
    decision = "HOLD"
    reason = "VALIDATION_GATES_NOT_MET"

    if current_state == "RESEARCH_LAB":
        if all_gates_pass:
            proposed, decision, reason = (
                "ACTIVE_DEMO", "PROMOTION_ELIGIBLE", "ALL_INDEPENDENT_GATES_PASSED"
            )
        else:
            reason = "PROMOTION_GATES_NOT_MET"

    elif current_state == "ACTIVE_DEMO":
        deterioration = _bool(evidence, "deterioration_confirmed")
        if deterioration:
            proposed, decision, reason = (
                "SPECIAL_CASE_LAB", "DEMOTION_ELIGIBLE", "INDEPENDENT_DETERIORATION_CONFIRMED"
            )
        else:
            reason = "NO_CONFIRMED_DETERIORATION"

    elif current_state == "SPECIAL_CASE_LAB":
        if all_gates_pass:
            proposed, decision, reason = (
                "RESEARCH_LAB", "REQUALIFICATION_ELIGIBLE",
                "FULL_VALIDATION_PASSED_RETURN_TO_RESEARCH_REVIEW"
            )
        else:
            reason = "REQUALIFICATION_GATES_NOT_MET"

    return {
        "current_state": current_state,
        "proposed_state": proposed,
        "decision": decision,
        "reason": reason,
        "gate_results": gates,
        "independent_cluster_count": observed,
        "required_cluster_count": required,
        "policy_version": policy_version,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }
