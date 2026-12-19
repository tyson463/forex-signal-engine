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
