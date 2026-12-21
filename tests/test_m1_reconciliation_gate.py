from app import _reconcile_before_profit_manager_gate


def test_reconciliation_runs_even_when_profit_manager_blocks_entries(monkeypatch):
    calls = []

    def reconcile(account_id):
        calls.append(account_id)
        return {"status": "COMPLETE", "checked": 2, "updated": 1}

    monkeypatch.setattr("app._run_periodic_demo_order_reconciliation", reconcile)
    result = _reconcile_before_profit_manager_gate({
        "status": "PROFIT_EXIT_HELD",
        "account_id": 49889986,
    })

    assert calls == [49889986]
    assert result == {"status": "COMPLETE", "checked": 2, "updated": 1}


def test_reconciliation_failure_is_logged_and_does_not_crash_scan(monkeypatch):
    def fail(_account_id):
        raise RuntimeError("broker history unavailable")

    monkeypatch.setattr("app._run_periodic_demo_order_reconciliation", fail)
    result = _reconcile_before_profit_manager_gate({
        "status": "PROFIT_MANAGER_MONITORED",
        "account_id": 49889986,
    })

    assert result["status"] == "ERROR"
    assert result["updated"] == 0
