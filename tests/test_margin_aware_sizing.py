import pytest

from ctrader_expected_margin import (
    candidate_margin_volumes,
    select_margin_compatible_volume,
)


def test_candidate_margin_volumes_are_descending_and_step_aligned():
    volumes = candidate_margin_volumes(10000, 1000, 1000)

    assert volumes[0] == 10000
    assert volumes[-1] == 1000
    assert volumes == sorted(set(volumes), reverse=True)
    assert all(value >= 1000 and value % 1000 == 0 for value in volumes)


def test_margin_selector_chooses_largest_buy_volume_with_reserve():
    result = select_margin_compatible_volume(
        margins=[
            {"volume": 10000, "buy_margin": 90, "sell_margin": 10},
            {"volume": 8000, "buy_margin": 60, "sell_margin": 8},
            {"volume": 5000, "buy_margin": 35, "sell_margin": 5},
        ],
        side="BUY",
        free_margin=80,
        reserve_fraction=0.25,
    )

    assert result["volume"] == 8000
    assert result["required_margin"] == 60
    assert result["margin_limit"] == 60


def test_margin_selector_uses_sell_margin_for_sell_side():
    result = select_margin_compatible_volume(
        margins=[
            {"volume": 10000, "buy_margin": 20, "sell_margin": 90},
            {"volume": 5000, "buy_margin": 10, "sell_margin": 35},
        ],
        side="SELL",
        free_margin=80,
        reserve_fraction=0.25,
    )

    assert result["volume"] == 5000
    assert result["required_margin"] == 35


def test_margin_selector_blocks_when_minimum_does_not_fit():
    result = select_margin_compatible_volume(
        margins=[
            {"volume": 1000, "buy_margin": 70, "sell_margin": 70},
        ],
        side="BUY",
        free_margin=80,
        reserve_fraction=0.25,
    )

    assert result is None


def test_candidate_margin_volumes_reject_invalid_broker_steps():
    with pytest.raises(ValueError):
        candidate_margin_volumes(9500, 1000, 1000)



def test_margin_selector_preserves_half_of_free_margin_when_configured():
    result = select_margin_compatible_volume(
        margins=[
            {"volume": 10000, "buy_margin": 60, "sell_margin": 60},
            {"volume": 7000, "buy_margin": 40, "sell_margin": 40},
            {"volume": 4000, "buy_margin": 20, "sell_margin": 20},
        ],
        side="BUY",
        free_margin=80,
        reserve_fraction=0.50,
    )
    assert result["volume"] == 7000
    assert result["required_margin"] == 40
    assert result["margin_limit"] == 40
