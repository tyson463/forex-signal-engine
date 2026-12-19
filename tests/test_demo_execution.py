from datetime import datetime, timezone

import pytest

from demo_execution import (
    DemoExecutionError, _preflight, execute_reserved_demo_market_order,
    close_demo_position_for_profit_on_session,
)


def fixtures():
    candidate = {
        "mode": "DEMO", "candidate": True, "orders_submitted": False,
        "volume_protocol_units": 10000, "estimated_stop_loss": 5,
        "risk_budget": 50, "risk_pct": 0.5, "quote_age_seconds": 1,
        "symbol_id": 1, "digits": 5, "pip_position": 4, "signal_key": "signal", "client_order_id": "FSE-signal",
        "side": "BUY", "entry_price": 1.1, "stop_loss": 1.095,
        "take_profit": 1.11,
    }
    account = {
        "mode": "DEMO", "account_id": 99, "balance_version": 7,
        "account_classification_confirmed": True,
        "trading_permission_confirmed": True,
        "token_trade_permission_confirmed": True,
        "is_limited_risk": False, "swap_free": False,
        "daily_loss_status": "VERIFIED", "risk_ready": True,
        "daily_loss_pct": 0.1, "open_positions_count": 0,
        "open_positions": [],
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
    }
    return candidate, account


def test_execution_gate_is_disabled_by_default(monkeypatch):
    candidate, account = fixtures()
    monkeypatch.delenv("DEMO_AUTONOMOUS_TRADING_ENABLED", raising=False)
    with pytest.raises(DemoExecutionError, match="disabled"):
        _preflight(candidate=candidate, account_state=account, account_id=99)


def test_execution_gate_requires_both_broker_and_token_trade_permission(monkeypatch):
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    candidate, account = fixtures()
    account["token_trade_permission_confirmed"] = False
    with pytest.raises(DemoExecutionError, match="token trade scope"):
        _preflight(candidate=candidate, account_state=account, account_id=99)
    candidate, account = fixtures()
    account["trading_permission_confirmed"] = False
    with pytest.raises(DemoExecutionError, match="Broker account trade permission"):
        _preflight(candidate=candidate, account_state=account, account_id=99)


def test_execution_gate_requires_fresh_verified_daily_risk(monkeypatch):
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    candidate, account = fixtures()
    account["daily_loss_status"] = "NOT_ESTABLISHED"
    with pytest.raises(DemoExecutionError, match="Daily-loss"):
        _preflight(candidate=candidate, account_state=account, account_id=99)
    candidate, account = fixtures()
    account["as_of_utc"] = "2020-01-01T00:00:00+00:00"
    with pytest.raises(DemoExecutionError, match="stale"):
        _preflight(candidate=candidate, account_state=account, account_id=99)


def test_execution_gate_rejects_live_flag_and_duplicate_positions(monkeypatch):
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    monkeypatch.setenv("MODE", "LIVE")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    candidate, account = fixtures()
    with pytest.raises(DemoExecutionError, match="DEMO"):
        _preflight(candidate=candidate, account_state=account, account_id=99)
    monkeypatch.setenv("MODE", "DEMO")
    for live_value in ("true", "1", "yes", "on", "enabled"):
        monkeypatch.setenv("LIVE_TRADING_ENABLED", live_value)
        with pytest.raises(DemoExecutionError, match="Live mode is disabled"):
            _preflight(candidate=candidate, account_state=account, account_id=99)
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    candidate, account = fixtures()
    account["open_positions"] = [{"symbol_id": 1}]
    with pytest.raises(DemoExecutionError, match="open position"):
        _preflight(candidate=candidate, account_state=account, account_id=99)


def test_execution_function_does_not_connect_when_autonomy_switch_is_off(monkeypatch):
    candidate, account = fixtures()
    monkeypatch.delenv("DEMO_AUTONOMOUS_TRADING_ENABLED", raising=False)
    with pytest.raises(DemoExecutionError, match="disabled"):
        execute_reserved_demo_market_order(
            client_id="", client_secret="", access_token="",
            account_id=99, candidate=candidate, account_state=account,
            intent_state="SENT",
        )


def test_execution_gate_rejects_limited_risk_and_swap_free_accounts(monkeypatch):
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    candidate, account = fixtures()
    account["is_limited_risk"] = True
    with pytest.raises(DemoExecutionError, match="Limited-risk or swap-free"):
        _preflight(candidate=candidate, account_state=account, account_id=99)
    candidate, account = fixtures()
    account["swap_free"] = True
    with pytest.raises(DemoExecutionError, match="Limited-risk or swap-free"):
        _preflight(candidate=candidate, account_state=account, account_id=99)



def test_persistent_profit_close_reconciles_target_on_same_demo_session(monkeypatch):
    from concurrent.futures import Future

    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")

    class Event:
        ctidTraderAccountId = 99

    class Session:
        def __init__(self):
            self.submitted = []

        def submit_demo_execution_request(self, **kwargs):
            self.submitted.append(kwargs)
            future = Future()
            future.set_result(Event())
            return future

        def account_state_snapshot(self, *, account_id):
            assert account_id == 99
            return {
                "mode": "DEMO",
                "account_id": 99,
                "account_classification_confirmed": True,
                "open_positions": [],
            }

    session = Session()
    result = close_demo_position_for_profit_on_session(
        session=session,
        account_id=99,
        target_position_id=7001,
        target_volume=10000,
        intent_state="SENT",
    )
    assert result["status"] == "RISK_EXIT_CONFIRMED"
    assert result["closed_position_id"] == 7001
    assert result["orders_submitted"] is True
    assert len(session.submitted) == 1
    assert session.submitted[0]["intent_state"] == "SENT"


def test_persistent_profit_close_verifies_retained_position_protection(monkeypatch):
    from concurrent.futures import Future

    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")

    class Event:
        ctidTraderAccountId = 99

    class Session:
        def submit_demo_execution_request(self, **kwargs):
            future = Future()
            future.set_result(Event())
            return future

        def account_state_snapshot(self, *, account_id):
            return {
                "mode": "DEMO",
                "account_id": 99,
                "account_classification_confirmed": True,
                "open_positions": [{
                    "position_id": 7002,
                    "stop_loss": 1.09,
                    "take_profit": 1.12,
                }],
            }

    result = close_demo_position_for_profit_on_session(
        session=Session(),
        account_id=99,
        target_position_id=7001,
        target_volume=10000,
        keep_position_id=7002,
        expected_stop_loss=1.09,
        expected_take_profit=1.12,
    )
    assert result["status"] == "PROFIT_EXIT_CONFIRMED"
    assert result["retained_position_id"] == 7002


def test_persistent_profit_close_never_retries_ambiguous_outcome(monkeypatch):
    from concurrent.futures import Future

    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")

    class Session:
        def submit_demo_execution_request(self, **kwargs):
            future = Future()
            future.set_exception(RuntimeError("order event ambiguous"))
            return future

    result = close_demo_position_for_profit_on_session(
        session=Session(),
        account_id=99,
        target_position_id=7001,
        target_volume=10000,
    )
    assert result["status"] == "UNKNOWN"
    assert result["orders_submitted"] is True
    assert result["retry_allowed"] is False
