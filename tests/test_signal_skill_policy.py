import pytest

from signal_skill_policy import evaluate_engine_directional_skill


def test_insufficient_hourly_blocks_do_not_claim_model_skill():
    rows = [{"chosen_pips": 2.0, "opposite_pips": 0.0, "signals": 4}] * 47
    result = evaluate_engine_directional_skill(rows)
    assert result["status"] == "INSUFFICIENT_SAMPLE"
    assert result["skill_assessment"] == "UNPROVEN"
    assert result["execution_enabled"] is False
    assert result["signal_count_impact"] == 0


def test_positive_model_edge_requires_99_percent_interval_and_material_mean():
    rows = [{"chosen_pips": 3.0, "opposite_pips": 0.0, "signals": 2}] * 60
    result = evaluate_engine_directional_skill(rows)
    assert result["status"] == "CLEAR_POSITIVE_MODEL_EDGE"
    assert result["skill_assessment"] == "POSITIVE"
    assert result["confidence_interval_pips"][0] > 0
    assert result["signals"] == 120


def test_negative_model_edge_is_reported_not_automatically_reversed():
    rows = [{"chosen_pips": -1.0, "opposite_pips": 2.0, "signals": 1}] * 60
    result = evaluate_engine_directional_skill(rows)
    assert result["status"] == "CLEAR_NEGATIVE_MODEL_EDGE"
    assert result["skill_assessment"] == "NEGATIVE"
    assert result["execution_enabled"] is False


def test_mixed_results_do_not_claim_edge():
    rows = [{"chosen_pips": 2.0, "opposite_pips": 0.0, "signals": 1},
            {"chosen_pips": -2.0, "opposite_pips": 0.0, "signals": 1}] * 30
    result = evaluate_engine_directional_skill(rows)
    assert result["status"] == "NO_CLEAR_MODEL_EDGE"
    assert result["skill_assessment"] == "UNPROVEN"


def test_small_but_consistent_edge_fails_materiality_floor():
    rows = [{"chosen_pips": 0.5, "opposite_pips": 0.0, "signals": 1}] * 60
    assert evaluate_engine_directional_skill(rows)["status"] == "NO_CLEAR_MODEL_EDGE"


@pytest.mark.parametrize("rows", [None, {}, [None], [{"chosen_pips": 1.0}],
                                  [{"chosen_pips": float("nan"), "opposite_pips": 0.0}]])
def test_invalid_pairs_are_rejected(rows):
    with pytest.raises(ValueError):
        evaluate_engine_directional_skill(rows)
