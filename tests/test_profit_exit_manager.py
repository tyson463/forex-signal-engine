from profit_exit_manager import (
    MAX_COMBINED_UNREALIZED_LOSS, PROFIT_EXIT_SAMPLE_RETENTION_MS,
    choose_weaker_position, fresh_exit_still_valid,
)


def snapshot(combined=8.0):
    return {
        "mode": "DEMO", "open_positions_count": 2,
        "net_unrealized_pnl": combined,
        "open_positions": [
            {"position_id": 11, "net_unrealized_pnl": combined / 2, "stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms": 1_000},
            {"position_id": 22, "net_unrealized_pnl": combined / 2, "stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms": 2_000},
        ],
    }


def history():
    return {
        11: [(100_000, 3.0), (220_000, 4.0)],
        22: [(100_000, 2.0), (220_000, 4.0)],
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
        11: [(100_000, 3.0), (220_000, 4.0)],
        22: [(100_000, 2.0), (220_000, 3.0)],
    }
    assert choose_weaker_position(snapshot(), samples, 230_000)["action"] == "HOLD"


def test_higher_profit_but_nonnegative_slower_trade_is_not_closed():
    data = snapshot()
    data["open_positions"][0]["net_unrealized_pnl"] = 5.0
    data["open_positions"][1]["net_unrealized_pnl"] = 3.0
    samples = {
        11: [(100_000, 4.5), (220_000, 5.0)],
        22: [(100_000, 2.0), (220_000, 3.0)],
    }
    result = choose_weaker_position(data, samples, 230_000)
    assert result["action"] == "HOLD"
    assert result["reason"] == "no_clear_weaker_trade_to_rotate"


def test_higher_profit_trade_can_be_closed_if_its_momentum_turns_negative():
    data = snapshot()
    data["open_positions"][0]["net_unrealized_pnl"] = 5.0
    data["open_positions"][1]["net_unrealized_pnl"] = 3.0
    samples = {
        11: [(100_000, 6.0), (220_000, 5.0)],
        22: [(100_000, 2.0), (220_000, 3.0)],
    }
    result = choose_weaker_position(data, samples, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11


def test_profit_above_target_band_is_still_managed_if_tick_skips_band():
    samples = {
        11: [(100_000, 4.0), (220_000, 5.25)],
        22: [(100_000, 2.0), (220_000, 5.25)],
    }
    result = choose_weaker_position(snapshot(10.5), samples, 230_000)
    assert result["action"] == "CLOSE_WEAKER"


def test_early_reversal_protects_profitable_trade_below_combined_target():
    data = snapshot(4.0)
    data["open_positions"][0]["net_unrealized_pnl"] = 1.5
    data["open_positions"][1]["net_unrealized_pnl"] = 2.5
    samples = {
        11: [(100_000, 2.0), (220_000, 1.5)],
        22: [(100_000, 2.0), (220_000, 2.5)],
    }
    result = choose_weaker_position(data, samples, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["keep_position_id"] == 22
    assert result["exit_trigger"] == "SUSTAINED_ADVERSE_MOVEMENT"


def test_sustained_adverse_movement_closes_even_if_trade_is_already_at_a_loss():
    data = snapshot(4.0)
    data["open_positions"][0]["net_unrealized_pnl"] = -0.5
    data["open_positions"][1]["net_unrealized_pnl"] = 4.5
    samples = {
        11: [(100_000, 0.0), (220_000, -0.5)],
        22: [(100_000, 3.5), (220_000, 4.5)],
    }
    result = choose_weaker_position(data, samples, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["exit_trigger"] == "SUSTAINED_ADVERSE_MOVEMENT"


def test_active_losing_trade_is_prioritized_over_fading_profit():
    data = snapshot(1.5)
    data["open_positions"][0]["net_unrealized_pnl"] = -0.5
    data["open_positions"][1]["net_unrealized_pnl"] = 2.0
    samples = {
        11: [(100_000, 0.2), (220_000, -0.5)],
        22: [(100_000, 4.0), (220_000, 2.0)],
    }
    result = choose_weaker_position(data, samples, 230_000, {22: 4.0})
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["keep_position_id"] == 22
    assert result["exit_trigger"] == "SUSTAINED_ADVERSE_MOVEMENT"


def test_adverse_position_can_be_exited_even_if_the_other_position_is_also_falling():
    data = snapshot(4.0)
    data["open_positions"][0]["net_unrealized_pnl"] = 1.5
    data["open_positions"][1]["net_unrealized_pnl"] = 2.5
    samples = {
        11: [(100_000, 2.0), (220_000, 1.5)],
        22: [(100_000, 3.0), (220_000, 2.5)],
    }
    result = choose_weaker_position(data, samples, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["exit_trigger"] == "SUSTAINED_ADVERSE_MOVEMENT"


def test_single_losing_position_exits_on_sustained_adverse_movement():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-0.5,
            "open_positions":[{"position_id":33,"net_unrealized_pnl":-0.5,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {33:[(100000,0.5),(220000,-0.5)]}
    result = choose_weaker_position(data,samples,230000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 33 and result["keep_position_id"] is None
    assert result["exit_trigger"] == "SUSTAINED_ADVERSE_MOVEMENT"


def test_single_position_exits_after_one_hour_without_forward_progress():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":0.1,
            "open_positions":[{"position_id":44,"net_unrealized_pnl":0.1,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {44:[(1000,0.0),(3601000,0.1)]}
    result = choose_weaker_position(data,samples,3602000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 44 and result["keep_position_id"] is None
    assert result["exit_trigger"] == "ONE_HOUR_STAGNATION"


def test_single_position_does_not_exit_just_for_normal_positive_progress():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":1.0,
            "open_positions":[{"position_id":55,"net_unrealized_pnl":1.0,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {55:[(100000,0.5),(220000,1.0)]}
    assert choose_weaker_position(data,samples,230000)["action"] == "HOLD"



def test_persistent_peak_profit_protects_two_dollar_profit():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":1.20,
            "open_positions":[{"position_id":77,"net_unrealized_pnl":1.20,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {77:[(400000,1.20),(520000,1.20)]}
    result = choose_weaker_position(data,samples,530000,{77:2.00})
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 77
    assert result["keep_position_id"] is None
    assert result["exit_trigger"] == "EARLY_PROFIT_PROTECTION"


def test_peak_profit_rule_does_not_close_on_small_pullback():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":1.60,
            "open_positions":[{"position_id":78,"net_unrealized_pnl":1.60,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {78:[(400000,1.60),(520000,1.60)]}
    assert choose_weaker_position(data,samples,530000,{78:2.00})["action"] == "HOLD"



def test_persistent_peak_protects_any_positive_profit_without_two_dollar_threshold():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":0.12,
            "open_positions":[{"position_id":88,"net_unrealized_pnl":0.12,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {88:[(400000,0.12),(520000,0.12)]}
    result = choose_weaker_position(data,samples,530000,{88:0.20})
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 88
    assert result["exit_trigger"] == "EARLY_PROFIT_PROTECTION"


def test_any_profit_peak_is_remembered_but_minor_retracement_is_not_closed():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":0.19,
            "open_positions":[{"position_id":89,"net_unrealized_pnl":0.19,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {89:[(400000,0.19),(520000,0.19)]}
    result = choose_weaker_position(data,samples,530000,{89:0.20})
    assert result["action"] == "HOLD"



def test_losing_position_that_fails_to_recover_after_15_minutes_exits():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-1.2,
            "open_positions":[{"position_id":90,"net_unrealized_pnl":-1.2,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {90:[(1000,-0.8),(901000,-1.2)]}
    result = choose_weaker_position(data,samples,902000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 90
    assert result["exit_trigger"] == "LOSS_NOT_RECOVERING"
    assert round(result["loss_recovery"], 6) == -0.4


def test_losing_position_is_not_closed_by_loss_stagnation_if_it_is_recovering():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-0.8,
            "open_positions":[{"position_id":91,"net_unrealized_pnl":-0.8,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {91:[(1000,-2.0),(901000,-0.8)]}
    result = choose_weaker_position(data,samples,902000)
    assert result["action"] == "HOLD"


def test_loss_stagnation_requires_a_full_history_window():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-1.0,
            "open_positions":[{"position_id":92,"net_unrealized_pnl":-1.0,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {92:[(400000,-0.8),(800000,-1.0)]}
    result = choose_weaker_position(data,samples,801000)
    assert result["action"] == "HOLD"


def test_loss_recovery_threshold_scales_down_for_a_small_account():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-0.78,
            "balance":5.0,
            "open_positions":[{"position_id":93,"net_unrealized_pnl":-0.78,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {93:[(1000,-0.8),(901000,-0.78)]}
    result = choose_weaker_position(data,samples,902000)
    assert result["action"] == "HOLD"


def test_loss_recovery_threshold_remains_bounded_for_larger_account():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-0.78,
            "balance":1000.0,
            "open_positions":[{"position_id":94,"net_unrealized_pnl":-0.78,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    samples = {94:[(1000,-0.8),(901000,-0.78)]}
    result = choose_weaker_position(data,samples,902000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["min_forward_progress"] == 0.5



def test_recent_reversal_is_not_hidden_by_an_old_recovery_baseline():
    data = {
        "mode": "DEMO", "open_positions_count": 1, "net_unrealized_pnl": 0.9,
        "open_positions": [
            {"position_id": 95, "net_unrealized_pnl": 0.9, "stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms": 1_000}
        ],
    }
    # The old baseline makes the whole-window average look positive, but the
    # most recent confirmed 2-minute interval is deteriorating.
    samples = {95: [(1_000, -2.0), (120_000, 1.0), (240_000, 0.9)]}
    result = choose_weaker_position(data, samples, 241_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 95
    assert result["exit_trigger"] == "SUSTAINED_ADVERSE_MOVEMENT"



def test_fresh_exit_recheck_holds_if_adverse_trade_has_recovered_meaningfully():
    decision = {
        "exit_trigger": "SUSTAINED_ADVERSE_MOVEMENT",
        "target_pnl": -1.0,
        "recheck_baseline_pnl": -1.0,
        "min_forward_progress": 0.10,
    }
    assert not fresh_exit_still_valid(
        decision, fresh_target_pnl=-0.8, fresh_combined_pnl=-0.8,
    )


def test_fresh_exit_recheck_allows_adverse_close_if_no_meaningful_recovery():
    decision = {
        "exit_trigger": "SUSTAINED_ADVERSE_MOVEMENT",
        "target_pnl": -1.0,
        "recheck_baseline_pnl": -1.0,
        "min_forward_progress": 0.10,
    }
    assert fresh_exit_still_valid(
        decision, fresh_target_pnl=-1.05, fresh_combined_pnl=-1.05,
    )


def test_fresh_exit_recheck_holds_profit_exit_if_trade_rebounds_above_floor():
    decision = {
        "exit_trigger": "EARLY_PROFIT_PROTECTION",
        "profit_protection_threshold": 1.30,
    }
    assert not fresh_exit_still_valid(
        decision, fresh_target_pnl=1.40, fresh_combined_pnl=1.40,
    )
    assert fresh_exit_still_valid(
        decision, fresh_target_pnl=1.20, fresh_combined_pnl=1.20,
    )


def test_fresh_exit_recheck_requires_loss_to_remain_negative_and_not_recovered():
    decision = {
        "exit_trigger": "LOSS_NOT_RECOVERING",
        "loss_baseline_pnl": -1.0,
        "min_forward_progress": 0.10,
    }
    assert not fresh_exit_still_valid(
        decision, fresh_target_pnl=-0.8, fresh_combined_pnl=-0.8,
    )
    assert fresh_exit_still_valid(
        decision, fresh_target_pnl=-1.2, fresh_combined_pnl=-1.2,
    )



def test_fresh_exit_recheck_holds_when_adverse_trade_recovers_from_original_baseline():
    decision = {
        "exit_trigger": "SUSTAINED_ADVERSE_MOVEMENT",
        "target_pnl": -1.2,
        "recheck_baseline_pnl": -1.0,
        "min_forward_progress": 0.10,
    }
    # It remains below the old decision PnL only by a tiny amount, but has
    # recovered materially above the original adverse-movement baseline.
    assert not fresh_exit_still_valid(
        decision, fresh_target_pnl=-0.8, fresh_combined_pnl=-0.8,
    )


def test_fresh_exit_recheck_requires_original_baseline_for_adverse_triggers():
    decision = {
        "exit_trigger": "SUSTAINED_ADVERSE_MOVEMENT",
        "target_pnl": -1.0,
        "min_forward_progress": 0.10,
    }
    assert not fresh_exit_still_valid(
        decision, fresh_target_pnl=-1.2, fresh_combined_pnl=-1.2,
    )


def test_fresh_exit_recheck_respects_combined_profit_floor():
    decision = {"exit_trigger": "COMBINED_PROFIT_TARGET"}
    assert fresh_exit_still_valid(
        decision, fresh_target_pnl=1.0, fresh_combined_pnl=7.0,
    )
    assert not fresh_exit_still_valid(
        decision, fresh_target_pnl=1.0, fresh_combined_pnl=6.99,
    )



def test_material_peak_profit_is_protected_even_after_pnl_crosses_below_zero():
    data = {
        "mode": "DEMO", "open_positions_count": 1, "net_unrealized_pnl": -0.10,
        "balance": 1000.0,
        "open_positions": [
            {"position_id": 96, "net_unrealized_pnl": -0.10, "stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms": 1_000}
        ],
    }
    # Only one fresh PnL sample is available. Peak memory must still protect
    # a material accumulated gain; the ordinary two-minute velocity test
    # cannot be relied on when an intermediate sample was missed.
    result = choose_weaker_position(data, {96: [(520_000, -0.10)]}, 530_000, {96: 2.00})
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 96
    assert result["exit_trigger"] == "EARLY_PROFIT_PROTECTION"
    assert result["profit_protection_threshold"] == 1.30
    assert fresh_exit_still_valid(
        result, fresh_target_pnl=-0.10, fresh_combined_pnl=-0.10,
    )


def test_profit_exit_samples_are_retained_for_thirty_days():
    assert PROFIT_EXIT_SAMPLE_RETENTION_MS == 30 * 24 * 60 * 60 * 1000


def test_hard_combined_loss_limit_closes_worst_position_without_history():
    data = snapshot(-8.0)
    data["open_positions"][0]["net_unrealized_pnl"] = -6.5
    data["open_positions"][1]["net_unrealized_pnl"] = -1.5
    result = choose_weaker_position(data, {}, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["keep_position_id"] == 22
    assert result["exit_trigger"] == "HARD_COMBINED_LOSS_LIMIT"
    assert result["max_combined_loss"] == -8.0

def test_hard_combined_loss_limit_applies_to_single_position():
    data = {"mode":"DEMO","open_positions_count":1,"net_unrealized_pnl":-8.01,"open_positions":[{"position_id":101,"net_unrealized_pnl":-8.01,"stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms":1000}]}
    result = choose_weaker_position(data, {}, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 101 and result["keep_position_id"] is None
    assert result["exit_trigger"] == "HARD_COMBINED_LOSS_LIMIT"

def test_hard_combined_loss_limit_does_not_trigger_above_threshold():
    data = snapshot(-7.99)
    data["open_positions"][0]["net_unrealized_pnl"] = -6.0
    data["open_positions"][1]["net_unrealized_pnl"] = -1.99
    assert choose_weaker_position(data, {}, 230_000)["action"] == "HOLD"

def test_hard_loss_fresh_recheck_requires_threshold_still_breached():
    decision = {"exit_trigger":"HARD_COMBINED_LOSS_LIMIT","max_combined_loss":MAX_COMBINED_UNREALIZED_LOSS}
    assert fresh_exit_still_valid(decision, fresh_target_pnl=-6.0, fresh_combined_pnl=-8.01)
    assert not fresh_exit_still_valid(decision, fresh_target_pnl=-5.0, fresh_combined_pnl=-7.99)

def test_single_position_closes_at_verified_profit_floor():
    data = {
        "mode": "DEMO", "open_positions_count": 1,
        "net_unrealized_pnl": 7.25, "balance": 1000.0,
        "open_positions": [
            {"position_id": 91, "net_unrealized_pnl": 7.25, "stop_loss": 1.0, "take_profit": 2.0, "open_timestamp_ms": 1_000},
        ],
    }
    result = choose_weaker_position(data, {}, 230_000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 91
    assert result["keep_position_id"] is None
    assert result["exit_trigger"] == "COMBINED_PROFIT_TARGET"
    assert fresh_exit_still_valid(result, fresh_target_pnl=7.10, fresh_combined_pnl=7.10) is True
    assert fresh_exit_still_valid(result, fresh_target_pnl=6.99, fresh_combined_pnl=6.99) is False


def test_single_position_without_broker_stop_loss_is_closed_immediately():
    data = {
        "mode": "DEMO", "open_positions_count": 1, "net_unrealized_pnl": -0.2,
        "open_positions": [{
            "position_id": 101, "net_unrealized_pnl": -0.2,
            "stop_loss": None, "take_profit": 2.0, "open_timestamp_ms": 1000,
        }],
    }
    result = choose_weaker_position(data, {}, 230000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 101
    assert result["keep_position_id"] is None
    assert result["exit_trigger"] == "MISSING_BROKER_STOP_LOSS"

def test_unprotected_position_is_closed_only_when_retained_position_has_protection():
    data = snapshot(1.0)
    data["open_positions"][0]["stop_loss"] = None
    result = choose_weaker_position(data, {}, 230000)
    assert result["action"] == "CLOSE_WEAKER"
    assert result["position_id"] == 11
    assert result["keep_position_id"] == 22
    assert result["exit_trigger"] == "MISSING_BROKER_STOP_LOSS"

def test_multiple_positions_without_stop_loss_block_new_entry_cycle():
    data = snapshot(1.0)
    for row in data["open_positions"]:
        row["stop_loss"] = None
    result = choose_weaker_position(data, {}, 230000)
    assert result["action"] == "PROTECTION_INTERVENTION_REQUIRED"
    assert result["reason"] == "multiple_engine_positions_missing_broker_stop_loss"

def test_missing_stop_loss_exit_survives_fresh_pnl_recheck():
    decision = {"exit_trigger": "MISSING_BROKER_STOP_LOSS"}
    assert fresh_exit_still_valid(
        decision, fresh_target_pnl=-0.2, fresh_combined_pnl=-0.2,
    )