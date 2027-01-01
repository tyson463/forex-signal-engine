from research_pipeline import run_research_tournament


def test_specialist_discovery_uses_bounded_time_blocks_not_transitive_overlap_chains(monkeypatch):
    import research_pipeline

    # A long, continuous M15 sample. Signals arrive every two bars and each
    # outcome can last 16 bars, so overlap is transitive across the whole run.
    candles = [
        {"timestamp": 900 * i, "open": 1.1, "high": 1.101,
         "low": 1.099, "close": 1.1, "complete": True}
        for i in range(2800)
    ]

    def candidates(*args, **kwargs):
        rows = []
        for i in range(50, 2700, 2):
            rows.append({
                "strategy": "trend_test", "regime": "TREND", "direction": "BUY",
                "entry_index": i, "entry_bar_index": i + 1,
                "entry_price": 1.1, "stop_price": 1.09,
                "target_price": 1.12, "max_holding_bars": 16,
                "costs_pips": 0.5, "entry_timestamp": 900 * i,
                "signal_timestamp": 900 * (i - 1), "strategy_version": "test-v1",
            })
        return {"candidate_count": len(rows), "candidates": rows}

    monkeypatch.setattr(research_pipeline, "generate_research_candidates", candidates)
    result = run_research_tournament(
        {"history": {"EURUSD": {"timeframe": "M15", "segments": [candles]}}},
        pip_sizes={"EURUSD": 0.0001}, spreads_pips={"EURUSD": 0.5},
    )

    diagnostics = result["independence_grouping_diagnostics"]
    assert diagnostics["block_seconds"] == 8 * 60 * 60
    assert diagnostics["method_used_for_specialist_discovery_ranking_and_oos"] == "bounded_utc_time_blocks"
    assert diagnostics["specialist_and_supervised_grouping_aligned"] is True
    assert diagnostics["overlap_component_group_count"] == 1
    assert diagnostics["bounded_time_block_group_count"] > 30

    # Every full specialist cell now sees multiple bounded independent blocks,
    # rather than the single transitive overlap component.
    cells = result["specialist_discovery"]["strategy_cell_results"]
    assert cells, result["specialist_partition_counts"]
    assert max(cell["independent_cluster_count"] for cell in cells) > 30
    assert result["orders_submitted"] is False
    assert result["execution_enabled"] is False
