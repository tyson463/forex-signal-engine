from cryptography.fernet import Fernet

from app import _cipher, _state_hash, health


def test_health_is_demo_only():
    assert health() == {
        "status": "ok",
        "mode": "DEMO",
        "live_trading_enabled": False,
        "candle_engine_primary": False,
        "demo_autonomous_trading_enabled": False,
        "m1_demo_execution_enabled": False,
    }


def test_state_hash_does_not_store_raw_state():
    value = "a-random-oauth-state"
    assert _state_hash(value) != value
    assert len(_state_hash(value)) == 64


def test_fernet_round_trip(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)
    encrypted = _cipher().encrypt(b"private-token")
    assert _cipher().decrypt(encrypted) == b"private-token"



def test_position_requires_both_positive_protection_levels():
    from app import _position_has_verified_protection

    assert _position_has_verified_protection({"stop_loss": 1.1, "take_profit": 1.2})
    assert not _position_has_verified_protection({"stop_loss": 1.1, "take_profit": None})
    assert not _position_has_verified_protection({"stop_loss": 0, "take_profit": 1.2})
    assert not _position_has_verified_protection({"stop_loss": "invalid", "take_profit": 1.2})
    assert not _position_has_verified_protection(None)



def test_profit_manager_runs_even_when_market_scan_is_already_running(monkeypatch):
    import app as app_module

    calls = []
    monkeypatch.setattr(
        app_module, "_run_profit_manager_tick",
        lambda key: calls.append(("manager", key)) or {
            "mode": "DEMO", "status": "PROFIT_MANAGER_MONITORED", "account_id": 123,
        },
    )
    monkeypatch.setattr(
        app_module, "_reconcile_before_profit_manager_gate",
        lambda result: calls.append(("reconcile", result["account_id"])) or {
            "status": "COMPLETE",
        },
    )
    monkeypatch.setattr(
        app_module, "_run_m1_shadow_scan_job",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("a second market scan must not start while one is active")
        ),
    )

    assert app_module._M1_BACKGROUND_LOCK.acquire(blocking=False)
    try:
        app_module._run_m1_shadow_scan_background("test-start-key")
    finally:
        app_module._M1_BACKGROUND_LOCK.release()

    assert calls == [("manager", "test-start-key"), ("reconcile", 123)]



def test_existing_profit_exit_intent_does_not_return_before_entry_scan():
    import inspect
    import app as app_module

    source = inspect.getsource(app_module.ctrader_autonomous_demo_tick)
    assert '"action": "HOLD_ALREADY_ATTEMPTED"' in source
    assert "continuing entry scan without retry" in source
    assert '"status": "PROFIT_EXIT_ALREADY_ATTEMPTED"' not in source


def test_daily_risk_routes_use_nairobi_midnight_window():
    import inspect
    import app as app_module

    daily_loss_source = inspect.getsource(app_module.ctrader_demo_daily_loss)
    candidate_source = inspect.getsource(app_module.ctrader_demo_candidate)

    assert "nairobi_daily_history_window(now)" in daily_loss_source
    assert "nairobi_daily_history_window(now)" in candidate_source
    assert "now.replace(hour=0, minute=0, second=0, microsecond=0)" not in daily_loss_source
    assert "now.replace(hour=0, minute=0, second=0, microsecond=0)" not in candidate_source



def test_research_sample_inspection_is_authorized_and_paginated(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    calls = []

    class FakeConnection:
        def execute(self, query, params):
            normalized = " ".join(query.split())
            calls.append((normalized, params))
            if normalized.startswith("SELECT status FROM research_tournament_jobs"):
                return self._result(("completed",))
            if normalized.startswith("SELECT chunk_index,start_offset,object_key,row_count,sha256"):
                return self._result(None)
            if normalized.startswith("SELECT object_key,row_count,sha256 FROM research_supervised_sample_archives"):
                return self._result(None)
            if normalized.startswith("SELECT COUNT(*) FROM research_supervised_samples"):
                return self._result((2,))
            if normalized.startswith("SELECT sample_index"):
                return self._result((
                    0, "EURUSD", "trend_pullback", "TREND", "BUY",
                    100, 200, "block-1", {"rsi14": 52.0}, 1, 3.0, 0.5, 1.0,
                ))
            raise AssertionError(f"Unexpected query: {normalized}")

        @staticmethod
        def _result(row):
            class Result:
                def fetchone(self):
                    return row
                def fetchall(self):
                    return [] if row is None else [row]
            return Result()

    @contextmanager
    def fake_connect():
        yield FakeConnection()

    authorized = []
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(
        app_module, "_require_start_key",
        lambda key: authorized.append(key),
    )

    result = app_module.get_research_tournament_samples(
        "job-123", limit=1, offset=1, x_start_key="secret",
    )

    assert authorized == ["secret"]
    assert result["job_status"] == "completed"
    assert result["total_samples"] == 2
    assert result["limit"] == 1
    assert result["offset"] == 1
    assert result["samples"][0]["features"] == {"rsi14": 52.0}
    assert result["samples"][0]["direction"] == "BUY"
    assert result["research_only"] is True
    assert result["orders_submitted"] is False
    assert calls[-1][1] == ("job-123", 1, 1)




def test_research_runtime_control_reports_off_when_enabled(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    authorized = []

    class Result:
        def fetchone(self):
            from datetime import datetime, timezone
            return (True, datetime(2026, 12, 23, tzinfo=timezone.utc), "api")

    class Connection:
        def execute(self, query, params=None):
            assert "research_runtime_control" in query
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: authorized.append(key))
    result = app_module.get_research_control(x_start_key="valid")

    assert authorized == ["valid"]
    assert result["enabled"] is True
    assert result["switch"] == "OFF"
    assert result["research_only"] is True
    assert result["orders_submitted"] is False


def test_research_runtime_control_can_be_paused_without_deploy(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    calls = []
    class Result:
        def fetchone(self):
            from datetime import datetime, timezone
            return (False, datetime(2026, 12, 23, tzinfo=timezone.utc), "api")

    class Connection:
        def execute(self, query, params=None):
            calls.append((query, params))
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    result = app_module.set_research_control(enabled=False, x_start_key="valid")

    assert result["enabled"] is False
    assert result["switch"] == "ON"
    assert result["active_jobs_pause_at_safe_checkpoint"] is True
    assert calls[0][1] == (False,)


def test_research_runtime_switch_is_read_from_database(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    class Result:
        def fetchone(self):
            return (False,)

    class Connection:
        def execute(self, query, params=None):
            assert "research_runtime_control" in query
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    assert app_module._research_runs_enabled() is False
    assert app_module._research_runs_paused() is True


def test_research_pause_raises_cooperative_checkpoint(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "_research_runs_enabled", lambda: False)
    try:
        app_module._assert_research_enabled("job-1", "test_checkpoint")
    except app_module.ResearchPaused:
        pass
    else:
        raise AssertionError("a paused research run must stop at its next checkpoint")


def test_research_queue_claim_is_guarded_by_runtime_switch(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    captured = []
    class Result:
        def fetchone(self):
            return None

    class Connection:
        def execute(self, query, params=None):
            captured.append(query)
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    assert app_module._claim_next_research_job() is None
    assert "research_runtime_control" in captured[0]
    assert "control.enabled=TRUE" in captured[0]



def test_completed_research_job_exposes_persisted_safety_flags(monkeypatch):
    from contextlib import contextmanager
    from datetime import datetime, timezone
    import app as app_module

    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    payload = {"research_only": True, "execution_enabled": False, "orders_submitted": False}
    class Result:
        def fetchone(self):
            return (
                "completed", "M15", 8, now, now, payload, None,
                "completed", None,
                {"EURUSD": {"pages_fetched": 8, "candles": [{"timestamp": 1}], "complete": True, "metadata": {}}},
                {"EURUSD": {"complete": True, "quote_state": {"total_pages": 2}}},
                None, 1, 0,
            )
    class Connection:
        def execute(self, query, params=None):
            assert "FROM research_tournament_jobs" in query
            assert params == ("job-123",)
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    result = app_module.get_research_tournament_job("job-123", x_start_key="valid")
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["progress"]["stage"] == "completed"
    assert result["progress"]["history_symbols_completed"] == 1
    assert result["progress"]["history_pages_fetched"] == 8
    assert result["progress"]["history_candles_saved"] == 1
    assert result["progress"]["spread_symbols_completed"] == 1
    payload["execution_enabled"] = True
    payload["orders_submitted"] = True
    unsafe = app_module.get_research_tournament_job("job-123", x_start_key="valid")
    assert unsafe["execution_enabled"] is True
    assert unsafe["orders_submitted"] is True
    payload.pop("execution_enabled")
    incomplete = app_module.get_research_tournament_job("job-123", x_start_key="valid")
    assert incomplete["execution_enabled"] is None


def test_research_history_coverage_persists_data_quality_and_time_window():
    from app import _research_history_coverage
    history = {"history": {"EURUSD": {
        "candle_count": 3, "candles": [{"timestamp": 60}, {"timestamp": 120}, {"timestamp": 240}],
        "pages_fetched": 2, "segment_lengths": [2, 1], "gap_count": 1, "contiguous": False,
        "expected_bar_count": 4, "observed_bar_count": 3, "missing_bar_count": 1,
        "coverage_ratio": 0.75, "data_quality": {"duplicate_timestamp_observations": 1, "invalid_ohlc_count": 2}, "errors": [],
    }}}
    costs = {"reports": {"EURUSD": {"spread_cost_pips_p95": 1.2}}, "errors": {}}
    result = _research_history_coverage(history, costs)["EURUSD"]
    assert result["expected_bar_count"] == 4
    assert result["observed_bar_count"] == 3
    assert result["missing_bar_count"] == 1
    assert result["coverage_ratio"] == 0.75
    assert result["data_quality"]["invalid_ohlc_count"] == 2
    assert result["first_candle_timestamp"] == 60
    assert result["last_candle_timestamp"] == 240
    assert result["historical_spread_cost"]["spread_cost_pips_p95"] == 1.2



def test_research_tournament_summary_persists_complete_specialist_reports():
    from app import _research_tournament_summary

    report_keys = (
        "symbols", "trade_count", "daily_strategy_outcomes", "tournament", "directional_tournament",
        "specialist_discovery", "specialist_rankings", "specialist_rolling_oos",
        "specialist_promotion_gate", "specialist_validation",
        "cost_sensitivity", "directional_cost_sensitivity", "cost_model",
        "totals", "supervised_dataset_summary", "supervised_model_evaluation",
    )
    tournament = {key: {"sentinel": key} for key in report_keys}
    tournament["trade_count"] = 12

    persisted = _research_tournament_summary(tournament)

    assert tuple(persisted) == report_keys
    assert persisted["specialist_rankings"] is tournament["specialist_rankings"]
    assert persisted["specialist_rolling_oos"] is tournament["specialist_rolling_oos"]
    assert persisted["specialist_promotion_gate"] is tournament["specialist_promotion_gate"]
    assert persisted["trade_count"] == 12


def test_research_tournament_summary_fails_closed_on_missing_decision_reports():
    import pytest
    from app import _research_tournament_summary

    with pytest.raises(ValueError, match="specialist_rankings"):
        _research_tournament_summary({"trade_count": 0})



def test_start_research_tournament_resumes_budget_paused_job(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    statements = []
    class Result:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row

    class Connection:
        def execute(self, query, params=None):
            normalized = " ".join(query.split())
            statements.append((normalized, params))
            if "SELECT job_id,status,timeframe,pages FROM research_tournament_jobs" in normalized:
                return Result(("paused-job-789", "paused", "M15", 8))
            return Result(None)

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    result = app_module.start_research_tournament(
        timeframe="M15", pages=8, x_start_key="valid",
    )

    assert result["job_id"] == "paused-job-789"
    assert result["status"] == "queued"
    assert result["reused_existing_job"] is True
    assert any(
        "SET status='queued'" in query and params == ("paused-job-789",)
        for query, params in statements
    )
    assert not any("INSERT INTO research_tournament_jobs" in query for query, _ in statements)


def test_start_research_tournament_reuses_existing_active_job(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    statements = []

    class Result:
        def fetchone(self):
            return ("existing-job-456", "running", "M15", 8)

    class Connection:
        def execute(self, query, params=None):
            normalized = " ".join(query.split())
            statements.append(normalized)
            if "SELECT job_id,status,timeframe,pages FROM research_tournament_jobs" in normalized:
                return Result()
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    result = app_module.start_research_tournament(
        timeframe="H1", pages=2, x_start_key="valid",
    )

    assert result["job_id"] == "existing-job-456"
    assert result["status"] == "running"
    assert result["timeframe"] == "M15"
    assert result["pages"] == 8
    assert result["reused_existing_job"] is True
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert not any("INSERT INTO research_tournament_jobs" in query for query in statements)


def test_mtf_execution_fallback_preserves_stale_m15_wait_status(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "_require_start_key", lambda value: None)
    monkeypatch.setenv("CANDLE_ENGINE_PRIMARY", "true")
    monkeypatch.setenv("ENABLE_MTF_DEMO_FALLBACK", "true")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    monkeypatch.setattr(
        app_module, "ctrader_demo_candidate",
        lambda **kwargs: {
            "mode": "DEMO", "status": "WAIT_M15_STALE", "candidate": False,
            "signal": "WAIT", "score": 0, "classification": "DATA_STALE",
            "reason": "M15 completed candle remains stale after one broker refresh.",
            "orders_submitted": False,
        },
    )
    result = app_module.ctrader_execute_demo_candidate(
        account_id=123, symbol="GBPUSD", x_start_key="test-key",
    )
    assert result["status"] == "WAIT_M15_STALE"
    assert result["reason"].startswith("M15 completed candle remains stale")
    assert result["orders_submitted"] is False


def test_queued_research_between_sessions_does_not_preempt_m1(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    captured = []
    class Result:
        def fetchone(self):
            return (False,)
    class Connection:
        def execute(self, query, params=None):
            captured.append(query)
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    assert app_module._research_tournament_needs_market_data() is False
    query = captured[0]
    assert "status='starting'" in query
    assert "status='running'" in query
    assert "market_data_released_at IS NULL" in query
    assert "status IN ('queued','starting')" not in query


def test_m1_market_data_lease_is_not_blocked_by_queued_research(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    captured = []
    class Result:
        def fetchone(self):
            return ("m1-owner",)
    class Connection:
        def execute(self, query, params=None):
            captured.append(query)
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    assert app_module._acquire_market_data_lease(
        "m1-owner", wait_seconds=0, yield_to_research=True,
    ) is True
    query = captured[0]
    assert "status='starting'" in query
    assert "status='running'" in query
    assert "status IN ('queued','starting')" not in query

def test_startup_can_run_api_without_research_queue_worker(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    calls = []
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("RESEARCH_QUEUE_WORKER_ENABLED", "false")
    monkeypatch.setattr(app_module, "_init_schema", lambda: calls.append("schema"))

    class FakeConnection:
        pass

    @contextmanager
    def fake_connect():
        yield FakeConnection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    for name in (
        "ensure_order_ledger",
        "ensure_strategy_observation_schema",
        "ensure_strategy_lifecycle_schema",
        "ensure_satan_outcome_schema",
        "ensure_rejection_event_schema",
        "ensure_broker_deal_audit_schema",
    ):
        monkeypatch.setattr(app_module, name, lambda conn: None)
    monkeypatch.setattr(
        app_module, "_start_research_queue_worker",
        lambda: calls.append("worker"),
    )

    app_module.initialize_database_schema()

    assert calls == ["schema"]



def test_research_samples_api_reads_chunk_archive_page(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    calls = []

    class Result:
        def __init__(self, rows):
            self.rows = rows
        def fetchone(self):
            return self.rows[0] if self.rows else None
        def fetchall(self):
            return self.rows

    class FakeConnection:
        def execute(self, query, params=None):
            normalized = " ".join(query.split())
            calls.append(normalized)
            if normalized.startswith("SELECT status FROM research_tournament_jobs"):
                return Result([("completed",)])
            if normalized.startswith("SELECT chunk_index,start_offset,object_key,row_count,sha256"):
                return Result([(0, 0, "chunk-0.gz", 2, "digest")])
            raise AssertionError(f"Unexpected query: {normalized}")

    @contextmanager
    def fake_connect():
        yield FakeConnection()

    archived_row = {
        "sample_index": 7, "symbol": "EURUSD", "strategy": "trend_pullback",
        "regime": "TREND", "direction": "BUY", "entry_timestamp": 100,
        "label_end_timestamp": 200, "independence_group": "block-7",
        "features": {"rsi14": 52.0}, "target": 1, "net_pips": 3.0,
        "net_r": 0.5, "cluster_sample_weight": 1.0,
    }
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(
        app_module, "load_archived_sample_page",
        lambda manifests, offset, limit: [archived_row],
    )

    result = app_module.get_research_tournament_samples(
        "job-archive", limit=1, offset=1, x_start_key="secret",
    )

    assert result["total_samples"] == 2
    assert result["samples"] == [archived_row]
    assert result["research_only"] is True
    assert result["orders_submitted"] is False
    assert not any("COUNT(*) FROM research_supervised_samples" in q for q in calls)
