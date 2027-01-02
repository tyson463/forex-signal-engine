import pytest

from research_track_contract import evaluate_spread_coverage, require_complete_spread_coverage


PAIRS = (
    "AUDJPY", "AUDUSD", "EURGBP", "EURJPY", "EURUSD", "GBPJPY",
    "GBPUSD", "NZDUSD", "USDCAD", "USDCHF", "USDJPY",
)


def _spread_result(count=500):
    reports = {}
    costs = {}
    for symbol in PAIRS:
        costs[symbol] = 1.2
        reports[symbol] = {
            "paired_quote_count": count,
            "spread_cost_pips_p90": 1.2,
            "history_exhaustion_verified": True,
            "source": "historical_demo_bid_ask_ticks",
            "bid_count": count,
            "ask_count": count,
        }
    return {"spreads_pips": costs, "reports": reports, "errors": {}}


def test_all_eleven_pairs_must_reach_500_verified_paired_quotes():
    result = _spread_result()
    manifest = require_complete_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["status"] == "PASSED"
    assert manifest["passed_symbol_count"] == 11
    assert manifest["partial_universe_research_allowed"] is False


def test_one_missing_pair_blocks_the_entire_research_track():
    result = _spread_result()
    result["reports"].pop("AUDJPY")
    result["spreads_pips"].pop("AUDJPY")
    result["errors"]["AUDJPY"] = "only_499_paired_quotes"
    manifest = evaluate_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["status"] == "BLOCKED"
    assert manifest["missing_or_ineligible_symbols"] == ["AUDJPY"]
    with pytest.raises(ValueError, match="research_spread_universe_incomplete"):
        require_complete_spread_coverage(
            result, required_symbols=PAIRS, minimum_paired_quotes=500,
        )


def test_spread_gate_rejects_unexhausted_or_wrong_source_history():
    result = _spread_result()
    result["reports"]["EURUSD"]["history_exhaustion_verified"] = False
    result["reports"]["GBPUSD"]["source"] = "live_snapshot"
    manifest = evaluate_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["per_symbol"]["EURUSD"]["reason"] == (
        "historical_quote_history_not_exhaustion_verified"
    )
    assert manifest["per_symbol"]["GBPUSD"]["reason"] == (
        "spread_source_not_verified_historical_bid_ask_ticks"
    )
    assert manifest["status"] == "BLOCKED"


def test_spread_gate_rejects_nonpositive_cost_and_inconsistent_p90():
    result = _spread_result()
    result["spreads_pips"]["AUDUSD"] = 0
    result["reports"]["EURGBP"]["spread_cost_pips_p90"] = 1.3
    manifest = evaluate_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["per_symbol"]["AUDUSD"]["reason"] == (
        "positive_empirical_spread_cost_missing"
    )
    assert manifest["per_symbol"]["EURGBP"]["reason"] == (
        "spread_cost_and_report_p90_mismatch"
    )



def test_final_report_contract_preserves_every_downstream_stage():
    from research_track_contract import (
        REQUIRED_TOURNAMENT_REPORT_KEYS, select_complete_tournament_report,
    )

    source = {key: {"stage": key} for key in REQUIRED_TOURNAMENT_REPORT_KEYS}
    selected = select_complete_tournament_report(source)
    assert tuple(selected) == REQUIRED_TOURNAMENT_REPORT_KEYS
    assert "rejected_candidates" in selected
    assert "conditional_strategy_switching_replay" in selected
    assert "full_ecosystem_report" in selected
    assert "global_portfolio_risk_report" in selected


def test_final_report_contract_fails_instead_of_silently_dropping_a_stage():
    from research_track_contract import (
        REQUIRED_TOURNAMENT_REPORT_KEYS, select_complete_tournament_report,
    )

    source = {key: {} for key in REQUIRED_TOURNAMENT_REPORT_KEYS}
    source.pop("conditional_strategy_switching_replay")
    with pytest.raises(ValueError, match="research_tournament_report_incomplete"):
        select_complete_tournament_report(source)



def test_complete_spread_gate_accepts_verified_dukascopy_source():
    result = _spread_result()
    for symbol in PAIRS:
        result["reports"][symbol]["source"] = "historical_dukascopy_bid_ask_ticks"
        result["reports"][symbol]["provider"] = "Dukascopy"
        result["reports"][symbol]["provider_version"] = "dukascopy-node@1.52.0"
        result["reports"][symbol]["source_file_sha256"] = "a" * 64
        result["reports"][symbol]["provider_download_complete"] = True
    manifest = require_complete_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["passed"] is True



def test_complete_spread_gate_rejects_unverifiable_external_source_hash():
    result = _spread_result()
    for symbol in PAIRS:
        result["reports"][symbol].update({
            "source": "historical_dukascopy_bid_ask_ticks",
            "provider": "Dukascopy",
            "provider_version": "dukascopy-node@1.52.0",
            "source_file_sha256": "not-a-sha256",
            "provider_download_complete": True,
        })
    manifest = evaluate_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["per_symbol"]["EURUSD"]["reason"] == (
        "dukascopy_source_provenance_incomplete"
    )
    assert manifest["status"] == "BLOCKED"



def test_complete_spread_gate_rejects_external_bid_ask_count_mismatch():
    result = _spread_result()
    for symbol in PAIRS:
        result["reports"][symbol].update({
            "source": "historical_dukascopy_bid_ask_ticks",
            "provider": "Dukascopy",
            "provider_version": "dukascopy-node@1.52.0",
            "source_file_sha256": "a" * 64,
            "provider_download_complete": True,
            "bid_count": 500,
            "ask_count": 499,
        })
    manifest = evaluate_spread_coverage(
        result, required_symbols=PAIRS, minimum_paired_quotes=500,
    )
    assert manifest["per_symbol"]["EURUSD"]["reason"] == (
        "dukascopy_bid_ask_pair_count_mismatch"
    )
    assert manifest["status"] == "BLOCKED"
