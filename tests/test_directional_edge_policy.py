import pytest

from directional_edge_policy import evaluate_paired_direction_edge


def test_insufficient_hourly_blocks_never_claim_a_directional_edge():
    rows = [{"buy_pips": 2.0, "sell_pips": -1.0}] * 47
    result = evaluate_paired_direction_edge(rows)
    assert result["status"] == "INSUFFICIENT_SAMPLE"
    assert result["preferred_side"] is None
    assert result["execution_enabled"] is False
    assert result["signal_count_impact"] == 0


def test_clear_buy_edge_requires_material_mean_and_99_percent_interval():
    rows = [{"buy_pips": 3.0, "sell_pips": 0.0}] * 60
    result = evaluate_paired_direction_edge(rows)
    assert result["status"] == "CLEAR_BUY_EDGE"
    assert result["preferred_side"] == "BUY"
    assert result["confidence_interval_buy_minus_sell_pips"][0] > 0
    assert result["research_only"] is True
    assert result["execution_enabled"] is False


def test_clear_sell_edge_is_symmetric():
    rows = [{"buy_pips": -1.0, "sell_pips": 2.0}] * 60
    result = evaluate_paired_direction_edge(rows)
    assert result["status"] == "CLEAR_SELL_EDGE"
    assert result["preferred_side"] == "SELL"


def test_no_clear_edge_when_confidence_interval_crosses_zero():
    rows = [
        {"buy_pips": 2.0, "sell_pips": 0.0},
        {"buy_pips": -2.0, "sell_pips": 0.0},
    ] * 30
    result = evaluate_paired_direction_edge(rows)
    assert result["status"] == "NO_CLEAR_EDGE"
    assert result["preferred_side"] is None


def test_small_but_consistent_edge_does_not_pass_materiality_floor():
    rows = [{"buy_pips": 0.5, "sell_pips": 0.0}] * 60
    result = evaluate_paired_direction_edge(rows)
    assert result["status"] == "NO_CLEAR_EDGE"
    assert result["preferred_side"] is None


@pytest.mark.parametrize("rows", [None, {}, [None], [{"buy_pips": 1.0}], [{"buy_pips": float("nan"), "sell_pips": 0.0}]])
def test_invalid_pairs_are_rejected(rows):
    with pytest.raises(ValueError):
        evaluate_paired_direction_edge(rows)
