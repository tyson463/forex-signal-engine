import pytest

from research_dataset import build_clustered_markout_dataset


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
    assert result["rows"][1]["net_pips"] == 3.0


def test_samples_are_separated_by_symbol_side_strategy_and_regime():
    result = build_clustered_markout_dataset([
        row(900, symbol="EURUSD", side="BUY", regime="TREND"),
        row(901, symbol="EURUSD", side="SELL", regime="TREND"),
        row(902, symbol="GBPUSD", side="BUY", regime="TREND"),
        row(903, symbol="EURUSD", side="BUY", regime="RANGE"),
    ])
    assert result["independent_sample_count"] == 4
    assert len({item["independence_group"] for item in result["rows"]}) == 4


def test_same_timestamp_group_id_aligns_competing_strategy_versions():
    result = build_clustered_markout_dataset([
        row(900, version="strategy-a"), row(900, version="strategy-b", outcome=-1.0),
    ])
    assert len(result["rows"]) == 2
    assert result["rows"][0]["independence_group"] == result["rows"][1]["independence_group"]


def test_unresolved_outcomes_are_not_training_labels():
    result = build_clustered_markout_dataset([row(900, outcome=None), row(960, outcome=2.0)])
    assert result["independent_sample_count"] == 1
    assert result["rows"][0]["entry_timestamp"] == 960


def test_four_hour_labels_cannot_be_spaced_in_smaller_windows():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([], horizon="4h", cluster_seconds=3600)


def test_invalid_or_nonfinite_observations_are_rejected():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(900, outcome=float("nan"))])
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(0)])
