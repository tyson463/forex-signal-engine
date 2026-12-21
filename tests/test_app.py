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
