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
