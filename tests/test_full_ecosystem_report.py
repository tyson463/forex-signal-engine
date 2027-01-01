from full_ecosystem_report import build_full_ecosystem_report


def _trade(symbol, strategy, direction, regime, net, group, timestamp):
    return {
        "symbol": symbol, "strategy": strategy, "direction": direction,
        "regime": regime, "gross_pips": net + 0.4, "costs_pips": 0.4,
        "net_pips": net, "net_r": net / 10.0,
        "independence_group": group, "entry_timestamp": timestamp,
    }


def test_pair_reports_are_isolated_and_include_zero_sample_cells():
    trades = [
        _trade("EURUSD", "atr_extension_snapback", "BUY", "TREND", 2.0, "e1", 1767000000),
        _trade("GBPJPY", "atr_extension_snapback", "BUY", "TREND", -3.0, "g1", 1767000000),
    ]
    report = build_full_ecosystem_report(
        trades, strategy_universe=("atr_extension_snapback", "satan_displacement_retest")
    )
    pairs = {item["symbol"]: item for item in report["pairs"]}
    eur = next(x for x in pairs["EURUSD"]["strategy_cells"]
               if x["strategy"] == "atr_extension_snapback" and x["direction"] == "BUY" and x["regime"] == "TREND")
    gbp = next(x for x in pairs["GBPJPY"]["strategy_cells"]
               if x["strategy"] == "atr_extension_snapback" and x["direction"] == "BUY" and x["regime"] == "TREND")
    assert eur["net_spread_proxy_pips"] == 2.0
    assert gbp["net_spread_proxy_pips"] == -3.0
    assert eur["sample_count"] == gbp["sample_count"] == 1
    assert report["promotion_authorized"] is False


def test_satan_has_dedicated_pair_cells_and_unknown_costs_stay_unknown():
    trades = [
        _trade("EURUSD", "satan_displacement_retest", "SELL", "TREND", 1.5, "e1", 1767000000),
    ]
    report = build_full_ecosystem_report(
        trades, strategy_universe=("atr_extension_snapback", "satan_displacement_retest")
    )
    satan = report["satan"]
    assert satan["status"] == "RESULTS_PRESENT"
    cell = next(x for x in satan["per_pair_cells"]
                if x["symbol"] == "EURUSD" and x["strategy"] == "satan_displacement_retest"
                and x["direction"] == "SELL" and x["regime"] == "TREND")
    assert cell["sample_count"] == 1
    assert cell["cost_coverage"]["commission"] == "UNKNOWN"
    assert cell["parent_comparison_status"] == "NOT_DECLARED_IN_CANDIDATE_SCHEMA"
    assert cell["promotion_status"] == "NOT_ELIGIBLE_FROM_THIS_REPORT"


def test_no_satan_outcomes_are_reported_as_unavailable_not_zero_performance():
    report = build_full_ecosystem_report(
        [_trade("EURUSD", "atr_extension_snapback", "BUY", "TREND", 1.0, "e1", 1767000000)],
        strategy_universe=("atr_extension_snapback", "satan_displacement_retest"),
    )
    assert report["satan"]["status"] == "NO_SATAN_OUTCOMES"


def test_imported_pair_with_zero_trades_is_still_reported():
    report = build_full_ecosystem_report(
        [_trade("EURUSD", "atr_extension_snapback", "BUY", "TREND", 1.0, "e1", 1767000000)],
        strategy_universe=("atr_extension_snapback",),
        symbols=("EURUSD", "USDJPY"),
    )
    pairs = {item["symbol"]: item for item in report["pairs"]}
    assert set(pairs) == {"EURUSD", "USDJPY"}
    assert pairs["USDJPY"]["strategy_cell_count"] == 6
    assert all(cell["sample_count"] == 0 for cell in pairs["USDJPY"]["strategy_cells"])


def test_satan_report_attaches_only_exact_pair_direction_regime_oos_folds():
    trades = [
        _trade("EURUSD", "satan_displacement_retest", "SELL", "TREND", 1.5, "e1", 1767000000),
    ]
    rolling = {
        "folds": [{
            "fold": 1,
            "training_rankings": [{
                "symbol": "EURUSD", "strategy": "satan_displacement_retest",
                "direction": "SELL", "regime": "TREND", "sample_count": 50,
            }],
            "out_of_sample_rankings": [{
                "symbol": "EURUSD", "strategy": "satan_displacement_retest",
                "direction": "SELL", "regime": "TREND", "sample_count": 20,
                "status": "NOT_QUALIFIED",
            }],
            "purged_shared_group_count": 2,
        }],
    }
    report = build_full_ecosystem_report(
        trades, strategy_universe=("atr_extension_snapback", "satan_displacement_retest"),
        rolling_oos=rolling,
    )
    cell = next(x for x in report["satan"]["per_pair_cells"]
                if x["symbol"] == "EURUSD" and x["strategy"] == "satan_displacement_retest"
                and x["direction"] == "SELL" and x["regime"] == "TREND")
    evidence = cell["oos_fold_evidence"]
    assert evidence["status"] == "FOLD_EVIDENCE_AVAILABLE"
    assert evidence["folds"][0]["out_of_sample"]["sample_count"] == 20
    assert evidence["folds"][0]["purged_shared_group_count"] == 2
