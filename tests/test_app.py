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
            if normalized.startswith("SELECT COUNT(*) FROM research_supervised_samples"):
                return self._result((2,))
            if normalized.startswith("SELECT sample_index"):
                return self._result(((
                    0, "EURUSD", "trend_pullback", "TREND", "BUY",
                    100, 200, "block-1", {"rsi14": 52.0}, 1, 3.0, 0.5, 1.0,
                ),))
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


def test_research_sample_inspection_rejects_unbounded_page_size():
    import pytest
    from fastapi import HTTPException
    from app import get_research_tournament_samples

    with pytest.raises(HTTPException):
        get_research_tournament_samples(
            "job-123", limit=501, offset=0, x_start_key="unused",
        )
