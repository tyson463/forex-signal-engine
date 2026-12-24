from contextlib import contextmanager

from m1_shadow_scanner import run_m1_shadow_scan


class Cursor:
    rowcount = 0
    def __init__(self, row=None):
        self.row = row
    def fetchone(self):
        return self.row
    def fetchall(self):
        return []


class FakeConnection:
    def __init__(self, store):
        self.store = store
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def execute(self, sql, params=None):
        if "INSERT INTO candle_shadow_decisions" in sql:
            key = (params[0], params[1], params[3])
            if key in self.store:
                return Cursor(None)
            self.store.add(key)
            return Cursor((1,))
        return Cursor(None)


def _fixture():
    now = 1_800_000_060.0
    candles = []
    price = 1.1000
    for index in range(20):
        stamp = int(now) - (20 - index) * 60
        candles.append({
            "timestamp": stamp, "open": price, "high": price + 0.0003,
            "low": price - 0.0003, "close": price + 0.00002,
            "complete": True,
        })
        price += 0.00001
    return now, candles


def test_m1_scan_persists_each_symbol_candle_only_once():
    now, candles = _fixture()
    store = set()

    def connect():
        return FakeConnection(store)

    def fetch_history(**kwargs):
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    args = dict(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes, connect=connect, now_timestamp=now,
        symbols=("EURUSD",),
    )
    first = run_m1_shadow_scan(**args)
    second = run_m1_shadow_scan(**args)

    assert first["evaluated_symbols"] == 1
    assert first["new_decisions_saved"] == 1
    assert second["evaluated_symbols"] == 1
    assert second["new_decisions_saved"] == 0
    assert len(store) == 1
    assert first["orders_submitted"] is False
    assert first["live_trading_enabled"] is False
    assert first["research_only"] is True
    assert first["execution_enabled"] is False
    assert first["execution_path_armed"] is False
    assert first["decision_generation_research_only"] is True
    assert first["decisions"][0]["directional_edge_policy"]["status"] == "NOT_ASSESSED_NO_REGIME"
    assert first["decisions"][0]["directional_edge_policy"]["execution_enabled"] is False
    assert first["decisions"][0]["signal_skill_policy"]["status"] == "NOT_ASSESSED_NO_REGIME"
    assert first["decisions"][0]["signal_skill_policy"]["execution_enabled"] is False


def test_m1_scan_fails_closed_for_invalid_account():
    try:
        run_m1_shadow_scan(
            account_id=0, fetch_history=lambda **kwargs: {},
            fetch_quotes=lambda **kwargs: {}, connect=lambda: None,
            symbols=("EURUSD",),
        )
    except ValueError as exc:
        assert "DEMO account" in str(exc)
    else:
        raise AssertionError("invalid account must fail closed")


def test_m1_execution_callback_runs_once_only_for_new_completed_candle(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now, candles = _fixture()
    store = set()
    calls = []

    def fake_process(self, **kwargs):
        return {
            "signal": "BUY", "strategy_version": "single-candle-impulse-0.1",
            "reason": "test impulse", "_completed_candle": dict(kwargs["candle"]),
            "_atr": 0.001, "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def connect():
        return FakeConnection(store)

    def fetch_history(**kwargs):
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    def execute(decision):
        calls.append(decision)
        assert decision["_completed_candle"]["complete"] is True
        assert decision["_atr"] == 0.001
        return {"status": "NOT_SENT", "orders_submitted": False}

    args = dict(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes, connect=connect, now_timestamp=now,
        symbols=("EURUSD",), execute_signal=execute,
    )
    first = run_m1_shadow_scan(**args)
    second = run_m1_shadow_scan(**args)

    assert len(calls) == 2
    assert first["decisions"][0]["execution"]["status"] == "NOT_SENT"
    assert first["execution_enabled"] is True
    assert first["execution_path_armed"] is True
    assert first["decisions"][0]["execution_path_armed"] is True
    assert second["decisions"][0]["duplicate"] is True
    assert second["decisions"][0]["signal"] == "BUY"



def test_m5_shadow_scan_is_research_only_and_requests_five_minute_history(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now = 1_800_000_300.0
    candles = []
    price = 1.1000
    for index in range(20):
        stamp = int(now) - (20 - index) * 300
        candles.append({
            "timestamp": stamp, "open": price, "high": price + 0.0003,
            "low": price - 0.0003, "close": price + 0.00002,
            "complete": True,
        })
        price += 0.00001
    store = set()
    requested = []
    processed = []

    def fake_process(self, **kwargs):
        processed.append(kwargs)
        return {
            "signal": "WAIT", "strategy_version": kwargs["strategy_version"],
            "reason": "test", "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def fetch_history(**kwargs):
        requested.append(kwargs["period"])
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    result = run_m1_shadow_scan(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes, connect=lambda: FakeConnection(store),
        now_timestamp=now, symbols=("EURUSD",), candle_period="M5",
    )

    assert requested == ["M5"]
    assert processed[0]["candle_period_seconds"] == 300
    assert processed[0]["max_candle_age_seconds"] == 450
    assert processed[0]["strategy_version"] == "single-candle-impulse-0.1-M5"
    assert result["timeframe"] == "M5"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["execution_path_armed"] is False
    assert result["orders_submitted"] is False




def test_h1_shadow_scan_is_research_only_and_requests_hourly_history(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now = 1_800_003_600.0
    candles = []
    price = 1.1000
    for index in range(20):
        stamp = int(now) - (20 - index) * 3600
        candles.append({
            "timestamp": stamp, "open": price, "high": price + 0.0003,
            "low": price - 0.0003, "close": price + 0.00002,
            "complete": True,
        })
        price += 0.00001
    store = set()
    requested = []
    processed = []

    def fake_process(self, **kwargs):
        processed.append(kwargs)
        return {
            "signal": "WAIT", "strategy_version": kwargs["strategy_version"],
            "reason": "test", "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def fetch_history(**kwargs):
        requested.append(kwargs["period"])
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    result = run_m1_shadow_scan(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes, connect=lambda: FakeConnection(store),
        now_timestamp=now, symbols=("EURUSD",), candle_period="H1",
    )

    assert requested == ["H1"]
    assert processed[0]["candle_period_seconds"] == 3600
    assert processed[0]["max_candle_age_seconds"] == 5400
    assert processed[0]["strategy_version"] == "single-candle-impulse-0.1-H1"
    assert result["timeframe"] == "H1"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["execution_path_armed"] is False
    assert result["orders_submitted"] is False



def test_m1_scan_refreshes_stale_completed_history_once(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now, fresh_candles = _fixture()
    stale_candles = [
        {**row, "timestamp": row["timestamp"] - 120}
        for row in fresh_candles
    ]
    calls = []
    store = set()
    evaluated = []

    def fake_process(self, **kwargs):
        evaluated.append(kwargs["candle"]["timestamp"])
        return {
            "signal": "WAIT", "strategy_version": kwargs["strategy_version"],
            "reason": "test", "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def fetch_history(**kwargs):
        calls.append(kwargs["symbol"])
        return {"candles": stale_candles if len(calls) == 1 else fresh_candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    result = run_m1_shadow_scan(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes,
        connect=lambda: FakeConnection(store), now_timestamp=now,
        symbols=("EURUSD",),
    )

    assert calls == ["EURUSD", "EURUSD"]
    assert evaluated == [fresh_candles[-1]["timestamp"]]
    assert result["evaluated_symbols"] == 1
    assert result["new_decisions_saved"] == 1
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False


def test_m1_scan_does_not_use_generic_event_timestamp_to_refresh_stale_bid():
    now, candles = _fixture()
    store = set()

    def fetch_history(**kwargs):
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available",
            "bid": 1.1001, "ask": 1.1002,
            "bid_timestamp": now - 30,
            "ask_timestamp": now,
            # A newer generic event must not make the old bid look fresh.
            "event_timestamp": now,
        }]}

    result = run_m1_shadow_scan(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes,
        connect=lambda: FakeConnection(store), now_timestamp=now,
        symbols=("EURUSD",),
    )

    assert result["evaluated_symbols"] == 1
    decision = result["decisions"][0]
    assert decision["signal"] == "WAIT"
    assert "stale" in decision["reason"].lower()
    assert decision["bid_age_seconds"] == 30.0
    assert decision["ask_age_seconds"] == 0.0
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False



def test_m1_scan_uses_one_quote_snapshot_time_for_all_symbols(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now, candles = _fixture()
    store = set()
    evaluated_times = []

    def fake_process(self, **kwargs):
        evaluated_times.append(kwargs["now_timestamp"])
        return {
            "signal": "WAIT", "strategy_version": "single-candle-impulse-0.1",
            "reason": "test snapshot timing", "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def fetch_quotes(**kwargs):
        return {"prices": [
            {
                "symbol": symbol, "status": "available", "bid": 1.1001,
                "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
                "bid_received_at": now - 9, "ask_received_at": now - 9,
            }
            for symbol in ("EURUSD", "GBPUSD")
        ]}

    result = run_m1_shadow_scan(
        account_id=12345,
        fetch_history=lambda **kwargs: {"candles": candles},
        fetch_quotes=fetch_quotes,
        connect=lambda: FakeConnection(store),
        now_timestamp=now,
        symbols=("EURUSD", "GBPUSD"),
    )

    assert result["evaluated_symbols"] == 2
    assert evaluated_times == [now, now]
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False



def test_m1_scan_normalizes_millisecond_candle_timestamps_before_evaluation(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now, candles = _fixture()
    millisecond_candles = [
        {**row, "timestamp": row["timestamp"] * 1000}
        for row in candles
    ]
    seen = []

    def fake_process(self, **kwargs):
        seen.append(kwargs["candle"]["timestamp"])
        return {
            "signal": "WAIT", "strategy_version": kwargs["strategy_version"],
            "reason": "normalized timestamp", "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    result = run_m1_shadow_scan(
        account_id=12345,
        fetch_history=lambda **kwargs: {"candles": millisecond_candles},
        fetch_quotes=lambda **kwargs: {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]},
        connect=lambda: FakeConnection(set()),
        now_timestamp=now,
        symbols=("EURUSD",),
    )

    assert seen == [candles[-1]["timestamp"]]
    assert result["evaluated_symbols"] == 1
    assert result["errors"] == []
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False



def test_typed_candidate_and_pipeline_errors_are_proven_not_sent(monkeypatch):
    from candle_candidate_engine import CandleCandidateError
    from candle_demo_execution import CandleExecutionPipelineError
    from m1_shadow_scanner import CandleShadowEvaluator

    now, candles = _fixture()
    store = set()

    def fake_process(self, **kwargs):
        return {
            "signal": "BUY", "strategy_version": "single-candle-impulse-0.1",
            "reason": "valid impulse", "_completed_candle": dict(kwargs["candle"]),
            "_atr": 0.001, "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    for error in (
        CandleCandidateError("Risk sizing rejected the candidate before reservation."),
        CandleExecutionPipelineError("Verified DEMO account context was incomplete."),
    ):
        result = run_m1_shadow_scan(
            account_id=12345,
            fetch_history=lambda **kwargs: {"candles": candles},
            fetch_quotes=fetch_quotes,
            connect=lambda: FakeConnection(store),
            now_timestamp=now,
            symbols=("EURUSD",),
            execute_signal=lambda decision, error=error: (_ for _ in ()).throw(error),
        )
        execution = result["decisions"][0]["execution"]
        assert execution["status"] == "NOT_SENT"
        assert execution["orders_submitted"] is False
        assert execution["submission_state"] == "NOT_SENT"
        assert execution["retry_allowed"] is True
        assert str(error) == execution["reason"]


def test_m1_scanner_records_both_sides_even_when_signal_is_wait(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now, candles = _fixture()
    store = set()
    journal_calls = []

    class JournalCursor(Cursor):
        rowcount = 1

    class JournalConnection(FakeConnection):
        def execute(self, sql, params=None):
            if "INSERT INTO directional_outcome_observations" in sql:
                journal_calls.append(params)
                return JournalCursor((1,))
            return super().execute(sql, params)

    def fake_process(self, **kwargs):
        return {
            "signal": "WAIT", "strategy_version": "single-candle-impulse-0.1",
            "reason": "no directional edge", "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"], "duplicate": False,
            "research_only": True, "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)
    result = run_m1_shadow_scan(
        account_id=12345,
        fetch_history=lambda **kwargs: {"candles": candles},
        fetch_quotes=lambda **kwargs: {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]},
        connect=lambda: JournalConnection(store),
        now_timestamp=now, symbols=("EURUSD",),
    )

    assert result["decisions"][0]["signal"] == "WAIT"
    assert result["directional_outcomes_recorded"] == 2
    assert [row[5] for row in journal_calls] == ["BUY", "SELL"]
    assert [row[6] for row in journal_calls] == [1.1002, 1.1001]
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False



def test_execution_audit_links_direction_context_and_marks_attempt_as_non_research():
    from m1_shadow_scanner import _persist_execution_result

    calls = []

    class AuditConnection:
        def execute(self, sql, params):
            calls.append((sql, params))

    decision = {
        "symbol": "EURUSD",
        "candle_timestamp": 1_800_000_000,
        "strategy_version": "single-candle-impulse-0.1",
        "signal": "SELL",
        "research_only": True,
        "direction_assessment": {
            "preferred_side": "SELL", "score": -72.5,
            "structure": "BEARISH", "research_only": True,
        },
        "reason": "Bearish impulse",
        "pre_cost_signal": "SELL",
        "body_ratio": 0.72,
        "close_location": 0.91,
        "spread_pips": 1.1,
    }
    _persist_execution_result(
        AuditConnection(), decision,
        {"status": "NOT_SENT", "orders_submitted": False, "retry_allowed": True},
    )

    assert len(calls) == 1
    import json
    audit = json.loads(calls[0][1][0])
    assert audit["research_only"] is False
    assert audit["execution_enabled"] is True
    assert audit["execution_attempted"] is True
    assert audit["signal"] == "SELL"
    assert audit["strategy_version"] == "single-candle-impulse-0.1"
    assert audit["direction_assessment"]["score"] == -72.5
    assert audit["candle_context"]["body_ratio"] == 0.72
    assert audit["execution"]["status"] == "NOT_SENT"


def test_signal_skill_uses_same_candle_chosen_vs_opposite_and_stays_research_only():
    from m1_shadow_scanner import _load_engine_signal_skill

    class Result:
        def fetchall(self):
            return [(100, 3.0, 0.0, 5)] * 60

    class Connection:
        def __init__(self):
            self.sql = ""
            self.params = None

        def execute(self, sql, params):
            self.sql = sql
            self.params = params
            return Result()

    conn = Connection()
    result = _load_engine_signal_skill(
        conn, account_id=123, symbol="EURUSD",
        strategy_version="test-v1", regime="TRENDING_UP",
    )
    assert "JOIN directional_outcome_observations AS sell" in conn.sql
    assert "sell.engine_signal = buy.engine_signal" in conn.sql
    assert "buy.engine_signal IN ('BUY', 'SELL')" in conn.sql
    assert result["status"] == "CLEAR_POSITIVE_MODEL_EDGE"
    assert result["signals"] == 300
    assert result["execution_enabled"] is False
    assert result["signal_count_impact"] == 0

def test_m1_refreshes_all_stale_histories_before_fresh_quote_snapshot(monkeypatch):
    from m1_shadow_scanner import CandleShadowEvaluator

    now, fresh_candles = _fixture()
    stale_candles = [
        {**row, "timestamp": row["timestamp"] - 120}
        for row in fresh_candles
    ]
    symbols = ("EURUSD", "GBPUSD")
    history_calls = {symbol: 0 for symbol in symbols}
    processed = []
    store = set()

    def fake_process(self, **kwargs):
        processed.append(kwargs)
        assert kwargs["now_timestamp"] == now
        assert kwargs["quote"]["bid_timestamp"] == now
        assert kwargs["quote"]["ask_timestamp"] == now
        return {
            "signal": "WAIT",
            "strategy_version": kwargs["strategy_version"],
            "reason": "test",
            "candle_timestamp": kwargs["candle"]["timestamp"],
            "symbol": kwargs["symbol"],
            "duplicate": False,
            "research_only": True,
            "orders_submitted": False,
        }

    monkeypatch.setattr(CandleShadowEvaluator, "process", fake_process)

    def fetch_history(*, symbol, **kwargs):
        history_calls[symbol] += 1
        return {
            "candles": stale_candles if history_calls[symbol] == 1 else fresh_candles
        }

    def fetch_quotes(*, symbols, **kwargs):
        # Every stale history must have been refreshed before the live quote
        # snapshot is requested; otherwise the first refresh would age quotes
        # for all later symbols beyond the 10-second execution limit.
        assert tuple(symbols) == symbols_expected
        assert history_calls == {"EURUSD": 2, "GBPUSD": 2}
        return {
            "prices": [
                {
                    "symbol": symbol,
                    "status": "available",
                    "bid": 1.1001,
                    "ask": 1.1002,
                    "bid_timestamp": now - 300,
                    "ask_timestamp": now - 300,
                    "bid_received_at": now,
                    "ask_received_at": now,
                }
                for symbol in symbols
            ]
        }

    symbols_expected = symbols
    result = run_m1_shadow_scan(
        account_id=12345,
        fetch_history=fetch_history,
        fetch_quotes=fetch_quotes,
        connect=lambda: FakeConnection(store),
        now_timestamp=now,
        symbols=symbols,
    )

    assert history_calls == {"EURUSD": 2, "GBPUSD": 2}
    assert len(processed) == 2
    assert result["evaluated_symbols"] == 2
    assert result["new_decisions_saved"] == 2
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False
