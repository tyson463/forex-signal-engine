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
