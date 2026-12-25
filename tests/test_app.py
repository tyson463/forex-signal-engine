import pytest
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



def test_position_requires_both_finite_positive_protection_levels():
    from app import _position_has_verified_protection

    assert _position_has_verified_protection({"stop_loss": 1.1, "take_profit": 1.2})
    assert not _position_has_verified_protection({"stop_loss": 1.1, "take_profit": None})
    assert not _position_has_verified_protection({"stop_loss": 0, "take_profit": 1.2})
    assert not _position_has_verified_protection({"stop_loss": "invalid", "take_profit": 1.2})
    assert not _position_has_verified_protection({"stop_loss": float("inf"), "take_profit": 1.2})
    assert not _position_has_verified_protection({"stop_loss": 1.1, "take_profit": float("inf")})
    assert not _position_has_verified_protection({"stop_loss": float("nan"), "take_profit": 1.2})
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
    assert 'decision.get("exit_trigger") == "MISSING_BROKER_STOP_LOSS"' in source
    assert '"status": "PROTECTION_INTERVENTION_REQUIRED"' in source
    assert '"new_entries_allowed": False' in source
    assert '"retry_allowed": False' in source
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
                    return [row]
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
    assert "m1_scan_requests" in captured[0]
    assert "status IN ('queued','running')" in captured[0]
    assert "market_data_scan_leases" in captured[0]
    assert "lease_until > NOW()" in captured[0]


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
        "symbols", "trade_count", "tournament", "directional_tournament",
        "specialist_discovery", "specialist_rankings", "specialist_rolling_oos",
        "specialist_promotion_gate", "specialist_validation",
        "conditional_strategy_switching_replay", "specialist_partition_counts",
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
    recorded = []
    monkeypatch.setattr(
        app_module, "_record_preintent_block",
        lambda **kwargs: recorded.append(kwargs) or {"event_recorded": True},
    )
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
    assert len(recorded) == 1
    assert recorded[0]["reason_code"] == "CANDIDATE_NOT_ELIGIBLE"
    assert recorded[0]["stage"] == "candidate_evaluation"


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



def test_research_tournament_api_accepts_the_twelve_page_scheduled_run():
    import app as app_module

    schema = app_module.app.openapi()
    parameters = schema["paths"]["/research/tournament"]["post"]["parameters"]
    pages = next(item for item in parameters if item["name"] == "pages")
    assert pages["schema"]["minimum"] == 1
    assert pages["schema"]["maximum"] == 12
    assert pages["schema"]["default"] == 12



def test_research_market_data_reacquisition_yields_to_queued_or_running_m1(monkeypatch):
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
    acquired = app_module._acquire_market_data_lease(
        "research-owner", wait_seconds=0, yield_to_m1=True,
    )
    assert acquired is False
    query = captured[0]
    assert "m1_scan_requests" in query
    assert "status IN ('queued','running')" in query


def test_research_initial_and_checkpoint_lease_acquisition_both_yield_to_m1():
    import inspect
    import app as app_module

    source = inspect.getsource(app_module._run_research_tournament_job)
    assert source.count("yield_to_m1=True") == 2
    assert source.count('ResearchPaused("research_yield_to_m1")') == 2
    assert "wait_seconds=0" in source


def test_m1_lease_can_take_priority_over_a_starting_research_job(monkeypatch):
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
    assert "m1_scan_requests" in query
    assert "status IN ('queued','running')" in query
    assert "OR NOT EXISTS" in query



def test_research_market_data_lease_can_start_when_m1_queue_is_empty(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    captured = []

    class Result:
        def fetchone(self):
            return ("research-owner",)

    class Connection:
        def execute(self, query, params=None):
            captured.append(query)
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    assert app_module._acquire_market_data_lease(
        "research-owner", wait_seconds=0, yield_to_m1=True,
    ) is True
    query = captured[0]
    assert "NOT EXISTS" in query
    assert "m1_scan_requests" in query
    assert "status IN ('queued','running')" in query


def test_research_queue_claim_does_not_spin_while_m1_has_priority(monkeypatch):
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
    query = captured[0]
    assert "m1_scan_requests" in query
    assert "status IN ('queued','running')" in query
    assert "market_data_scan_leases" in query
    assert "lease_until > NOW()" in query


def test_daily_research_session_quota_counts_only_measured_worker_time(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    class Result:
        def __init__(self, rows): self.rows = rows
        def fetchall(self): return self.rows

    class Connection:
        def __init__(self): self.calls = 0
        def execute(self, query, params=None):
            self.calls += 1
            if self.calls == 1:
                return Result([
                    ("completed", 1, 3600.0, 1),
                    ("monitor_only", 1, 0.0, 0),
                    ("resume_queued", 1, 0.0, 0),
                    ("interrupted", 1, 300.0, 1),
                    ("running", 1, 1200.0, 1),
                ])
            return Result([])

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    report = app_module.get_research_sessions_daily(x_start_key="valid")

    assert report["daily_quota"] == 10
    assert report["sessions_with_actual_work"] == 3
    assert report["quota_remaining"] == 7
    assert report["totals_by_status"]["monitor_only"]["sessions_with_work"] == 0
    assert report["totals_by_status"]["resume_queued"]["sessions_with_work"] == 0
    assert report["research_only"] is True
    assert report["execution_enabled"] is False
    assert report["orders_submitted"] is False


def test_scheduled_running_job_is_recorded_as_monitor_only_not_work(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    statements = []
    class Result:
        def fetchone(self):
            return ("active-job", "running", "M15", 12)

    class Connection:
        def execute(self, query, params=None):
            statements.append((" ".join(query.split()), params))
            if "SELECT job_id,status,timeframe,pages FROM research_tournament_jobs" in query:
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
        timeframe="M15", pages=12, x_start_key="valid",
        x_research_session_id="123456:1",
        x_research_session_attempt="1",
        x_research_schedule_cron="0 2 * * *",
    )

    assert result["job_id"] == "active-job"
    insert = next((query, params) for query, params in statements
                  if "INSERT INTO research_tournament_sessions" in query)
    assert "'monitor_only' ELSE 'resume_queued' END" in insert[0]
    assert insert[1] == ("123456:1", "123456", 1, "0 2 * * *",
                         "active-job", "running", "0 2 * * *")


def test_research_session_recovery_and_resume_preserve_actual_work(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    captured = []
    class Result:
        def fetchone(self): return None
    class Connection:
        def execute(self, query, params=None):
            captured.append(" ".join(query.split()))
            return Result()

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    app_module._recover_research_queue_jobs()
    app_module._attach_research_session_to_job("job-1")

    recovery = next(query for query in captured
                    if "UPDATE research_tournament_sessions AS session" in query)
    attach = next(query for query in captured
                  if "WITH candidate AS" in query)
    assert "work_seconds = work_seconds +" in recovery
    assert "status=CASE WHEN job.status='queued' THEN 'interrupted' ELSE 'failed' END" in recovery
    assert "'registered','accepted','resume_queued','interrupted'" in attach
    assert "status='starting', work_started_at=NULL" in attach
    assert "work_started_at=NOW()" not in attach
    assert "COALESCE(job.heartbeat_at, session.work_started_at)" in recovery
    assert "progress_started_json=COALESCE" in attach
    assert "history_candles" in attach
    assert "bid_ticks" in attach and "ask_ticks" in attach


def test_scheduled_session_registration_is_idempotent_and_not_work(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    statements = []

    class Result:
        def __init__(self, row=None): self.row = row
        def fetchone(self): return self.row

    class Connection:
        def execute(self, query, params=None):
            statements.append((" ".join(query.split()), params))
            if "SELECT enabled FROM research_runtime_control" in query:
                return Result((True,))
            return Result(None)

    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)

    result = app_module.register_research_session(
        x_start_key="valid",
        x_research_session_id="123456:1",
        x_research_session_attempt="1",
        x_research_schedule_cron="0 2 * * *",
    )

    insert = next((query, params) for query, params in statements
                  if "INSERT INTO research_tournament_sessions" in query)
    assert result["registered"] is True
    assert result["counts_as_work"] is False
    assert result["runtime_enabled"] is True
    assert "ON CONFLICT (workflow_run_id, workflow_attempt) DO UPDATE" in insert[0]
    assert insert[1] == ("123456:1", "123456", 1, "0 2 * * *", "registered", "0 2 * * *")


def _completed_specialist_job_row(validation_rows, *, switching_evidence_status="ELIGIBLE_FOR_RESEARCH_REVIEW_ONLY", paired_count=40, switch_count=5, independent_clusters=40, declared_minimums=None):
    from datetime import datetime, timezone
    replay_hash = "independent-replay-validation-hash"
    declared_minimums = declared_minimums or {
        "independent_replay_clusters": 30,
        "paired_opportunities": 30,
        "switch_events": 5,
    }
    return (
        "completed",
        {"result_schema_version": 1, "research_only": True,
         "execution_enabled": False, "orders_submitted": False,
         "code_revision": "test-revision",
         "tournament": {
            "specialist_partition_counts": {
                "training_observations": 100,
                "specialist_validation_observations": 40,
                "independent_switching_holdout_observations": 40,
            },
            "cost_model": {"type": "spread_proxy"},
            "specialist_validation": {
                "version": "specialist-validation-0.2",
                "validation_results": validation_rows,
            },
            "conditional_strategy_switching_replay": {
                "status": "REPLAY_COMPLETED",
                "evidence_status": switching_evidence_status,
                "research_review_eligible": switching_evidence_status == "ELIGIBLE_FOR_RESEARCH_REVIEW_ONLY",
                "promotion_eligible": False,
                "validation_data_hash": replay_hash,
                "independent_replay_cluster_count": independent_clusters,
                "switch_count": switch_count,
                "paired_opportunity_comparison": {"count": paired_count},
                "minimum_evidence_requirements": declared_minimums,
                "policy_config": {
                    "walk_forward_verified": True,
                    "calibration_id": f"independent-switch-replay-v1:{replay_hash[:16]}",
                    "validation_data_hash": replay_hash,
                    "switch_margin_r": 0.05,
                    "minimum_dwell_seconds": 900,
                    "maximum_evidence_age_seconds": 2592000,
                    "maximum_drawdown_r": 2.0,
                    "confirmation_cycles": 2,
                    "minimum_independent_clusters": 30,
                    "minimum_trades": 48,
                },
            },
         }},
        datetime(2026, 12, 25, tzinfo=timezone.utc),
    )


def test_conditional_strategy_shadow_uses_authoritative_completed_job_evidence(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    statements = []
    selected = {
        "strategy": "ema_pullback", "strategy_version": "v3",
        "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
        "session": "LONDON", "exit_profile": "FIXED_1_5R",
    }
    validation_row = {
        **selected, "status": "VALIDATED_FOR_THIS_CELL",
        "adjusted_lower_bound_r": 0.12, "expectancy_r_per_cluster": 0.25,
        "independent_cluster_count": 40, "trade_count": 60,
        "profit_factor": 1.8, "max_drawdown_r": 0.6,
        "risk_metrics_status": "COMPLETE",
    }
    job_row = _completed_specialist_job_row([validation_row])
    class Result:
        def __init__(self, row=None): self.row = row
        def fetchone(self): return self.row
    class Connection:
        def execute(self, query, params=None):
            statements.append((" ".join(query.split()), params))
            if "FROM research_tournament_jobs" in query:
                return Result(job_row)
            return Result(None)
    @contextmanager
    def fake_connect():
        yield Connection()

    seen = {}
    def evaluator(**kwargs):
        seen.update(kwargs)
        return {
            "status": "PROPOSE_INITIAL_ASSIGNMENT", "reason": "NO_VALID_INCUMBENT",
            "selected": selected, "incumbent": None,
            "calibration_id": kwargs["config"]["calibration_id"],
            "research_only": True, "execution_enabled": False,
            "orders_submitted": False, "live_trading_enabled": False,
        }
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setattr(app_module, "evaluate_strategy_switch", evaluator)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    result = app_module.record_conditional_strategy_shadow_decision(
        payload={
            "research_job_id": "completed-job-123",
            "context": {
                "symbol": "eurusd", "direction": "buy", "regime": "trend",
                "session": "london", "exit_profile": "FIXED_1_5R",
            },
            # Caller-supplied evidence must be ignored; only the completed job is authoritative.
            "candidates": [{"strategy": "caller-spoof", "status": "VALIDATED_FOR_THIS_CELL"}],
            "config": {
                "switch_margin_r": 0.05, "minimum_dwell_seconds": 300,
                "maximum_evidence_age_seconds": 86400, "maximum_drawdown_r": 2.0,
                "confirmation_cycles": 2, "minimum_independent_clusters": 30,
                "minimum_trades": 48,
            },
        },
        x_start_key="valid",
    )

    assert seen["candidates"][0]["strategy"] == "ema_pullback"
    assert seen["candidates"][0]["validation_data_hash"] == seen["config"]["validation_data_hash"]
    assert seen["candidates"][0]["profit_factor"] == 1.8
    assert seen["candidates"][0]["max_drawdown_r"] == 0.6
    # Caller-supplied dwell/sample thresholds are ignored; the completed
    # independent switching replay is the sole source of policy calibration.
    assert seen["config"]["minimum_dwell_seconds"] == 900
    assert seen["config"]["minimum_independent_clusters"] == 30
    assert seen["config"]["minimum_trades"] == 48
    assert seen["config"]["calibration_id"].startswith("research-job:completed-job-123:")
    assert result["evidence_source"]["research_job_id"] == "completed-job-123"
    assert result["evidence_source"]["candidate_count"] == 1
    assert result["persisted_assignment"] == selected
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False
    event_write = next(item for item in statements
                       if "INSERT INTO conditional_strategy_shadow_events" in item[0])
    assert "research_job_id" in event_write[1][-1]
    locked_evidence = next(i for i, item in enumerate(statements)
                           if "FROM research_tournament_jobs" in item[0] and "FOR SHARE" in item[0])
    event_write_index = next(i for i, item in enumerate(statements)
                             if "INSERT INTO conditional_strategy_shadow_events" in item[0])
    assert locked_evidence < event_write_index


def test_conditional_strategy_shadow_persists_confirmation_state_from_authoritative_job(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    current = {
        "strategy": "ema_pullback", "strategy_version": "v2",
        "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
        "session": "LONDON", "exit_profile": "FIXED_1_5R",
    }
    stored_state = {"pending_challenger": ["breakout", "v1"], "consecutive_confirmations": 1,
                    "incumbent_assigned_at": "2026-12-25T00:00:00+00:00"}
    statements = []
    class Result:
        def __init__(self, row=None): self.row = row
        def fetchone(self): return self.row
    class Connection:
        def execute(self, query, params=None):
            statements.append((" ".join(query.split()), params))
            if "FROM research_tournament_jobs" in query:
                return Result(_completed_specialist_job_row([]))
            if "SELECT assignment_json, switch_state_json" in query:
                return Result((current, stored_state))
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()

    seen = {}
    def evaluator(**kwargs):
        seen.update(kwargs)
        return {
            "status": "HOLD_CANDIDATE", "reason": "AWAITING_SWITCH_CONFIRMATION",
            "selected": current, "incumbent": current,
            "pending_challenger": ["breakout", "v1"],
            "consecutive_confirmations": 2, "calibration_id": kwargs["config"]["calibration_id"],
            "research_only": True, "execution_enabled": False,
            "orders_submitted": False, "live_trading_enabled": False,
        }
    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setattr(app_module, "evaluate_strategy_switch", evaluator)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    result = app_module.record_conditional_strategy_shadow_decision(
        payload={
            "research_job_id": "completed-job-456",
            "context": {
                "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                "session": "LONDON", "exit_profile": "FIXED_1_5R",
            },
            "config": {
                "switch_margin_r": 0.05, "minimum_dwell_seconds": 300,
                "maximum_evidence_age_seconds": 86400, "maximum_drawdown_r": 2.0,
                "confirmation_cycles": 2, "minimum_independent_clusters": 30,
                "minimum_trades": 48,
            },
        },
        x_start_key="valid",
    )

    assert seen["candidates"] == []
    assert seen["current_assignment"] == current
    assert seen["switch_state"] == stored_state
    assert result["switch_state"]["pending_challenger"] == ["breakout", "v1"]
    assert result["switch_state"]["consecutive_confirmations"] == 2
    event_write = next(item for item in statements
                       if "INSERT INTO conditional_strategy_shadow_events" in item[0])
    assert event_write[1][1] == "HOLD_CANDIDATE"


def test_conditional_strategy_shadow_read_endpoint_returns_cell_history(monkeypatch):
    from contextlib import contextmanager
    from datetime import datetime, timezone
    import app as app_module

    assignment = {"strategy": "ema_pullback", "strategy_version": "v3"}
    switch_state = {"pending_challenger": None, "consecutive_confirmations": 0}
    observed_at = datetime(2026, 12, 25, tzinfo=timezone.utc)
    statements = []
    class Result:
        def __init__(self, row=None, rows=None): self.row, self.rows = row, rows or []
        def fetchone(self): return self.row
        def fetchall(self): return self.rows
    class Connection:
        def execute(self, query, params=None):
            statements.append((" ".join(query.split()), params))
            if "FROM conditional_strategy_shadow_assignments" in query:
                return Result((assignment, switch_state, observed_at))
            return Result(rows=[(7, observed_at, "PROPOSE_SWITCH", "QUALIFIED_CHALLENGER_CLEARS_MARGIN",
                                "ema_pullback", "v3", "ema_pullback", "v2",
                                "wf-calibration-test", {"research_only": True})])
    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)

    result = app_module.get_conditional_strategy_shadow_state(
        symbol="eurusd", direction="BUY", regime="TREND",
        market_session="LONDON", exit_profile="FIXED_1_5R",
        x_start_key="valid",
    )

    assert result["assignment"] == assignment
    assert result["switch_state"] == switch_state
    assert result["events"][0]["event_id"] == 7
    assert result["events"][0]["decision_status"] == "PROPOSE_SWITCH"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert len(statements) == 2


def test_shadow_decision_event_schema_is_append_only(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    statements = []
    class Connection:
        def execute(self, query, params=None):
            statements.append(" ".join(query.split()))
            return None
    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    app_module._init_schema()

    assert any("CREATE OR REPLACE FUNCTION reject_conditional_strategy_shadow_event_mutation()" in q
               for q in statements)
    assert any("CREATE TRIGGER conditional_strategy_shadow_events_immutable" in q
               for q in statements)
    trigger = next(q for q in statements if "CREATE TRIGGER conditional_strategy_shadow_events_immutable" in q)
    assert "BEFORE UPDATE OR DELETE" in trigger


def test_conditional_strategy_shadow_rejects_unfinished_research_job(monkeypatch):
    from contextlib import contextmanager
    from fastapi import HTTPException
    import app as app_module

    statements = []
    class Result:
        def fetchone(self): return ("running", None, None)
    class Connection:
        def execute(self, query, params=None):
            statements.append(" ".join(query.split()))
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    with pytest.raises(HTTPException) as error:
        app_module.record_conditional_strategy_shadow_decision(
            payload={
                "research_job_id": "still-running",
                "context": {
                    "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                    "session": "LONDON", "exit_profile": "FIXED_1_5R",
                },
                "candidates": [{"strategy": "untrusted-candidate"}],
                "config": {},
            },
            x_start_key="valid",
        )

    assert error.value.status_code == 409
    assert len(statements) == 1
    assert "FROM research_tournament_jobs" in statements[0]


def test_position_stop_loss_must_be_finite_and_positive():
    from app import _position_has_verified_stop_loss

    assert _position_has_verified_stop_loss({"stop_loss": 1.1})
    assert not _position_has_verified_stop_loss({"stop_loss": None})
    assert not _position_has_verified_stop_loss({"stop_loss": 0})
    assert not _position_has_verified_stop_loss({"stop_loss": -1})
    assert not _position_has_verified_stop_loss({"stop_loss": float("inf")})
    assert not _position_has_verified_stop_loss({"stop_loss": float("nan")})
    assert not _position_has_verified_stop_loss({"stop_loss": "bad"})

def test_reconciliation_advisory_lock_uses_autocommit_before_broker_io(monkeypatch):
    from contextlib import contextmanager
    import app as app_module

    observed = []
    class Result:
        def fetchone(self):
            return (False,)
    class Connection:
        autocommit = False
        def execute(self, query, params=None):
            observed.append((query, self.autocommit))
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    result = app_module._run_periodic_demo_order_reconciliation(123)
    assert result["reason"] == "reconciliation_already_running"
    assert observed[0][1] is True
    assert "pg_try_advisory_lock" in observed[0][0]

def test_profit_manager_scan_gate_blocks_missing_stop_loss_intervention():
    from app import _profit_manager_scan_gate

    assert _profit_manager_scan_gate({
        "mode": "DEMO", "status": "PROTECTION_INTERVENTION_REQUIRED",
        "new_entries_allowed": False, "orders_submitted": False,
    }) == "BLOCK"


def test_profit_manager_scan_gate_allows_only_verified_monitor_or_exit_statuses():
    from app import _profit_manager_scan_gate

    assert _profit_manager_scan_gate({"status": "PROFIT_MANAGER_MONITORED"}) == "ALLOW_DEMO"
    assert _profit_manager_scan_gate({
        "status": "PROFIT_EXIT_CONFIRMED",
        "result": {"status": "PROFIT_EXIT_CONFIRMED"},
    }) == "ALLOW_DEMO"
    assert _profit_manager_scan_gate({
        "status": "RISK_EXIT_CONFIRMED",
        "result": {"status": "RISK_EXIT_CONFIRMED"},
    }) == "ALLOW_DEMO"
    assert _profit_manager_scan_gate({
        "status": "PROTECTION_INTERVENTION_REQUIRED",
    }) == "BLOCK"
    assert _profit_manager_scan_gate({"status": "PROFIT_EXIT_HELD"}) == "BLOCK"
    assert _profit_manager_scan_gate({"status": "ERROR"}) == "BLOCK"
    assert _profit_manager_scan_gate(None) == "BLOCK"


def test_research_session_finalizer_records_checkpoint_deltas():
    import inspect
    import app as app_module

    source = inspect.getsource(app_module._run_research_tournament_job)
    assert "checkpoint_delta_json=jsonb_build_object" in source
    assert "history_candles_delta" in source
    assert "bid_ticks_delta" in source
    assert "ask_ticks_delta" in source
    assert "progress_snapshot_json=jsonb_build_object" in source


def test_preintent_event_dedupe_uses_candidate_identity_without_signal_key(monkeypatch):
    from contextlib import nullcontext
    import app as app_module

    recorded = []
    monkeypatch.setattr(app_module, "_connect", lambda: nullcontext(object()))
    monkeypatch.setattr(
        app_module, "record_preintent_decision_event",
        lambda conn, **kwargs: recorded.append(kwargs) or {"event_recorded": True},
    )
    base = {
        "strategy": "alpha",
        "strategy_version": "alpha-v2",
        "side": "BUY",
        "market_regime": "RANGE",
        "m15_timestamp": "2026-12-25T06:00:00Z",
        "entry_price": 1.12345,
    }
    for _ in range(2):
        app_module._record_preintent_block(
            account_id=77, symbol="EURUSD", status="BLOCKED_RISK_PREFLIGHT",
            reason="Risk preflight rejected.", reason_code="RISK_PREFLIGHT_BLOCKED",
            stage="risk_preflight", candidate=base,
        )
    next_candle = {**base, "m15_timestamp": "2026-12-25T06:15:00Z"}
    app_module._record_preintent_block(
        account_id=77, symbol="EURUSD", status="BLOCKED_RISK_PREFLIGHT",
        reason="Risk preflight rejected.", reason_code="RISK_PREFLIGHT_BLOCKED",
        stage="risk_preflight", candidate=next_candle,
    )
    assert recorded[0]["dedupe_key"] == recorded[1]["dedupe_key"]
    assert recorded[0]["dedupe_key"] != recorded[2]["dedupe_key"]
    assert recorded[0]["details"]["strategy_version"] == "alpha-v2"
    assert recorded[0]["details"]["side"] == "BUY"
    assert recorded[0]["details"]["market_regime"] == "RANGE"


def test_credentials_and_broker_preflight_failures_are_recorded_before_intent_reservation():
    import inspect
    import app as app_module

    source = inspect.getsource(app_module.ctrader_execute_demo_candidate)
    reserve_at = source.index("reservation = reserve_order_intent")
    required_codes = (
        "CTRADER_CREDENTIALS_UNAVAILABLE",
        "CTRADER_ACCESS_TOKEN_EXPIRED",
        "CTRADER_CREDENTIALS_INVALID",
        "BROKER_CONTRACT_FETCH_FAILED",
        "EXPECTED_MARGIN_FETCH_FAILED",
    )
    for code in required_codes:
        position = source.index(code)
        assert position < reserve_at
        assert "_record_preintent_block(" in source[max(0, position - 1200):position]
    helper_source = inspect.getsource(app_module._record_preintent_block)
    assert "access_token" not in helper_source


def test_broker_free_margin_must_be_finite_before_margin_selection():
    import inspect
    import app as app_module

    source = inspect.getsource(app_module.ctrader_execute_demo_candidate)
    validation = source.index("not isfinite(free_margin_value) or free_margin_value <= 0")
    selection = source.index("select_margin_compatible_volume")
    assert validation < selection
    assert "free_margin_value = float(\"nan\")" in source
    assert "free_margin=free_margin_value" in source


def test_conditional_strategy_shadow_rejects_insufficient_switching_replay(monkeypatch):
    from contextlib import contextmanager
    from fastapi import HTTPException
    import app as app_module

    statements = []
    job_row = _completed_specialist_job_row(
        [], switching_evidence_status="INSUFFICIENT_PAIRED_OPPORTUNITIES",
    )
    class Result:
        def fetchone(self): return job_row
    class Connection:
        def execute(self, query, params=None):
            statements.append(" ".join(query.split()))
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    with pytest.raises(HTTPException) as error:
        app_module.record_conditional_strategy_shadow_decision(
            payload={
                "research_job_id": "insufficient-replay-job",
                "context": {
                    "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                    "session": "LONDON", "exit_profile": "FIXED_1_5R",
                },
                "config": {
                    "switch_margin_r": 0.0, "minimum_dwell_seconds": 0,
                    "maximum_evidence_age_seconds": 999999999,
                    "maximum_drawdown_r": 999, "confirmation_cycles": 1,
                    "minimum_independent_clusters": 1, "minimum_trades": 1,
                },
            },
            x_start_key="valid",
        )
    assert error.value.status_code == 409
    assert "independent walk-forward switching replay" in error.value.detail
    assert len(statements) == 1
    assert "FOR SHARE" not in statements[0]


def test_conditional_strategy_shadow_rechecks_raw_counts_even_if_report_claims_eligible(monkeypatch):
    from contextlib import contextmanager
    from fastapi import HTTPException
    import app as app_module

    job_row = _completed_specialist_job_row(
        [], switching_evidence_status="ELIGIBLE_FOR_RESEARCH_REVIEW_ONLY",
        paired_count=5, switch_count=5, independent_clusters=5,
        declared_minimums={"independent_replay_clusters": 1,
                           "paired_opportunities": 1, "switch_events": 1},
    )
    class Result:
        def fetchone(self): return job_row
    class Connection:
        def execute(self, query, params=None):
            return Result()
    @contextmanager
    def fake_connect():
        yield Connection()

    monkeypatch.setattr(app_module, "_connect", fake_connect)
    monkeypatch.setattr(app_module, "_require_start_key", lambda key: None)
    monkeypatch.setattr(app_module, "_research_runs_paused", lambda: False)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")

    with pytest.raises(HTTPException) as error:
        app_module.record_conditional_strategy_shadow_decision(
            payload={
                "research_job_id": "spoofed-eligible-replay",
                "context": {
                    "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
                    "session": "LONDON", "exit_profile": "FIXED_1_5R",
                },
                "config": {"switch_margin_r": 0, "minimum_dwell_seconds": 0,
                           "maximum_evidence_age_seconds": 999999,
                           "maximum_drawdown_r": 999, "confirmation_cycles": 1,
                           "minimum_independent_clusters": 1, "minimum_trades": 1},
            },
            x_start_key="valid",
        )
    assert error.value.status_code == 409
