import json

from m1_shadow_scanner import _persist_execution_result


class FakeCursor:
    rowcount = 1


class FakeConnection:
    def __init__(self):
        self.query = None
        self.params = None

    def execute(self, query, params):
        self.query = query
        self.params = params
        return FakeCursor()


def test_execution_result_is_attached_to_saved_candle_decision():
    conn = FakeConnection()
    decision = {
        "symbol": "USDCHF",
        "candle_timestamp": 1797851520,
        "strategy_version": "single-candle-impulse-0.1",
    }
    result = {
        "status": "NOT_SENT",
        "orders_submitted": False,
        "retry_allowed": True,
        "reason": "Fresh quote moved beyond safe repricing limit.",
        "candidate_signal": "WAIT",
        "cost_status": "BLOCKED",
        "spread_pips": 2.4,
        "candle_age_seconds": 62.0,
        "secret_token": "must-not-be-stored",
    }

    _persist_execution_result(conn, decision, result)

    assert "UPDATE candle_shadow_decisions" in conn.query
    audit = json.loads(conn.params[0])
    assert audit["execution"]["status"] == "NOT_SENT"
    assert audit["execution"]["retry_allowed"] is True
    assert audit["execution"]["candidate_signal"] == "WAIT"
    assert audit["execution"]["cost_status"] == "BLOCKED"
    assert audit["execution"]["spread_pips"] == 2.4
    assert audit["execution"]["candle_age_seconds"] == 62.0
    assert "secret_token" not in audit["execution"]
    assert audit["execution_enabled"] is True
    assert conn.params[1:] == (
        "USDCHF", 1797851520, "single-candle-impulse-0.1"
    )
