from app import app
from config import EXECUTION_SYMBOLS, GOLD_SYMBOL


def test_scheduled_deep_scan_route_is_registered():
    paths = {route.path for route in app.routes}
    assert "/ctrader/scheduled-deep-scan" in paths


def test_execution_universe_contains_all_approved_majors_but_not_gold():
    assert len(EXECUTION_SYMBOLS) == 7
    assert GOLD_SYMBOL not in EXECUTION_SYMBOLS
