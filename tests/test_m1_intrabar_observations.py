import pytest

from m1_intrabar_observations import (
    ensure_intrabar_observation_schema,
    record_intrabar_candidate,
    ensure_intrabar_candle_schema,
    record_intrabar_candle,
    calculate_intrabar_outcome,
    measure_intrabar_outcomes_for_candle,
    summarize_intrabar_outcomes,
)


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row

    def fetchall(self):
        return []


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



def test_completed_candle_schema_is_compact_and_idempotent():
    conn = FakeConnection()
    ensure_intrabar_candle_schema(conn)
    queries = [statement[0] for statement in conn.statements]
    candle_query = next(query for query in queries if "m1_intrabar_candles" in query)
    assert "PRIMARY KEY (account_id, symbol, candle_timestamp, strategy_version)" in candle_query
    assert "candle JSONB" not in candle_query
    assert any("CREATE TABLE IF NOT EXISTS m1_intrabar_outcomes" in query for query in queries)


def test_completed_bid_ask_candle_persists_once():
    candle = {
        "symbol": "EURUSD",
        "timestamp": 1797703200,
        "open": 1.1000,
        "high": 1.1002,
        "low": 1.0999,
        "close": 1.1001,
        "ask_open": 1.1001,
        "ask_high": 1.1003,
        "ask_low": 1.1000,
        "ask_close": 1.1002,
        "complete": True,
    }
    conn = FakeConnection(row=(49889986,))
    assert record_intrabar_candle(conn, account_id=49889986, candle=candle)
    query, params = conn.statements[0]
    assert "ON CONFLICT (account_id, symbol, candle_timestamp, strategy_version) DO NOTHING" in query
    assert params[:4] == (
        49889986, "EURUSD", 1797703200, "m1-intrabar-direction-0.1"
    )
    assert params[4:8] == (1.1, 1.1002, 1.0999, 1.1001)
    assert params[8:] == (1.1001, 1.1003, 1.1, 1.1002)


def test_duplicate_completed_candle_is_ignored():
    conn = FakeConnection(row=None)
    candle = {
        "symbol": "EURUSD", "timestamp": 1797703200,
        "open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1,
        "ask_open": None, "ask_high": None, "ask_low": None, "ask_close": None,
        "complete": True,
    }
    assert record_intrabar_candle(conn, account_id=49889986, candle=candle) is False


def test_completed_candle_rejects_partial_or_invalid_ohlc():
    base = {
        "symbol": "EURUSD", "timestamp": 1797703200,
        "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.15,
        "ask_open": 1.1001, "ask_high": 1.2001, "ask_low": 1.0001,
        "ask_close": 1.1501, "complete": True,
    }
    assert record_intrabar_candle(
        FakeConnection(), account_id=49889986,
        candle={**base, "complete": False},
    ) is False
    for changes in (
        {"high": 0.9},
        {"ask_open": None},
        {"timestamp": True},
    ):
        with pytest.raises(ValueError):
            record_intrabar_candle(
                FakeConnection(), account_id=49889986, candle={**base, **changes}
            )



def test_buy_outcome_measures_bid_favorable_and_adverse_excursion():
    decision = {
        "signal": "BUY",
        "candle_timestamp": 1000,
        "entry_reference": 1.1002,
        "pip_size": 0.0001,
    }
    bars = [
        {
            "candle_timestamp": 1060,
            "bid_high": 1.1008, "bid_low": 1.0999, "bid_close": 1.1005,
        }
    ]
    result = calculate_intrabar_outcome(decision, bars, horizon_bars=1)
    assert result == {
        "signal": "BUY",
        "horizon_bars": 1,
        "favorable_excursion_pips": 6.0,
        "adverse_excursion_pips": 3.0,
        "final_move_pips": 3.0,
        "bars_observed": 1,
    }


def test_sell_outcome_measures_ask_favorable_and_adverse_excursion():
    decision = {
        "signal": "SELL",
        "candle_timestamp": 1000,
        "entry_reference": 1.1000,
        "pip_size": 0.0001,
    }
    bars = [
        {
            "candle_timestamp": 1060,
            "ask_high": 1.1004, "ask_low": 1.0992, "ask_close": 1.0995,
        }
    ]
    result = calculate_intrabar_outcome(decision, bars, horizon_bars=1)
    assert result == {
        "signal": "SELL",
        "horizon_bars": 1,
        "favorable_excursion_pips": 8.0,
        "adverse_excursion_pips": 4.0,
        "final_move_pips": 5.0,
        "bars_observed": 1,
    }


def test_outcome_waits_for_full_consecutive_horizon_bars():
    decision = {
        "signal": "BUY", "candle_timestamp": 1000,
        "entry_reference": 1.1, "pip_size": 0.0001,
    }
    bars = [
        {"candle_timestamp": 1060, "bid_high": 1.1002, "bid_low": 1.1, "bid_close": 1.1001},
        {"candle_timestamp": 1180, "bid_high": 1.1003, "bid_low": 1.1, "bid_close": 1.1002},
    ]
    assert calculate_intrabar_outcome(decision, bars, horizon_bars=3) is None
    assert calculate_intrabar_outcome(decision, bars, horizon_bars=1) is not None



def test_completed_candle_measures_ready_candidate_horizon_in_database():
    decision = {
        "signal": "BUY",
        "candle_timestamp": 1000,
        "entry_reference": 1.1002,
        "pip_size": 0.0001,
    }
    calls = []

    class Cursor:
        def __init__(self, row=None, rows=None):
            self.row = row
            self.rows = rows or []

        def fetchone(self):
            return self.row

        def fetchall(self):
            return self.rows

    class OutcomeConnection:
        def execute(self, query, params=None):
            calls.append((query, params))
            if "SELECT candle_timestamp, decision" in query:
                return Cursor(rows=[(1000, decision)])
            if "SELECT candle_timestamp, bid_high" in query:
                return Cursor(rows=[(1060, 1.1008, 1.0999, 1.1005, 1.1009, 1.1000, 1.1006)])
            if "INSERT INTO m1_intrabar_outcomes" in query:
                return Cursor(row=(123,))
            raise AssertionError("unexpected SQL in outcome measurement")

    conn = OutcomeConnection()
    inserted = measure_intrabar_outcomes_for_candle(
        conn, account_id=123, symbol="EURUSD", candle_timestamp=1060
    )
    assert inserted == 1
    insert_call = next(call for call in calls if "INSERT INTO m1_intrabar_outcomes" in call[0])
    assert insert_call[1][0:5] == (
        123, "EURUSD", 1000, "m1-intrabar-direction-0.1", "BUY"
    )
    assert insert_call[1][5] == 1
    assert insert_call[1][6:9] == (6.0, 3.0, 3.0)



def test_shadow_outcome_summary_labels_positive_move_rate_not_trade_win_rate():
    class Cursor:
        def fetchall(self):
            return [("BUY", 1, 10, 6.5, 2.1, 3.2, 0.7)]

    class Connection:
        def execute(self, query, params):
            assert "m1_intrabar_outcomes" in query
            assert params == (49889986, 30)
            return Cursor()

    rows = summarize_intrabar_outcomes(
        Connection(), account_id=49889986, days=30
    )
    assert rows == [{
        "signal": "BUY",
        "horizon_bars": 1,
        "sample_count": 10,
        "average_favorable_excursion_pips": 6.5,
        "average_adverse_excursion_pips": 2.1,
        "average_final_move_pips": 3.2,
        "positive_final_move_rate_pct": 70.0,
    }]


def test_shadow_outcome_summary_rejects_invalid_day_window():
    with pytest.raises(ValueError):
        summarize_intrabar_outcomes(FakeConnection(), account_id=49889986, days=31)
