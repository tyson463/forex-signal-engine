import pytest

from strategy_lifecycle import evaluate_lifecycle_transition
from strategy_lifecycle_store import (
    apply_approved_lifecycle_transition,
    record_lifecycle_decision,
    ensure_strategy_lifecycle_schema,
)


class FakeResult:
    def __init__(self, row=None):
        self.row = row
    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, current_state="RESEARCH_LAB"):
        self.current_state = current_state
        self.calls = []
        self.decision_id = None
    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT lifecycle_state FROM strategy_lifecycle_inventory"):
            return FakeResult((self.current_state,))
        if normalized.startswith("SELECT strategy_name,symbol,side"):
            return FakeResult(("trend_continuation","EURUSD","BUY","TRENDING_UP",
                               "RESEARCH_LAB","ACTIVE_DEMO","policy-v1","PROMOTION_ELIGIBLE"))
        if normalized.startswith("SELECT lifecycle_state FROM strategy_lifecycle_inventory"):
            return FakeResult((self.current_state,))
        return FakeResult()


def evidence():
    return {
        "evidence_complete": True, "independent_cluster_count": 60,
        "required_cluster_count": 48, "independent_validation_passed": True,
        "net_cost_validation_passed": True, "directional_stability_passed": True,
        "drawdown_limit_passed": True, "data_quality_passed": True,
        "deterioration_confirmed": False, "operational_safety_fault": False,
    }


def test_recording_proposal_does_not_apply_or_enable_demo():
    conn = FakeConnection()
    ev = evidence()
    result = evaluate_lifecycle_transition("RESEARCH_LAB", ev, policy_version="policy-v1")
    decision_id = record_lifecycle_decision(
        conn, strategy_name="trend_continuation", symbol="eurusd", side="BUY",
        market_regime="TRENDING_UP", result=result, evidence=ev,
        current_state="RESEARCH_LAB", policy_version="policy-v1",
    )
    assert decision_id
    assert any("INSERT INTO strategy_lifecycle_events" in sql for sql, _ in conn.calls)
    assert not any("UPDATE strategy_lifecycle_inventory" in sql for sql, _ in conn.calls)


def test_proposal_rejects_state_race():
    conn = FakeConnection(current_state="ACTIVE_DEMO")
    ev = evidence()
    result = evaluate_lifecycle_transition("RESEARCH_LAB", ev, policy_version="policy-v1")
    with pytest.raises(ValueError, match="inventory state changed"):
        record_lifecycle_decision(
            conn, strategy_name="trend_continuation", symbol="EURUSD", side="BUY",
            market_regime="TRENDING_UP", result=result, evidence=ev,
            current_state="RESEARCH_LAB", policy_version="policy-v1",
        )


def test_approval_requires_explicit_operator_confirmation():
    with pytest.raises(PermissionError, match="explicit approval"):
        apply_approved_lifecycle_transition(
            FakeConnection(), decision_id="00000000-0000-0000-0000-000000000001",
            approved_by="operator", explicit_approval=False,
        )


def test_explicit_approval_is_required_before_demo_eligibility_changes():
    conn = FakeConnection(current_state="RESEARCH_LAB")
    result = apply_approved_lifecycle_transition(
        conn, decision_id="00000000-0000-0000-0000-000000000001",
        approved_by="authorized_operator", explicit_approval=True,
    )
    assert result["state"] == "ACTIVE_DEMO"
    assert result["demo_eligible"] is True
    assert any("UPDATE strategy_lifecycle_inventory" in sql for sql, _ in conn.calls)
    assert any("APPROVAL_APPLIED" in sql for sql, _ in conn.calls)


def test_schema_migration_uses_valid_postgres_dollar_quoting():
    conn = FakeConnection()
    ensure_strategy_lifecycle_schema(conn)
    function_sql = next(
        sql for sql, _ in conn.calls
        if "CREATE OR REPLACE FUNCTION reject_strategy_lifecycle_event_mutation" in sql
    )
    assert "LANGUAGE plpgsql AS $\n" not in function_sql
    assert "END;\n        $$" in function_sql
    assert "LANGUAGE plpgsql AS $\n" not in function_sql
