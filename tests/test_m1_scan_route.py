from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app import _run_m1_shadow_scan_background, ctrader_m1_shadow_scan


def test_m1_scan_endpoint_dispatches_detached_daemon_thread(monkeypatch):
    monkeypatch.setattr("app._require_start_key", lambda value: None)

    with patch("app.threading.Thread") as thread_factory:
        thread = thread_factory.return_value
        response = ctrader_m1_shadow_scan("test-start-key")

    thread_factory.assert_called_once_with(
        target=_run_m1_shadow_scan_background,
        args=("test-start-key",),
        name="m1-shadow-scan",
        daemon=True,
    )
    thread.start.assert_called_once_with()
    assert response == {
        "mode": "DEMO",
        "status": "M1_SCAN_ACCEPTED",
        "accepted": True,
        "profit_manager_scheduled": True,
        "live_trading_enabled": False,
    }


def test_m1_scan_endpoint_reports_worker_start_failure(monkeypatch):
    monkeypatch.setattr("app._require_start_key", lambda value: None)

    with patch("app.threading.Thread") as thread_factory:
        thread_factory.return_value.start.side_effect = RuntimeError("thread unavailable")
        with pytest.raises(HTTPException) as exc:
            ctrader_m1_shadow_scan("test-start-key")

    assert exc.value.status_code == 503


def test_m1_scan_endpoint_still_requires_start_key(monkeypatch):
    monkeypatch.setattr(
        "app._require_start_key",
        lambda value: (_ for _ in ()).throw(HTTPException(status_code=401)),
    )

    with patch("app.threading.Thread") as thread_factory:
        with pytest.raises(HTTPException) as exc:
            ctrader_m1_shadow_scan("bad-key")

    assert exc.value.status_code == 401
    thread_factory.assert_not_called()
