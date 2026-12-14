from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

import app


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row):
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, *_args):
        return FakeCursor(self.row)


def test_credentials_status_requires_start_key(monkeypatch):
    monkeypatch.setenv("OAUTH_START_KEY", "expected")
    with pytest.raises(HTTPException) as exc:
        app.ctrader_credentials_status("wrong")
    assert exc.value.status_code == 401


def test_credentials_status_reports_health_without_exposing_tokens(monkeypatch):
    key = Fernet.generate_key().decode()
    cipher = Fernet(key)
    access = "private-access-token"
    refresh = "private-refresh-token"
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    row = (
        cipher.encrypt(access.encode()).decode(),
        cipher.encrypt(refresh.encode()).decode(),
        "Bearer",
        expiry,
        datetime.now(timezone.utc),
    )
    monkeypatch.setenv("OAUTH_START_KEY", "expected")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)
    monkeypatch.setattr(app, "_connect", lambda: FakeConnection(row))

    result = app.ctrader_credentials_status("expected")

    assert result["connected"] is True
    assert result["credentials_stored"] is True
    assert result["encryption_valid"] is True
    assert result["access_token_valid"] is True
    assert result["mode"] == "DEMO"
    assert result["live_trading_enabled"] is False
    assert access not in str(result)
    assert refresh not in str(result)


def test_credentials_status_handles_missing_record(monkeypatch):
    monkeypatch.setenv("OAUTH_START_KEY", "expected")
    monkeypatch.setattr(app, "_connect", lambda: FakeConnection(None))

    result = app.ctrader_credentials_status("expected")

    assert result == {
        "connected": False,
        "credentials_stored": False,
        "mode": "DEMO",
        "live_trading_enabled": False,
    }
