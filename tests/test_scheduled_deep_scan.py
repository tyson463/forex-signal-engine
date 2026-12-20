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
