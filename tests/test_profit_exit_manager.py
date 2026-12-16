from profit_exit_manager import choose_weaker_position


def snapshot(combined=8.0):
    return {
        "mode": "DEMO", "open_positions_count": 2,
        "net_unrealized_pnl": combined,
        "open_positions": [
            {"position_id": 11, "net_unrealized_pnl": 4.0, "open_timestamp_ms": 1_000},
            {"position_id": 22, "net_unrealized_pnl": 4.0, "open_timestamp_ms": 2_000},
        ],
    }


def history():
    return {
        11: [(100_000, 3.0), (220_000, 3.2)],
        22: [(100_000, 2.0), (220_000, 3.0)],
    }


def test_combined_profit_below_zone_holds():
    assert choose_weaker_position(snapshot(6.99), history(), 230_000)["action"] == "HOLD"


def test_combined_profit_in_zone_closes_weaker_momentum_only():
    result = choose_weaker_position(snapshot(), history(), 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["keep_position_id"] == 22


def test_missing_history_holds():
    assert choose_weaker_position(snapshot(), {}, 230_000)["action"] == "HOLD"


def test_stale_history_holds():
    assert choose_weaker_position(snapshot(), history(), 500_000)["action"] == "HOLD"


def test_more_than_two_positions_holds():
    data = snapshot()
    data["open_positions_count"] = 1
    assert choose_weaker_position(data, history(), 230_000)["action"] == "HOLD"


def test_no_clear_momentum_winner_holds():
    samples = {
        11: [(100_000, 3.0), (220_000, 3.2)],
        22: [(100_000, 2.0), (220_000, 2.2)],
    }
    assert choose_weaker_position(snapshot(), samples, 230_000)["action"] == "HOLD"
