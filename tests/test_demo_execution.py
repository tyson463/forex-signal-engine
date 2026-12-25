from datetime import datetime, timezone

import pytest

from demo_execution import (
    DemoExecutionError, DemoExecutionNotSentError, _preflight, execute_reserved_demo_market_order,
    _max_entry_deviation_pips, close_demo_position_for_profit,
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
        "pending_orders_count": 0, "open_positions": [],
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
    }
    return candidate, account


def test_price_drift_limit_scales_with_protected_stop_distance():
    candidate, _ = fixtures()
    assert abs(_max_entry_deviation_pips(candidate, 0.0001) - 12.5) < 1e-9
    candidate["stop_loss"] = 1.09995
    assert _max_entry_deviation_pips(candidate, 0.0001) == 1.0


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
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    candidate, account = fixtures()
    with pytest.raises(DemoExecutionError, match="live-trading"):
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


def test_execution_gate_counts_pending_orders_toward_exposure_limit(monkeypatch):
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    candidate, account = fixtures()
    account["pending_orders_count"] = 1
    from config import DEFAULT_RISK_LIMITS
    account["open_positions_count"] = DEFAULT_RISK_LIMITS.max_open_positions - 1
    with pytest.raises(DemoExecutionError, match="pending orders"):
        _preflight(candidate=candidate, account_state=account, account_id=99)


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



def test_pre_send_validation_failure_is_classified_as_not_sent(monkeypatch):
    candidate, account = fixtures()
    monkeypatch.delenv("DEMO_AUTONOMOUS_TRADING_ENABLED", raising=False)
    with pytest.raises(DemoExecutionNotSentError, match="disabled"):
        execute_reserved_demo_market_order(
            client_id="client", client_secret="secret", access_token="token",
            account_id=99, candidate=candidate, account_state=account,
            intent_state="SENT",
        )


def test_reused_m1_account_context_skips_duplicate_account_discovery(monkeypatch):
    from demo_execution import _resolve_execution_accounts

    accounts = [{"ctidTraderAccountId": 99, "isLive": False, "classification_confirmed": True}]
    monkeypatch.setattr(
        "demo_execution.discover_authorized_accounts",
        lambda **kwargs: pytest.fail("M1 path should reuse its verified account list"),
    )
    monkeypatch.setattr(
        "demo_execution.select_demo_account",
        lambda selected, account_id: (
            selected == accounts and account_id == 99
        ) or pytest.fail("wrong DEMO account selection"),
    )
    result = _resolve_execution_accounts(
        client_id="client", client_secret="secret", access_token="token",
        account_id=99,
        account_state={"token_trade_permission_confirmed": True},
        authorized_accounts=accounts,
        daily_history_snapshot={"trade_permission_confirmed": True},
        timeout=20,
    )
    assert result == accounts


def test_reused_m1_context_requires_fresh_token_trade_scope(monkeypatch):
    from demo_execution import _resolve_execution_accounts

    with pytest.raises(DemoExecutionError, match="token trade scope"):
        _resolve_execution_accounts(
            client_id="client", client_secret="secret", access_token="token",
            account_id=99,
            account_state={"token_trade_permission_confirmed": False},
            authorized_accounts=[{"ctidTraderAccountId": 99}],
            daily_history_snapshot={"trade_permission_confirmed": True},
            timeout=20,
        )
    with pytest.raises(DemoExecutionError, match="daily-history"):
        _resolve_execution_accounts(
            client_id="client", client_secret="secret", access_token="token",
            account_id=99,
            account_state={"token_trade_permission_confirmed": True},
            authorized_accounts=[{"ctidTraderAccountId": 99}],
            daily_history_snapshot={"trade_permission_confirmed": False},
            timeout=20,
        )


def test_protection_repair_prices_use_cTrader_price_units_for_fx_and_jpy():
    from demo_execution import _protection_repair_prices

    assert _protection_repair_prices(
        entry_price=1.10000, side="BUY",
        relative_stop_loss=500, relative_take_profit=1000, digits=5,
    ) == (1.095, 1.11)
    assert _protection_repair_prices(
        entry_price=150.125, side="SELL",
        relative_stop_loss=5000, relative_take_profit=10000, digits=3,
    ) == (150.175, 150.025)


def test_protection_repair_prices_reject_invalid_or_wrong_side_values():
    from demo_execution import DemoExecutionError, _protection_repair_prices

    for values in (
        dict(entry_price=1.1, side="BUY", relative_stop_loss=0, relative_take_profit=1000, digits=5),
        dict(entry_price=1.1, side="HOLD", relative_stop_loss=500, relative_take_profit=1000, digits=5),
        dict(entry_price=1.1, side="BUY", relative_stop_loss=500, relative_take_profit=1000, digits=1),
    ):
        with pytest.raises(DemoExecutionError):
            _protection_repair_prices(**values)


def test_protective_position_close_uses_shared_ctrader_connection_lock():
    # Reconciliation-triggered emergency closes must not race account snapshots,
    # daily-history reads, or other cTrader workflows on the same app instance.
    assert callable(getattr(close_demo_position_for_profit, "__wrapped__", None))