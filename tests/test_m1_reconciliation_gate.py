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



def test_reconciliation_resolves_ledger_account_when_manager_is_disabled(monkeypatch):
    import app as app_module

    calls = []

    class Cursor:
        def fetchall(self):
            return [(49889986,)]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _sql):
            return Cursor()

    monkeypatch.setattr(app_module, "_connect", lambda: Connection())
    monkeypatch.setattr(
        app_module, "_run_periodic_demo_order_reconciliation",
        lambda account_id: calls.append(account_id) or {"status": "COMPLETE", "updated": 4},
    )

    result = _reconcile_before_profit_manager_gate({"status": "DISABLED"})

    assert calls == [49889986]
    assert result == {"status": "COMPLETE", "updated": 4}


def test_reconciliation_skips_when_ledger_contains_multiple_accounts(monkeypatch):
    import app as app_module

    class Cursor:
        def fetchall(self):
            return [(49889986,), (12345678,)]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _sql):
            return Cursor()

    calls = []
    monkeypatch.setattr(app_module, "_connect", lambda: Connection())
    monkeypatch.setattr(
        app_module, "_run_periodic_demo_order_reconciliation",
        lambda account_id: calls.append(account_id) or {"status": "COMPLETE"},
    )

    result = _reconcile_before_profit_manager_gate({"status": "DISABLED"})

    assert calls == []
    assert result["status"] == "SKIPPED"
    assert result["reason"] == "verified_demo_account_id_missing_or_ambiguous"
