from app import app, _profit_manager_scan_gate
from config import EXECUTION_SYMBOLS, GOLD_SYMBOL


def test_scheduled_deep_scan_route_is_registered():
    paths = {route.path for route in app.routes}
    assert "/ctrader/scheduled-deep-scan" in paths


def test_execution_universe_contains_all_approved_majors_but_not_gold():
    assert len(EXECUTION_SYMBOLS) == 7
    assert GOLD_SYMBOL not in EXECUTION_SYMBOLS



def test_m1_worker_scan_requires_profit_manager_before_demo_entries():
    assert _profit_manager_scan_gate({"status": "PROFIT_MANAGER_MONITORED"}) == "ALLOW_DEMO"


def test_confirmed_profit_exit_allows_replacement_scan():
    result = {
        "status": "PROFIT_EXIT_CONFIRMED",
        "result": {"status": "PROFIT_EXIT_CONFIRMED", "orders_submitted": True},
    }
    assert _profit_manager_scan_gate(result) == "ALLOW_DEMO"


def test_confirmed_single_position_risk_exit_allows_replacement_scan():
    result = {
        "status": "RISK_EXIT_CONFIRMED",
        "result": {"status": "RISK_EXIT_CONFIRMED", "orders_submitted": True},
    }
    assert _profit_manager_scan_gate(result) == "ALLOW_DEMO"


def test_disabled_profit_manager_forces_research_only_scan():
    assert _profit_manager_scan_gate({"status": "DISABLED"}) == "RESEARCH_ONLY"


def test_unconfirmed_profit_exit_blocks_new_entry_scan():
    assert _profit_manager_scan_gate({"status": "PROFIT_EXIT_HELD"}) == "BLOCK"
    assert _profit_manager_scan_gate({"status": "PROFIT_EXIT_ALREADY_ATTEMPTED"}) == "BLOCK"
    assert _profit_manager_scan_gate({"status": "UNKNOWN"}) == "BLOCK"


def test_unverified_exit_confirmation_does_not_allow_new_entry_scan():
    result = {
        "status": "PROFIT_EXIT_CONFIRMED",
        "result": {"status": "UNKNOWN", "orders_submitted": True},
    }
    assert _profit_manager_scan_gate(result) == "BLOCK"


def test_m1_trigger_acknowledges_before_background_scan(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "_require_start_key", lambda value: None)
    executed_sql = []
    class Cursor:
        def fetchone(self):
            return (73,)
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def execute(self, sql, params=None):
            executed_sql.append(sql)
            return Cursor()
    monkeypatch.setattr(app_module, "_connect", lambda: Connection())
    captured = {}

    class FakeThread:
        def __init__(self, *, target, args, name, daemon):
            captured.update(target=target, args=args, name=name, daemon=daemon)

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(app_module.threading, "Thread", FakeThread)
    response = app_module.ctrader_m1_shadow_scan("test-key")

    assert response["status"] == "M1_SCAN_ACCEPTED"
    assert response["accepted"] is True
    assert response["request_id"] == 73
    assert response["coalesced"] is False
    assert "pg_advisory_xact_lock" in executed_sql[0]
    assert "INSERT INTO m1_scan_requests" in executed_sql[1]
    assert captured == {
        "target": app_module._run_m1_shadow_scan_background,
        "args": ("test-key",),
        "name": "m1-shadow-scan",
        "daemon": True,
        "started": True,
    }



def test_mtf_fallback_requires_empty_m1_and_healthy_profit_manager(monkeypatch):
    import app as app_module

    monkeypatch.setenv("ENABLE_MTF_DEMO_FALLBACK", "true")
    assert app_module._should_run_mtf_demo_fallback(
        {"signals": 0}, "ALLOW_DEMO", 0, enabled=True,
    ) is True
    assert app_module._should_run_mtf_demo_fallback(
        {"signals": 1}, "ALLOW_DEMO", 0, enabled=True,
    ) is False
    assert app_module._should_run_mtf_demo_fallback(
        {"signals": 0}, "BLOCK", 0, enabled=True,
    ) is False
    # Unresolved submissions are isolated by symbol in the executor; they
    # must not suppress a fallback candidate on a different pair.
    assert app_module._should_run_mtf_demo_fallback(
        {"signals": 0}, "ALLOW_DEMO", 1, enabled=True,
    ) is True
    assert app_module._should_run_mtf_demo_fallback(
        {"signals": 0}, "ALLOW_DEMO", 0, enabled=False,
    ) is False

def test_scheduled_m1_scan_arms_guarded_demo_execution(monkeypatch):
    import app as app_module

    captured = {}

    def fake_scan(key, period, *, force_research_only):
        captured.update(key=key, period=period, force_research_only=force_research_only)
        return {"signals": 0, "execution_enabled": not force_research_only}

    monkeypatch.setattr(app_module, "_run_ctrader_candle_shadow_scan", fake_scan)
    result = app_module._run_scheduled_m1_demo_scan("test-key")

    assert captured == {
        "key": "test-key", "period": "M1", "force_research_only": False,
    }
    assert result["execution_enabled"] is True
