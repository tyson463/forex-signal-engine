from profit_exit_manager import (
    ENGINE_POSITION_LABEL,
    choose_weaker_position,
    managed_position_snapshot,
)


def test_profit_manager_receives_only_exact_engine_owned_positions():
    snapshot = {
        "mode": "DEMO",
        "open_positions": [
            {"position_id": 1, "label": ENGINE_POSITION_LABEL, "net_unrealized_pnl": 2.5},
            {"position_id": 2, "label": "manual-trade", "net_unrealized_pnl": 90.0},
            {"position_id": 3, "net_unrealized_pnl": -20.0},
        ],
        "open_positions_count": 3,
        "net_unrealized_pnl": 72.5,
    }

    managed = managed_position_snapshot(snapshot)

    assert managed["open_positions_count"] == 1
    assert [row["position_id"] for row in managed["open_positions"]] == [1]
    assert managed["net_unrealized_pnl"] == 2.5
    assert snapshot["open_positions_count"] == 3


def test_manual_positions_alone_never_trigger_engine_exit():
    snapshot = {
        "mode": "DEMO",
        "open_positions": [
            {"position_id": 2, "label": "manual-trade", "net_unrealized_pnl": -100.0},
        ],
        "open_positions_count": 1,
        "net_unrealized_pnl": -100.0,
    }

    managed = managed_position_snapshot(snapshot)
    decision = choose_weaker_position(managed, {}, 1_800_000_000_000)

    assert managed["open_positions"] == []
    assert managed["open_positions_count"] == 0
    assert decision["action"] == "HOLD"
