import pytest

from research_dataset import build_clustered_markout_dataset


def row(ts, *, symbol="EURUSD", side="BUY", outcome=1.0, regime="TREND"):
    return {
        "symbol": symbol,
        "strategy_version": "strategy-a",
        "side": side,
        "candle_timestamp": ts,
        "outcome_15m_pips": outcome,
        "decision_context": {"direction_assessment": {"market_regime": regime}},
    }


def test_collapses_overlapping_minute_markouts_into_horizon_clusters():
    result = build_clustered_markout_dataset([
        row(900, outcome=2.0), row(960, outcome=4.0), row(1020, outcome=-1.0),
        row(1800, outcome=3.0),
    ])
    assert result["raw_observation_count"] == 4
    assert result["independent_cluster_count"] == 2
    first = result["rows"][0]
    assert first["observations_collapsed"] == 3
    assert first["net_pips"] == pytest.approx(5.0 / 3.0)
    assert first["independence_group"].endswith("|900")


def test_clusters_are_separated_by_symbol_side_strategy_and_regime():
    result = build_clustered_markout_dataset([
        row(900, symbol="EURUSD", side="BUY", regime="TREND"),
        row(901, symbol="EURUSD", side="SELL", regime="TREND"),
        row(902, symbol="GBPUSD", side="BUY", regime="TREND"),
        row(903, symbol="EURUSD", side="BUY", regime="RANGE"),
    ])
    assert result["independent_cluster_count"] == 4
    assert len({item["independence_group"] for item in result["rows"]}) == 4


def test_unresolved_outcomes_are_not_training_labels():
    result = build_clustered_markout_dataset([
        row(900, outcome=None), row(960, outcome=2.0),
    ])
    assert result["resolved_observation_count"] == 1
    assert result["rows"][0]["observations_collapsed"] == 1


def test_four_hour_labels_cannot_be_clustered_in_smaller_windows():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([], horizon="4h", cluster_seconds=3600)


def test_invalid_or_nonfinite_observations_are_rejected():
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(900, outcome=float("nan"))])
    with pytest.raises(ValueError):
        build_clustered_markout_dataset([row(0)])
