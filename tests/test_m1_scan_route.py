from types import SimpleNamespace
from unittest.mock import patch

from app import ctrader_m1_shadow_scan, _run_m1_shadow_scan_background


def test_m1_scan_endpoint_dispatches_detached_daemon_thread(monkeypatch):
    monkeypatch.setattr("app._require_start_key", lambda value: None)
    monkeypatch.setattr("app._M1_BACKGROUND_LOCK", SimpleNamespace(locked=lambda: False))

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
        "live_trading_enabled": False,
    }


def test_m1_scan_endpoint_does_not_start_overlapping_worker(monkeypatch):
    monkeypatch.setattr("app._require_start_key", lambda value: None)
    monkeypatch.setattr("app._M1_BACKGROUND_LOCK", SimpleNamespace(locked=lambda: True))

    with patch("app.threading.Thread") as thread_factory:
        response = ctrader_m1_shadow_scan("test-start-key")

    thread_factory.assert_not_called()
    assert response["status"] == "M1_SCAN_ALREADY_RUNNING"
    assert response["accepted"] is False
