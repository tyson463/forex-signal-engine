from cryptography.fernet import Fernet

from app import _cipher, _state_hash, health


def test_health_is_demo_only():
    assert health() == {
        "status": "ok",
        "mode": "DEMO",
        "live_trading_enabled": False,
        "m1_intrabar_stream": {
            "state": "disabled",
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
        },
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


def test_spot_price_endpoint_uses_persistent_stream_without_opening_second_connection(monkeypatch):
    import app as app_module

    class FakePersistentSession:
        def spot_snapshot(self, *, account_id, symbols):
            return {
                "mode": "DEMO",
                "account_id": account_id,
                "symbols": list(symbols),
                "source": "persistent",
                "orders_submitted": False,
            }

    monkeypatch.setenv("OAUTH_START_KEY", "test-start-key")
    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", FakePersistentSession())
    monkeypatch.setattr(
        app_module, "fetch_demo_spot_prices",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("second connection opened")),
    )

    result = app_module.ctrader_demo_spot_prices(
        account_id=123, symbol="EURUSD", x_start_key="test-start-key"
    )
    assert result["source"] == "persistent"
    assert result["symbols"] == ["EURUSD"]
    assert result["orders_submitted"] is False


def test_account_symbol_and_spot_reads_reuse_persistent_demo_session(monkeypatch):
    import app as app_module

    class FakePersistentSession:
        def accounts_snapshot(self):
            return {"source": "persistent", "accounts": [{"isLive": False}]}

        def symbols_snapshot(self, *, account_id):
            return {"source": "persistent", "account_id": account_id}

        def spot_snapshot(self, *, account_id, symbols):
            return {"source": "persistent", "account_id": account_id, "symbols": list(symbols)}

    monkeypatch.setenv("OAUTH_START_KEY", "test-start-key")
    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", FakePersistentSession())
    for name in ("discover_authorized_accounts", "fetch_demo_symbols", "fetch_demo_spot_prices"):
        monkeypatch.setattr(
            app_module, name,
            lambda **_kwargs: (_ for _ in ()).throw(AssertionError("competing cTrader connection opened")),
        )

    accounts = app_module.ctrader_demo_accounts(x_start_key="test-start-key")
    symbols = app_module.ctrader_demo_symbols(account_id=123, x_start_key="test-start-key")
    prices = app_module.ctrader_demo_spot_prices(
        account_id=123, symbol="EURUSD", x_start_key="test-start-key"
    )
    assert accounts["source"] == symbols["source"] == prices["source"] == "persistent"
    assert symbols["account_id"] == prices["account_id"] == 123
    assert prices["symbols"] == ["EURUSD"]



def test_historical_endpoint_uses_persistent_session_without_opening_second_connection(monkeypatch):
    import app as app_module

    class PersistentSession:
        def historical_candles(self, **kwargs):
            return {"source": "persistent_demo_session", **kwargs}

    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", PersistentSession())
    monkeypatch.setattr(app_module, "_require_start_key", lambda _value: None)

    result = app_module.ctrader_demo_historical_candles(
        account_id=123,
        symbol="EURUSD",
        timeframe="H1",
        count=200,
        x_start_key="test",
    )

    assert result == {
        "source": "persistent_demo_session",
        "account_id": 123,
        "symbol": "EURUSD",
        "period": "H1",
        "count": 200,
    }



def test_account_state_endpoint_uses_persistent_demo_socket(monkeypatch):
    import app as app_module

    class PersistentSession:
        def account_state_snapshot(self, **kwargs):
            return {
                "mode": "DEMO",
                "source": "persistent_demo_session",
                **kwargs,
            }

    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", PersistentSession())
    monkeypatch.setattr(app_module, "_require_start_key", lambda _value: None)
    result = app_module.ctrader_demo_account_state(
        account_id=123,
        x_start_key="test",
    )
    assert result == {
        "mode": "DEMO",
        "source": "persistent_demo_session",
        "account_id": 123,
    }



def test_conversion_quote_endpoint_uses_persistent_demo_session(monkeypatch):
    import app as app_module

    class PersistentSession:
        def account_state_snapshot(self, **kwargs):
            return {
                "mode": "DEMO",
                "account_classification_confirmed": True,
                "deposit_asset_id": 20,
                **kwargs,
            }

        def conversion_quotes(self, **kwargs):
            return {"source": "persistent_demo_session", **kwargs}

    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", PersistentSession())
    monkeypatch.setattr(app_module, "_require_start_key", lambda _value: None)
    result = app_module.ctrader_demo_conversion_quotes(
        account_id=123,
        source_asset_id=10,
        x_start_key="test",
    )
    assert result == {
        "source": "persistent_demo_session",
        "account_id": 123,
        "source_asset_id": 10,
        "deposit_asset_id": 20,
    }


def test_daily_loss_route_uses_persistent_session_for_account_and_history(monkeypatch):
    import app as app_module

    class PersistentSession:
        def __init__(self):
            self.account_calls = 0
            self.history_calls = 0

        def account_state_snapshot(self, *, account_id):
            self.account_calls += 1
            return {
                "mode": "DEMO",
                "account_id": account_id,
                "account_classification_confirmed": True,
                "balance_version": 7,
                "balance": 100.0,
                "equity": 100.0,
                "net_unrealized_pnl": 0.0,
                "money_digits": 2,
                "manager_bonus": 0.0,
                "ib_bonus": 0.0,
                "non_withdrawable_bonus": 0.0,
                "deposit_asset_code": "USD",
                "source": "persistent_demo_session",
            }

        def daily_history(self, *, account_id, from_timestamp, to_timestamp):
            self.history_calls += 1
            return {
                "deals": object(),
                "cashflows": object(),
                "permission_scope": 1,
                "trade_permission_confirmed": True,
                "account_id": account_id,
            }

    session = PersistentSession()
    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", session)
    monkeypatch.setattr(app_module, "_require_start_key", lambda _value: None)
    monkeypatch.setattr(
        app_module, "summarise_daily_loss",
        lambda **_kwargs: {
            "daily_loss_pct": 0.0,
            "daily_pnl": 0.0,
            "daily_loss_status": "VERIFIED",
            "risk_ready": True,
        },
    )
    monkeypatch.setattr(
        app_module, "evaluate_daily_profit_objective",
        lambda **_kwargs: {"status": "VERIFIED"},
    )
    monkeypatch.setattr(
        app_module, "fetch_demo_daily_history",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("second connection opened")),
    )
    monkeypatch.setattr(
        app_module, "fetch_demo_account_state",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("second connection opened")),
    )

    result = app_module.ctrader_demo_daily_loss(account_id=123, x_start_key="test")
    assert session.account_calls == 2
    assert session.history_calls == 1
    assert result["mode"] == "DEMO"
    assert result["daily_loss_status"] == "VERIFIED"
    assert result["token_trade_permission_confirmed"] is True



def test_contract_endpoint_uses_persistent_metadata_cache(monkeypatch):
    import app as app_module

    class PersistentSession:
        def contract_snapshot(self, **kwargs):
            return {
                "source": "persistent_demo_session",
                "read_only": True,
                **kwargs,
            }

    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", PersistentSession())
    monkeypatch.setattr(app_module, "_require_start_key", lambda _value: None)
    result = app_module.ctrader_demo_contract(
        account_id=123,
        symbol="EURUSD",
        x_start_key="test",
    )
    assert result == {
        "source": "persistent_demo_session",
        "read_only": True,
        "account_id": 123,
        "symbol": "EURUSD",
    }


def test_persistent_m1_stream_is_disabled_without_explicit_env_flag(monkeypatch):
    import app as app_module

    monkeypatch.delenv("CTRADER_M1_STREAM_ENABLED", raising=False)
    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", None)
    monkeypatch.setattr(
        app_module, "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("disabled stream must not read credentials")),
    )
    app_module._start_persistent_m1_stream_if_enabled()
    assert app_module._PERSISTENT_M1_SESSION is None


def test_persistent_m1_stream_refuses_non_demo_or_live_enabled_configuration(monkeypatch):
    import app as app_module

    monkeypatch.setenv("CTRADER_M1_STREAM_ENABLED", "true")
    monkeypatch.setenv("MODE", "LIVE")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", None)
    monkeypatch.setattr(
        app_module, "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("unsafe mode must be rejected before DB access")),
    )
    app_module._start_persistent_m1_stream_if_enabled()
    assert app_module._PERSISTENT_M1_SESSION is None



def test_persistent_demo_intent_verifier_binds_profit_close_to_exact_volume(monkeypatch):
    import app as app_module
    from contextlib import nullcontext
    from types import SimpleNamespace

    class Cursor:
        def fetchone(self):
            return ("SENT", 10000)

    class Connection:
        def execute(self, query, params):
            assert "profit_exit_intents" in query
            assert params == (123, 7001)
            return Cursor()

    monkeypatch.setattr(app_module, "_connect", lambda: nullcontext(Connection()))
    matching = SimpleNamespace(positionId=7001, volume=10000)
    mismatched = SimpleNamespace(positionId=7001, volume=9999)
    assert app_module._verify_persistent_demo_intent(123, matching) is True
    assert app_module._verify_persistent_demo_intent(123, mismatched) is False


def test_persistent_demo_intent_verifier_rejects_missing_or_wrong_state(monkeypatch):
    import app as app_module
    from contextlib import nullcontext
    from types import SimpleNamespace

    class Cursor:
        def fetchone(self):
            return ("UNKNOWN", 10000)

    class Connection:
        def execute(self, _query, _params):
            return Cursor()

    monkeypatch.setattr(app_module, "_connect", lambda: nullcontext(Connection()))
    request = SimpleNamespace(positionId=7001, volume=10000)
    assert app_module._verify_persistent_demo_intent(123, request) is False
    assert app_module._verify_persistent_demo_intent(True, request) is False



def test_persistent_demo_intent_verifier_checks_exact_order_fingerprint(monkeypatch):
    import app as app_module
    from contextlib import nullcontext
    from types import SimpleNamespace

    request = SimpleNamespace(
        clientOrderId="FSE-test-order",
        tradeSide=1,
        symbolId=1,
        volume=1000,
        relativeStopLoss=100,
        relativeTakeProfit=200,
    )
    fingerprint = app_module.order_fingerprint(
        account_id=123,
        symbol_id=1,
        side="BUY",
        volume=1000,
        relative_stop_loss=100,
        relative_take_profit=200,
        client_order_id="FSE-test-order",
    )

    class Cursor:
        def fetchone(self):
            return ("SENT", fingerprint)

    class Connection:
        def execute(self, query, params):
            assert "demo_order_intents" in query
            assert params == (123, "FSE-test-order")
            return Cursor()

    monkeypatch.setattr(app_module, "_connect", lambda: nullcontext(Connection()))
    assert app_module._verify_persistent_demo_intent(123, request) is True
    request.volume = 2000
    assert app_module._verify_persistent_demo_intent(123, request) is False


def test_persistent_m1_stream_refuses_when_live_trading_flag_is_not_explicitly_false(monkeypatch):
    import app as app_module

    monkeypatch.setenv("CTRADER_M1_STREAM_ENABLED", "true")
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", None)
    monkeypatch.setattr(
        app_module, "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("live-enabled mode must be rejected before DB access")),
    )
    for live_value in ("true", "1", "yes", "on", "enabled"):
        monkeypatch.setenv("LIVE_TRADING_ENABLED", live_value)
        app_module._start_persistent_m1_stream_if_enabled()
        assert app_module._PERSISTENT_M1_SESSION is None



def test_m1_shadow_performance_endpoint_is_demo_research_only(monkeypatch):
    import app as app_module
    from contextlib import nullcontext

    class Cursor:
        def fetchall(self):
            return [("SELL", 3, 4, 8.0, 2.0, 4.5, 0.75)]

    class Connection:
        def execute(self, query, params):
            assert "m1_intrabar_outcomes" in query
            assert params == (123, 14)
            return Cursor()

    class PersistentSession:
        account_id = 123

        @staticmethod
        def health():
            return {"state": "streaming", "mode": "DEMO"}

    monkeypatch.setattr(app_module, "_PERSISTENT_M1_SESSION", PersistentSession())
    monkeypatch.setattr(app_module, "_require_start_key", lambda _value: None)
    monkeypatch.setattr(app_module, "_connect", lambda: nullcontext(Connection()))
    result = app_module.m1_shadow_performance(days=14, x_start_key="test")
    assert result["mode"] == "DEMO"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["samples"][0]["positive_final_move_rate_pct"] == 75.0
