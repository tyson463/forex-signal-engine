from research_pipeline import run_research_tournament


def test_runner_excludes_candidates_without_full_holding_window(monkeypatch):
    import research_pipeline

    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    monkeypatch.setattr(
        research_pipeline, "generate_research_candidates",
        lambda *args, **kwargs: {
            "candidate_count": 2,
            "candidates": [
                {
                    "strategy": "test", "regime": "TREND", "direction": "BUY",
                    "entry_index": 60, "entry_bar_index": 60,
                    "entry_price": 1.1, "stop_price": 1.09,
                    "target_price": 1.12, "max_holding_bars": 16,
                    "costs_pips": 1.0, "entry_timestamp": 3600,
                    "signal_timestamp": 3540, "strategy_version": "test-1",
                },
                {
                    "strategy": "test", "regime": "TREND", "direction": "BUY",
                    "entry_index": 50, "entry_bar_index": 50,
                    "entry_price": 1.1, "stop_price": 1.09,
                    "target_price": 1.12, "max_holding_bars": 16,
                    "costs_pips": 1.0, "entry_timestamp": 3000,
                    "signal_timestamp": 2940, "strategy_version": "test-1",
                },
            ],
        },
    )
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M1", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
    )
    assert result["totals"]["candidates"] == 2
    assert result["totals"]["incomplete_horizon_skipped"] == 1
    assert result["trade_count"] == 3
    assert result["totals"]["simulated"] == 3
    assert {trade["exit_profile"] for trade in result["trades"]} == {"fixed_1r", "fixed_1_5r", "fixed_2r"}
    assert result["orders_submitted"] is False


def test_runner_keeps_gapped_segments_separate():
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M1", "segments": [[], []]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
    )
    assert result["totals"]["segments_seen"] == 2
    assert result["totals"]["segments_used"] == 0
    assert result["trade_count"] == 0
    assert result["execution_enabled"] is False


def test_runner_clusters_correlated_pairs_in_the_same_utc_block(monkeypatch):
    import research_pipeline

    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    def candidates(*args, **kwargs):
        return {
            "candidate_count": 1,
            "candidates": [{
                "strategy": "test", "regime": "TREND", "direction": "BUY",
                "entry_index": 50, "entry_bar_index": 50,
                "entry_price": 1.1, "stop_price": 1.09,
                "target_price": 1.12, "max_holding_bars": 16,
                "costs_pips": 1.0, "entry_timestamp": 3000,
                "signal_timestamp": 2940, "strategy_version": "test-1",
            }],
        }
    monkeypatch.setattr(research_pipeline, "generate_research_candidates", candidates)
    history = {"history": {
        symbol: {"timeframe": "M1", "segments": [candles]}
        for symbol in ("EURUSD", "GBPUSD")
    }}
    result = run_research_tournament(
        history, pip_sizes={"EURUSD": 0.0001, "GBPUSD": 0.0001},
        spreads_pips={"EURUSD": 1.0, "GBPUSD": 1.0},
    )
    assert result["trade_count"] == 6
    assert result["trades"][0]["independence_group"] == result["trades"][1]["independence_group"]
    assert result["trades"][0]["independence_group"] == result["trades"][3]["independence_group"]


def test_runner_reports_spread_stress_and_marks_missing_costs(monkeypatch):
    import research_pipeline

    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    monkeypatch.setattr(
        research_pipeline, "generate_research_candidates",
        lambda *args, **kwargs: {
            "candidate_count": 1,
            "candidates": [{
                "strategy": "test", "regime": "TREND", "direction": "BUY",
                "entry_index": 50, "entry_bar_index": 50,
                "entry_price": 1.1, "stop_price": 1.09,
                "target_price": 1.12, "max_holding_bars": 16,
                "costs_pips": 1.0, "entry_timestamp": 3000,
                "signal_timestamp": 2940, "strategy_version": "test-1",
            }],
        },
    )
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M1", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
    )
    trade = result["trades"][0]
    assert trade["stress_net_pips_1_5x_spread"] == -1.5
    assert trade["stress_net_pips_2x_spread"] == -2.0
    assert trade["stress_net_r_1_5x_spread"] == trade["stress_net_pips_1_5x_spread"] / trade["risk_pips"]
    assert result["directional_tournament"]["groups"][0]["direction"] == "BUY"
    assert result["directional_tournament"]["groups"][0]["metric_unit"] == "R_per_independence_cluster"
    assert "spread_2x" in result["directional_cost_sensitivity"]
    assert result["cost_model"]["commission_included"] is False
    assert result["cost_model"]["production_eligible"] is False


def test_walk_forward_is_integrated_per_contiguous_segment(monkeypatch):
    import research_pipeline

    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(300)
    ]
    captured_groups = []
    original_evaluator = research_pipeline.evaluate_walk_forward
    def capture_walk_forward(trades, **kwargs):
        if not captured_groups:
            captured_groups.extend(t.get("independence_group") for t in trades)
        return original_evaluator(trades, **kwargs)
    monkeypatch.setattr(research_pipeline, "evaluate_walk_forward", capture_walk_forward)
    def candidates(*args, **kwargs):
        rows = []
        for i in range(80, 280, 2):
            rows.append({
                "strategy": "test", "regime": "TREND", "direction": "BUY",
                "entry_index": i, "entry_bar_index": i,
                "entry_price": 1.1, "stop_price": 1.09,
                "target_price": 1.12, "max_holding_bars": 3,
                "costs_pips": 1.0, "entry_timestamp": 60 * i,
                "signal_timestamp": 60 * (i - 1), "strategy_version": "test-1",
            })
        return {"candidate_count": len(rows), "candidates": rows}
    monkeypatch.setattr(research_pipeline, "generate_research_candidates", candidates)
    history = {"history": {
        "EURUSD": {"timeframe": "M1", "segments": [candles]},
        "GBPUSD": {"timeframe": "M1", "segments": [candles]},
    }}
    result = run_research_tournament(
        history, pip_sizes={"EURUSD": 0.0001, "GBPUSD": 0.0001},
        spreads_pips={"EURUSD": 1.0, "GBPUSD": 1.0},
        max_holding_bars=3,
    )
    wf = result["symbols"]["EURUSD"]["walk_forward_segments"][0]
    assert "baseline" in wf
    assert wf["baseline"]["research_only"] is True
    assert wf["baseline"]["orders_submitted"] is False
    assert len(wf["baseline"]["folds"]) >= 1
    # Adjacent overlapping outcomes share one training-evidence cluster.
    assert len(set(captured_groups)) < len(captured_groups)


def test_runner_passes_hourly_spread_profiles_into_candidate_generation(monkeypatch):
    import research_pipeline
    captured = {}
    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    def candidates(*args, **kwargs):
        captured.update(kwargs)
        return {"candidate_count": 0, "candidates": []}
    monkeypatch.setattr(research_pipeline, "generate_research_candidates", candidates)
    profile = {8: 1.3, 9: 1.7}
    run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M1", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.2},
        spreads_pips_by_utc_hour={"EURUSD": profile},
    )
    assert captured["spread_pips_by_utc_hour"] == profile


def test_runner_labels_entry_hour_spread_proxy_and_fallback():
    import research_pipeline
    candles = [
        {"timestamp": 1_800_000_000 + 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M1", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
        spreads_pips_by_utc_hour={"EURUSD": {8: 0.8}},
    )
    assert result["cost_model"]["type"] == "per_trade_spread_only_proxy"
    assert result["cost_model"]["hourly_entry_profile_used"] is True
    assert result["cost_model"]["spread_estimator"] == "utc_hour_empirical_p90_with_overall_p90_fallback"


def test_runner_builds_leakage_controlled_supervised_dataset_summary(monkeypatch):
    import research_pipeline

    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(90)
    ]
    context = {
        "atr_price": 0.001, "atr_fast_to_slow_ratio": 1.0,
        "ema_separation_atr": 0.5, "ema20_slope_5bar_atr": 0.1,
        "directional_efficiency_10bar": 0.6, "rsi14": 55.0,
        "close_position_20bar_range": 0.7, "body_to_range": 0.5,
        "upper_wick_to_range": 0.2, "lower_wick_to_range": 0.1,
        "utc_hour": 9, "utc_weekday": 1, "candle_direction": "UP",
    }
    monkeypatch.setattr(
        research_pipeline, "generate_research_candidates",
        lambda *args, **kwargs: {
            "candidate_count": 1,
            "candidates": [{
                "strategy": "trend_pullback", "regime": "TREND", "direction": "BUY",
                "entry_index": 60, "entry_bar_index": 60,
                "entry_price": 1.1, "stop_price": 1.099,
                "target_price": 1.102, "max_holding_bars": 16,
                "costs_pips": 0.1, "entry_timestamp": 3600,
                "signal_timestamp": 3540, "strategy_version": "test-1",
                "market_context": context,
                "independence_group": "UTC_BLOCK|1",
            }],
        },
    )
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M1", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 0.1},
    )
    summary = result["supervised_dataset_summary"]
    assert summary["eligible_label_count"] == 3
    assert summary["independent_group_count"] == 1
    assert summary["label_counts"] == {"positive": 0, "negative": 3}
    assert summary["direction_label_counts"]["BUY"]["negative"] == 3
    assert summary["training_performed"] is False
    assert summary["orders_submitted"] is False
    assert round(summary["cluster_weight_sum_min"], 6) == 1.0
    assert round(summary["cluster_weight_sum_max"], 6) == 1.0



def test_supervised_model_uses_two_holding_windows_per_market_block(monkeypatch):
    import research_pipeline

    captured = {}
    original = research_pipeline.assign_time_block_market_groups

    def capture(trades, *, block_seconds):
        captured["block_seconds"] = block_seconds
        return original(trades, block_seconds=block_seconds)

    monkeypatch.setattr(research_pipeline, "assign_time_block_market_groups", capture)
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M15", "segments": []}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
    )
    assert captured["block_seconds"] == 16 * 15 * 60 * 2
    assert result["supervised_dataset_summary"]["independence_block_seconds"] == 16 * 15 * 60 * 2
    assert result["orders_submitted"] is False



def test_runtime_pause_checkpoint_interrupts_active_candidate_loop(monkeypatch):
    import pytest
    import research_pipeline

    calls = []
    def checkpoint(stage):
        calls.append(stage)
        if stage == "before_candidate_simulation":
            raise RuntimeError("paused-at-safe-checkpoint")

    candles = [
        {"timestamp": 60 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    monkeypatch.setattr(
        research_pipeline, "generate_research_candidates",
        lambda *args, **kwargs: {
            "candidate_count": 1,
            "candidates": [{
                "strategy": "test", "regime": "TREND", "direction": "BUY",
                "entry_index": 50, "entry_bar_index": 50,
                "entry_price": 1.1, "stop_price": 1.09,
                "target_price": 1.12, "max_holding_bars": 16,
                "costs_pips": 1.0, "entry_timestamp": 3000,
                "signal_timestamp": 2940, "strategy_version": "test-1",
            }],
        },
    )
    with pytest.raises(RuntimeError, match="paused-at-safe-checkpoint"):
        run_research_tournament(
            {"history": {"EURUSD": {"timeframe": "M1", "segments": [candles]}}},
            pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
            checkpoint=checkpoint,
        )
    assert "before_candidate_simulation" in calls


def test_rejections_are_attributed_and_reported_daily_by_pair_strategy_and_suppressor(monkeypatch):
    import research_pipeline

    candles = [
        {"timestamp": 1_800_000_000 + 900 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(70)
    ]
    monkeypatch.setattr(
        research_pipeline, "generate_research_candidates",
        lambda *args, **kwargs: {
            "candidate_count": 0, "candidates": [],
            "rejected_candidate_count": 1,
            "rejections": [{
                "reason": "spread_to_atr_exceeded", "symbol": "EURUSD",
                "strategy": "trend_pullback", "direction": "BUY",
                "regime": "TREND", "utc_session": "LONDON",
                "entry_timestamp": 1_800_000_000 + 900 * 65,
                "spread_to_atr": 0.24, "threshold": 0.20,
            }],
        },
    )
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M15", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 1.0},
    )
    assert result["rejected_candidate_count"] == 1
    assert result["rejection_diagnostics"]["counts_by_reason_pair_strategy_direction_regime_session"][
        "spread_to_atr_exceeded|EURUSD|trend_pullback|BUY|TREND|LONDON"
    ] == 1
    day = "2027-01-16"
    assert result["daily_rejection_performance"][day]["rejected_candidate_count"] == 1
    assert result["orders_submitted"] is False
