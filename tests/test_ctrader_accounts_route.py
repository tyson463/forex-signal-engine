from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
import pytest
from cryptography.fernet import Fernet

import app


class Cursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class Connection:
    def __init__(self, row):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, *_args):
        return Cursor(self.row)


def test_demo_accounts_requires_start_key(monkeypatch):
    monkeypatch.setenv("OAUTH_START_KEY", "correct")
    with pytest.raises(HTTPException) as exc:
        app.ctrader_demo_accounts("incorrect")
    assert exc.value.status_code == 401


def test_demo_accounts_refuses_missing_oauth_credentials(monkeypatch):
    monkeypatch.setenv("OAUTH_START_KEY", "correct")
    monkeypatch.setattr(app, "_connect", lambda: Connection(None))
    with pytest.raises(HTTPException) as exc:
        app.ctrader_demo_accounts("correct")
    assert exc.value.status_code == 409


def test_demo_accounts_uses_decrypted_token_without_returning_it(monkeypatch):
    key = Fernet.generate_key().decode()
    token = "secret-access-token"
    cipher = Fernet(key)
    row = (
        cipher.encrypt(token.encode()).decode(),
        datetime.now(timezone.utc) + timedelta(hours=1),
    )
    monkeypatch.setenv("OAUTH_START_KEY", "correct")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)
    monkeypatch.setenv("CTRADER_CLIENT_ID", "client-id")
    monkeypatch.setenv("CTRADER_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(app, "_connect", lambda: Connection(row))
    captured = {}

    def fake_discovery(**kwargs):
        captured.update(kwargs)
        return {
            "mode": "DEMO",
            "accounts": [
                {
                    "ctidTraderAccountId": 98765,
                    "isLive": False,
                    "classification_confirmed": True,
                }
            ],
            "account_count": 1,
            "live_trading_enabled": False,
            "orders_submitted": False,
        }

    monkeypatch.setattr(app, "discover_authorized_accounts", fake_discovery)
    result = app.ctrader_demo_accounts("correct")

    assert captured["access_token"] == token
    assert result["accounts"][0]["isLive"] is False
    assert token not in str(result)
    assert result["orders_submitted"] is False


def test_demo_symbols_requires_start_key(monkeypatch):
    monkeypatch.setenv("OAUTH_START_KEY", "correct")
    with pytest.raises(HTTPException) as exc:
        app.ctrader_demo_symbols(49889986, "incorrect")
    assert exc.value.status_code == 401


def test_demo_symbols_refuses_missing_oauth_credentials(monkeypatch):
    monkeypatch.setenv("OAUTH_START_KEY", "correct")
    monkeypatch.setattr(app, "_connect", lambda: Connection(None))
    with pytest.raises(HTTPException) as exc:
        app.ctrader_demo_symbols(49889986, "correct")
    assert exc.value.status_code == 409


def test_demo_symbols_uses_decrypted_token_and_never_returns_it(monkeypatch):
    key = Fernet.generate_key().decode()
    token = "secret-access-token"
    cipher = Fernet(key)
    row = (
        cipher.encrypt(token.encode()).decode(),
        datetime.now(timezone.utc) + timedelta(hours=1),
    )
    monkeypatch.setenv("OAUTH_START_KEY", "correct")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)
    monkeypatch.setenv("CTRADER_CLIENT_ID", "client-id")
    monkeypatch.setenv("CTRADER_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(app, "_connect", lambda: Connection(row))
    captured = {}

    def fake_symbols(**kwargs):
        captured.update(kwargs)
        return {
            "mode": "DEMO", "account_id": 49889986,
            "account_classification_confirmed": True,
            "read_only": True, "orders_submitted": False,
            "market_prices_available": False,
            "available_symbol_count": 2,
            "major_pairs_found": [{"symbol_id": 1, "symbol_name": "EURUSD"}],
            "major_pairs_found_count": 1,
            "major_pairs_missing": ["GBPUSD"],
        }

    monkeypatch.setattr(app, "fetch_demo_symbols", fake_symbols)
    result = app.ctrader_demo_symbols(49889986, "correct")

    assert captured["access_token"] == token
    assert captured["account_id"] == 49889986
    assert result["read_only"] is True
    assert result["orders_submitted"] is False
    assert token not in str(result)
