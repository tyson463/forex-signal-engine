import pytest
from decimal import Decimal

from position_sizing import (
    PositionSizingError, calculate_protocol_volume,
    calculate_fx_loss_per_protocol_volume_unit,
)


def test_sizes_down_to_broker_step_and_stays_inside_budget():
    result = calculate_protocol_volume(
        risk_budget="50", loss_per_volume_unit="0.002",
        min_volume=1000, max_volume=100000, volume_step=100,
    )
    assert result.volume == 25000
    assert result.estimated_stop_loss == Decimal("50.000")


def test_caps_at_broker_maximum():
    result = calculate_protocol_volume(
        risk_budget=500, loss_per_volume_unit="0.001",
        min_volume=100, max_volume=5000, volume_step=100,
    )
    assert result.volume == 5000
    assert result.estimated_stop_loss == Decimal("5.000")


def test_rejects_minimum_volume_that_breaks_budget():
    with pytest.raises(PositionSizingError):
        calculate_protocol_volume(
            risk_budget="0.99", loss_per_volume_unit="0.01",
            min_volume=100, max_volume=10000, volume_step=100,
        )


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), True, None])
def test_rejects_invalid_loss_coefficient(value):
    with pytest.raises(PositionSizingError):
        calculate_protocol_volume(
            risk_budget=50, loss_per_volume_unit=value,
            min_volume=100, max_volume=10000, volume_step=100,
        )


def test_rejects_fractional_or_inconsistent_broker_limits():
    with pytest.raises(PositionSizingError):
        calculate_protocol_volume(
            risk_budget=50, loss_per_volume_unit="0.001",
            min_volume=100, max_volume=10000, volume_step=30,
        )


def test_fx_loss_per_protocol_volume_unit_uses_quote_conversion():
    loss = calculate_fx_loss_per_protocol_volume_unit(
        entry_price="1.1000", stop_price="1.0950",
        quote_to_deposit_rate="0.90",
    )
    assert loss == Decimal("0.000045000")
