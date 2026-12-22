import pytest

from research_dataset import build_clustered_markout_dataset, evaluate_clustered_markouts


def row(ts, *, symbol="EURUSD", side="BUY", outcome=1.0, regime="TREND", version="strategy-a"):
    return {
        "symbol": symbol,
        "strategy_version": version,
        "side": side,
        "candle_timestamp": ts,
        "outcome_15m_pips": outcome,
        "decision_context": {"direction_assessment": {"market_regime": regime}},
    }


def test_greedily_removes_overlapping_forward_labels():
    result = build_clustered_markout_dataset([
        row(900, outcome=2.0), row(960, outcome=4.0), row(1020, outcome=-1.0),
        row(1800, outcome=3.0),
    ])
    assert result["raw_observation_count"] == 4
    assert result["independent_sample_count"] == 2
    assert [item["entry_timestamp"] for item in result["rows"]] == [900, 1800]
    assert result["rows"][0]["net_pips"] == 2.0


def test_samples_are_separated_by_pair_side_and_regime_changes_do_not_duplicate_time():
    result = build_clustered_markout_dataset([
        row(900), row(901, side="SELL"), row(902, symbol="GBPUSD"),
        row(903, regime="RANGE"),
    ])
    # Regime changes do not make overlapping labels independent.
    assert result["independent_sample_count"] == 3


def test_same_timestamp_group_id_aligns_competing_strategy_versions():
    result = build_clustered_markout_dataset([
        row(900, version="strategy-a"), row(900, version="strategy-b", outcome=-1.0),
    ])
    assert len(result["rows"]) == 2
    assert result["rows"][0]["independence_group"] == result["rows"][1]["independence_group"]


def test_unresolved_outcomes_are_not_training_labels():
    result = build_clustered_markout_dataset([row(900, outcome=None), row(960, outcome=2.0)])
    assert result["independent_sample_count"] == 1


def test_four_hour_labels_cannot_be_spaced_in_smaller_windows():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([], horizon="4h", cluster_seconds=3600)


def test_invalid_or_nonfinite_observations_are_rejected():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(900, outcome=float("nan"))])
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(0)])


def test_adapter_returns_tournament_and_wait_when_sample_is_too_small():
    result = evaluate_clustered_markouts([row(900), row(1800)], min_trades=30)
    assert result["dataset"]["independent_sample_count"] == 2
    assert result["tournament"]["groups"][0]["trade_count"] == 2
    assert result["selector"]["strategy_by_regime"] == {}
    assert result["orders_submitted"] is False


def test_overlapping_observations_do_not_double_count_across_regime_labels():
    result = build_clustered_markout_dataset([
        row(900, regime="TREND"), row(960, regime="RANGE"),
        row(1800, regime="TREND"),
    ])
    assert [item["entry_timestamp"] for item in result["rows"]] == [900, 1800]


def test_paired_dataset_uses_only_shared_market_moments():
    from research_dataset import build_paired_strategy_dataset

    result = build_paired_strategy_dataset([
        row(900, version="strategy-a", outcome=1.0),
        row(900, version="strategy-b", outcome=-1.0),
        row(1800, version="strategy-a", outcome=2.0),
        row(2700, version="strategy-b", outcome=3.0),
    ])
    assert result["paired_market_moments"] == 1
    assert result["independent_sample_count"] == 2
    assert {item["strategy"] for item in result["rows"]} == {"strategy-a", "strategy-b"}
    assert {item["entry_timestamp"] for item in result["rows"]} == {900}


def test_paired_dataset_requires_matching_regime_and_deduplicates_strategy_rows():
    from research_dataset import build_paired_strategy_dataset

    result = build_paired_strategy_dataset([
        row(900, version="strategy-a", regime="TREND"),
        row(900, version="strategy-b", regime="RANGE"),
        row(1800, version="strategy-a"),
        row(1800, version="strategy-a"),
        row(1800, version="strategy-b"),
    ])
    assert result["paired_market_moments"] == 1
    assert result["independent_sample_count"] == 2
