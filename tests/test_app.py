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


def test_profit_exit_retry_requires_proven_not_sent_result():
    from app import _profit_exit_intent_retryable

    assert _profit_exit_intent_retryable(
        "NOT_SENT", {"status": "NOT_SENT", "orders_submitted": False}
    )
    assert not _profit_exit_intent_retryable(
        "UNKNOWN", {"status": "UNKNOWN", "orders_submitted": None}
    )
    assert not _profit_exit_intent_retryable(
        "NOT_SENT", {"status": "NOT_SENT", "orders_submitted": True}
    )
    assert not _profit_exit_intent_retryable(
        "NOT_SENT", {"status": "UNKNOWN", "orders_submitted": False}
    )


def test_profit_exit_retry_sql_only_reclaims_proven_not_sent_intents():
    import inspect
    import app as app_module

    source = inspect.getsource(app_module.ctrader_autonomous_demo_tick)
    assert "state = 'NOT_SENT'" in source
    assert "result->>'status' = 'NOT_SENT'" in source
    assert "result->>'orders_submitted' = 'false'" in source
    assert "previous_close_proven_not_sent" in source


def test_daily_risk_routes_use_nairobi_midnight_window():
    import inspect
    import app as app_module

    daily_loss_source = inspect.getsource(app_module.ctrader_demo_daily_loss)
    candidate_source = inspect.getsource(app_module.ctrader_demo_candidate)

    assert "nairobi_daily_history_window(now)" in daily_loss_source
    assert "nairobi_daily_history_window(now)" in candidate_source
    assert "now.replace(hour=0, minute=0, second=0, microsecond=0)" not in daily_loss_source
    assert "now.replace(hour=0, minute=0, second=0, microsecond=0)" not in candidate_source
