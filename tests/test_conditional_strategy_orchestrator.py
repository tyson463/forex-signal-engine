import pytest

from conditional_strategy_orchestrator import evaluate_strategy_switch, normalize_validated_specialist, replay_conditional_strategy_switching


CONFIG = {
    "walk_forward_verified": True,
    "calibration_id": "wf-calibration-2026-12",
    "validation_data_hash": "holdout-sha256",
    "switch_margin_r": 0.05,
    "confirmation_cycles": 2,
    "minimum_dwell_seconds": 60,
    "maximum_evidence_age_seconds": 86400,
    "minimum_independent_clusters": 30,
    "minimum_trades": 48,
    "maximum_drawdown_r": 4.0,
}
CONTEXT = {
    "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
    "session": "LONDON", "exit_profile": "FIXED_1_5R",
    "regime_confidence": 0.9, "minimum_regime_confidence": 0.7,
    "data_quality_ok": True, "quotes_fresh": True,
}
NOW = 1_800_000_000


def candidate(strategy, lower, expectancy, *, status="VALIDATED_FOR_THIS_CELL",
              data_hash="holdout-sha256", validated_at=NOW - 60,
              clusters=40, trades=60, drawdown=1.5, pf=1.4):
    return {
        "strategy": strategy, "strategy_version": "v1",
        "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
        "session": "LONDON", "exit_profile": "FIXED_1_5R",
        "status": status, "validation_data_hash": data_hash,
        "validated_at": validated_at,
        "adjusted_lower_bound_r": lower,
        "expectancy_r_per_cluster": expectancy,
        "independent_cluster_count": clusters, "trade_count": trades,
        "max_drawdown_r": drawdown, "profit_factor": pf,
    }


def test_initial_assignment_requires_confirmation_and_stays_shadow_only():
    a = candidate("specialist-a", 0.12, 0.25)
    first = evaluate_strategy_switch(context=CONTEXT, candidates=[a], now=NOW, config=CONFIG)
    assert first["status"] == "HOLD_CANDIDATE"
    assert first["consecutive_confirmations"] == 1
    second = evaluate_strategy_switch(
        context=CONTEXT, candidates=[a], now=NOW + 1, config=CONFIG,
        switch_state={"pending_challenger": ["specialist-a", "v1"],
                      "consecutive_confirmations": 1},
    )
    assert second["status"] == "PROPOSE_INITIAL_ASSIGNMENT"
    assert second["execution_enabled"] is False
    assert second["orders_submitted"] is False
    assert second["live_trading_enabled"] is False


def test_switch_requires_margin_confirmation_and_minimum_dwell():
    incumbent = candidate("incumbent", 0.10, 0.20)
    challenger = candidate("challenger", 0.20, 0.30)
    state = {"incumbent_assigned_at": NOW - 120}
    first = evaluate_strategy_switch(context=CONTEXT, candidates=[incumbent, challenger],
        current_assignment=incumbent, switch_state=state, now=NOW, config=CONFIG)
    assert first["status"] == "HOLD_CANDIDATE"
    second = evaluate_strategy_switch(context=CONTEXT, candidates=[incumbent, challenger],
        current_assignment=incumbent,
        switch_state={**state, "pending_challenger": ["challenger", "v1"],
                      "consecutive_confirmations": 1},
        now=NOW + 1, config=CONFIG)
    assert second["status"] == "PROPOSE_SWITCH"
    assert second["selected"]["strategy"] == "challenger"


def test_candidate_from_other_direction_is_not_used_to_reverse_context():
    sell = candidate("sell-only", 0.4, 0.5)
    sell["direction"] = "SELL"
    result = evaluate_strategy_switch(context=CONTEXT, candidates=[sell], now=NOW, config=CONFIG)
    assert result["status"] == "NO_QUALIFIED_STRATEGY"


def test_negative_stale_unvalidated_and_wrong_dataset_candidates_are_excluded():
    rows = [
        candidate("negative", -0.1, 0.1),
        candidate("stale", 0.1, 0.2, validated_at=NOW - 100000),
        candidate("unvalidated", 0.1, 0.2, status="RESEARCH_CANDIDATE"),
        candidate("wrong-data", 0.1, 0.2, data_hash="different"),
    ]
    result = evaluate_strategy_switch(context=CONTEXT, candidates=rows, now=NOW, config=CONFIG)
    assert result["status"] == "NO_QUALIFIED_STRATEGY"
    assert result["eligible_candidate_count"] == 0
    assert len(result["rejected_candidates"]) == 4


def test_uncertain_regime_or_bad_quotes_blocks_switch_evaluation():
    context = {**CONTEXT, "regime_confidence": 0.2}
    result = evaluate_strategy_switch(context=context, candidates=[candidate("a", 0.2, 0.3)],
                                       now=NOW, config=CONFIG)
    assert result["reason"] == "REGIME_CLASSIFICATION_UNCERTAIN"
    context = {**CONTEXT, "quotes_fresh": False}
    result = evaluate_strategy_switch(context=context, candidates=[candidate("a", 0.2, 0.3)],
                                       now=NOW, config=CONFIG)
    assert result["reason"] == "CONTEXT_DATA_QUALITY_OR_FRESHNESS_FAILED"


def test_insufficient_sample_and_excessive_drawdown_are_excluded():
    rows = [candidate("thin", 0.2, 0.3, clusters=5),
            candidate("deep-dd", 0.2, 0.3, drawdown=8.0)]
    result = evaluate_strategy_switch(context=CONTEXT, candidates=rows, now=NOW, config=CONFIG)
    assert result["eligible_candidate_count"] == 0


def test_switch_config_must_be_walk_forward_calibrated():
    with pytest.raises(ValueError):
        evaluate_strategy_switch(context=CONTEXT, candidates=[], now=NOW,
                                 config={**CONFIG, "walk_forward_verified": False})


def test_dwell_period_prevents_rapid_strategy_flipping():
    incumbent = candidate("incumbent", 0.10, 0.2)
    challenger = candidate("challenger", 0.3, 0.4)
    result = evaluate_strategy_switch(context=CONTEXT, candidates=[incumbent, challenger],
        current_assignment=incumbent,
        switch_state={"incumbent_assigned_at": NOW - 5,
                      "pending_challenger": ["challenger", "v1"],
                      "consecutive_confirmations": 1},
        now=NOW, config=CONFIG)
    assert result["status"] == "HOLD_CANDIDATE"
    assert result["reason"] == "MINIMUM_DWELL_NOT_MET"



def test_adapter_joins_only_matching_holdout_cell_and_accepts_infinite_profit_factor():
    validation = candidate("specialist-a", 0.12, 0.25)
    risk = {**validation, "profit_factor": "INF", "max_drawdown_r": 1.2}
    adapted = normalize_validated_specialist(
        validation, risk, validation_data_hash="holdout-sha256",
        validated_at=NOW,
    )
    assert adapted["profit_factor"] == "INF"
    assert adapted["max_drawdown_r"] == 1.2
    risk["symbol"] = "GBPUSD"
    with pytest.raises(ValueError):
        normalize_validated_specialist(
            validation, risk, validation_data_hash="holdout-sha256",
            validated_at=NOW,
        )


def test_ineligible_incumbent_is_reported_as_switch_not_initial_assignment():
    incumbent = candidate("old-strategy", 0.1, 0.2, status="RESEARCH_CANDIDATE")
    challenger = candidate("new-strategy", 0.2, 0.3)
    first = evaluate_strategy_switch(
        context=CONTEXT, candidates=[challenger], current_assignment=incumbent,
        now=NOW, config=CONFIG,
    )
    assert first["status"] == "HOLD_CANDIDATE"
    second = evaluate_strategy_switch(
        context=CONTEXT, candidates=[challenger], current_assignment=incumbent,
        switch_state={"pending_challenger": ["new-strategy", "v1"],
                      "consecutive_confirmations": 1},
        now=NOW + 1, config=CONFIG,
    )
    assert second["status"] == "PROPOSE_SWITCH"
    assert second["reason"] == "INCUMBENT_NOT_ELIGIBLE_FOR_CURRENT_CELL"


def test_invalid_context_direction_and_uncertain_regime_are_rejected():
    with pytest.raises(ValueError):
        evaluate_strategy_switch(
            context={**CONTEXT, "direction": "LONG"},
            candidates=[], now=NOW, config=CONFIG,
        )
    result = evaluate_strategy_switch(
        context={**CONTEXT, "regime": "UNCERTAIN"},
        candidates=[candidate("a", 0.2, 0.3)], now=NOW, config=CONFIG,
    )
    assert result["reason"] == "REGIME_CLASSIFICATION_UNCERTAIN"


def test_negative_switch_calibration_values_are_rejected():
    with pytest.raises(ValueError):
        evaluate_strategy_switch(
            context=CONTEXT, candidates=[], now=NOW,
            config={**CONFIG, "switch_margin_r": -0.1},
        )



def replay_event(index, timestamp, candidates, a_result=0.1, b_result=0.3, context=None):
    return {
        "opportunity_id": f"opp-{index}",
        "timestamp": timestamp,
        "context": context or CONTEXT,
        "candidates": candidates,
        "outcomes": [
            {"strategy": "specialist-a", "strategy_version": "v1", "net_r": a_result},
            {"strategy": "specialist-b", "strategy_version": "v1", "net_r": b_result},
        ],
    }


def test_chronological_replay_compares_switching_with_no_switch_and_fixed_baselines():
    a = candidate("specialist-a", 0.12, 0.25)
    a_incumbent = candidate("specialist-a", 0.10, 0.20)
    b_challenger = candidate("specialist-b", 0.20, 0.30)
    b_incumbent = candidate("specialist-b", 0.20, 0.30)
    events = [
        replay_event(1, NOW, [a]),
        replay_event(2, NOW + 1, [a]),
        replay_event(3, NOW + 120, [a_incumbent, b_challenger]),
        replay_event(4, NOW + 181, [a_incumbent, b_challenger]),
        replay_event(5, NOW + 240, [a_incumbent, b_incumbent]),
    ]
    result = replay_conditional_strategy_switching(events, config=CONFIG)
    assert result["initial_assignments"] == 1
    assert result["switch_count"] == 1
    assert result["no_switch_baseline"]["net_r"] == 0.4
    assert result["switching_policy"]["net_r"] == 0.8
    assert result["paired_opportunity_comparison"]["count"] == 4
    assert result["paired_opportunity_comparison"]["mean_switch_minus_no_switch_r"] == pytest.approx(0.1)
    assert {row["strategy"] for row in result["fixed_strategy_baselines"]} == {
        "specialist-a", "specialist-b",
    }
    assert result["pair_breakdown"][0]["symbol"] == "EURUSD"
    assert result["cell_breakdown"][0]["direction"] == "BUY"
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False


def test_replay_marks_worse_switches_and_never_treats_missing_outcomes_as_zero():
    a = candidate("specialist-a", 0.12, 0.25)
    a_incumbent = candidate("specialist-a", 0.10, 0.20)
    b = candidate("specialist-b", 0.20, 0.30)
    events = [
        replay_event(1, NOW, [a], a_result=0.2, b_result=-0.1),
        replay_event(2, NOW + 1, [a], a_result=0.2, b_result=-0.1),
        replay_event(3, NOW + 120, [a_incumbent, b], a_result=0.2, b_result=-0.1),
        replay_event(4, NOW + 181, [a_incumbent, b], a_result=0.2, b_result=-0.1),
    ]
    events.append(replay_event(5, NOW + 240, [b], a_result=0.2, b_result=-0.1))
    events[4]["outcomes"] = [
        {"strategy": "specialist-a", "strategy_version": "v1", "net_r": 0.2},
    ]
    result = replay_conditional_strategy_switching(events, config=CONFIG)
    assert result["switch_count"] == 1
    assert result["false_switch_count"] == 1
    assert result["switching_policy"]["opportunities_with_observed_outcome"] == 3
    assert result["paired_opportunity_comparison"]["count"] == 3


def test_replay_rejects_duplicate_or_non_chronological_opportunities():
    a = candidate("specialist-a", 0.12, 0.25)
    events = [replay_event(1, NOW, [a]), replay_event(1, NOW + 1, [a])]
    with pytest.raises(ValueError):
        replay_conditional_strategy_switching(events, config=CONFIG)
    events = [replay_event(1, NOW + 2, [a]), replay_event(2, NOW + 1, [a])]
    with pytest.raises(ValueError):
        replay_conditional_strategy_switching(events, config=CONFIG)


def test_replay_keeps_regime_assignments_and_pending_switches_separate():
    trend = candidate("specialist-a", 0.12, 0.25)
    range_candidate = candidate("specialist-b", 0.12, 0.25)
    range_candidate["regime"] = "RANGE"
    events = []
    for index, timestamp, context, selected in (
        (1, NOW, CONTEXT, trend),
        (2, NOW + 1, {**CONTEXT, "regime": "RANGE"}, range_candidate),
        (3, NOW + 2, CONTEXT, trend),
        (4, NOW + 3, {**CONTEXT, "regime": "RANGE"}, range_candidate),
    ):
        outcomes = [{
            "strategy": selected["strategy"], "strategy_version": "v1",
            "symbol": "EURUSD", "direction": "BUY", "regime": context["regime"],
            "session": "LONDON", "exit_profile": "fixed_1_5r",
            "net_r": 0.2 if context["regime"] == "TREND" else 0.3,
        }]
        events.append({
            "opportunity_id": f"regime-{index}", "timestamp": timestamp,
            "context": context, "candidates": [selected], "outcomes": outcomes,
        })

    result = replay_conditional_strategy_switching(events, config=CONFIG)
    assert result["initial_assignments"] == 2
    assert result["switch_count"] == 0


def test_historical_replay_uses_validated_candle_quality_without_live_quote_claims():
    from conditional_strategy_orchestrator import evaluate_strategy_switch

    historical_context = {
        "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
        "historical_replay": True, "historical_data_quality_ok": True,
    }
    result = evaluate_strategy_switch(
        context=historical_context,
        candidates=[candidate("specialist-a", 0.12, 0.25)],
        now=NOW, config=CONFIG,
    )
    assert result["status"] == "HOLD_CANDIDATE"
    assert result["execution_enabled"] is False


def test_historical_replay_fails_closed_when_candle_quality_is_not_verified():
    from conditional_strategy_orchestrator import evaluate_strategy_switch

    result = evaluate_strategy_switch(
        context={
            "symbol": "EURUSD", "direction": "BUY", "regime": "TREND",
            "historical_replay": True, "historical_data_quality_ok": False,
        },
        candidates=[candidate("specialist-a", 0.12, 0.25)],
        now=NOW, config=CONFIG,
    )
    assert result["status"] == "NO_QUALIFIED_STRATEGY"
    assert result["reason"] == "HISTORICAL_DATA_QUALITY_FAILED"


def test_replay_validation_hash_normalizes_infinite_metrics_deterministically():
    from research_pipeline import _canonical_research_value

    value = {"profit_factor": float("inf"), "nested": [float("-inf"), 1.0]}
    assert _canonical_research_value(value) == {
        "profit_factor": "INF", "nested": ["-INF", 1.0],
    }


def test_exit_profile_is_secondary_state_and_does_not_double_confirm_same_cell():
    a = candidate("specialist-a", 0.12, 0.25)
    first_context = dict(CONTEXT)
    second_context = {**CONTEXT, "exit_profile": "FIXED_2R"}
    events = [
        replay_event(1, NOW, [a], context=first_context),
        replay_event(2, NOW, [a], context=second_context),
    ]
    result = replay_conditional_strategy_switching(events, config=CONFIG)
    assert result["initial_assignments"] == 0
    assert result["event_count"] == 2
