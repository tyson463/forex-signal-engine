import pytest

from m1_intrabar_observations import (
    ensure_intrabar_observation_schema,
    record_intrabar_candidate,
)


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row=None):
        self.row = row
        self.statements = []

    def execute(self, query, params=None):
        self.statements.append((query, params))
        return FakeCursor(self.row)


def candidate(**changes):
    return {
        "strategy_version": "m1-intrabar-direction-0.1",
        "mode": "DEMO",
        "symbol": "EURUSD",
        "candle_timestamp": 1797703200,
        "signal": "BUY",
        "entry_reference": 1.1012,
        "displacement_pips": 1.2,
        "spread_pips": 0.8,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        **changes,
    }


def test_observation_schema_is_separate_from_execution_claims():
    conn = FakeConnection()
    ensure_intrabar_observation_schema(conn)
    assert "CREATE TABLE IF NOT EXISTS m1_intrabar_observations" in conn.statements[0][0]
    assert "PRIMARY KEY (account_id, symbol, candle_timestamp, strategy_version)" in conn.statements[0][0]
    assert "m1_intrabar_entry_claims" not in conn.statements[0][0]


def test_candidate_is_persisted_idempotently_as_demo_research_only():
    conn = FakeConnection(row=(49889986,))
    assert record_intrabar_candidate(conn, account_id=49889986, decision=candidate())
    query, params = conn.statements[0]
    assert "ON CONFLICT (account_id, symbol, candle_timestamp, strategy_version) DO NOTHING" in query
    assert params[:5] == (49889986, "EURUSD", 1797703200, "m1-intrabar-direction-0.1", "BUY")
    assert '"research_only":true' in params[5]
    assert '"execution_enabled":false' in params[5]


def test_duplicate_candidate_returns_false_without_consuming_an_execution_claim():
    conn = FakeConnection(row=None)
    assert not record_intrabar_candidate(conn, account_id=49889986, decision=candidate())
    assert "m1_intrabar_observations" in conn.statements[0][0]


def test_non_candidate_is_ignored():
    conn = FakeConnection(row=(1,))
    assert not record_intrabar_candidate(conn, account_id=49889986, decision={**candidate(), "signal": "WAIT"})
    assert conn.statements == []


@pytest.mark.parametrize("changes", [
    {"mode": "LIVE"},
    {"research_only": False},
    {"execution_enabled": True},
    {"orders_submitted": True},
    {"live_trading_enabled": True},
])
def test_observation_rejects_non_research_or_executable_decisions(changes):
    with pytest.raises(ValueError):
        record_intrabar_candidate(conn=FakeConnection(), account_id=49889986,
                                  decision=candidate(**changes))


def test_observation_rejects_invalid_account_and_identity_fields():
    for account_id in (0, -1, True, "49889986"):
        with pytest.raises(ValueError):
            record_intrabar_candidate(FakeConnection(), account_id=account_id, decision=candidate())
    for changes in (
        {"symbol": ""},
        {"candle_timestamp": True},
        {"candle_timestamp": 0},
        {"strategy_version": ""},
    ):
        with pytest.raises(ValueError):
            record_intrabar_candidate(FakeConnection(), account_id=49889986,
                                      decision=candidate(**changes))
