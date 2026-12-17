"""Fail-closed, broker-agnostic DEMO position sizing.

The caller must supply loss_per_volume_unit calculated from verified broker
contract metadata and account-currency conversion. This module deliberately
does not guess pip value, lot size, or currency conversion.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_FLOOR


class PositionSizingError(ValueError):
    """Raised when safe position size cannot be established."""


@dataclass(frozen=True)
class PositionSize:
    volume: int
    estimated_stop_loss: Decimal
    risk_budget: Decimal


def _positive_decimal(name, value):
    if isinstance(value, bool):
        raise PositionSizingError(f"{name} must be a finite positive number.")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PositionSizingError(f"{name} must be a finite positive number.") from exc
    if not result.is_finite() or result <= 0:
        raise PositionSizingError(f"{name} must be a finite positive number.")
    return result


def calculate_protocol_volume(
    *,
    risk_budget,
    loss_per_volume_unit,
    min_volume,
    max_volume,
    volume_step,
) -> PositionSize:
    """Size cTrader protocol volume while never exceeding the risk budget.

    All volume arguments use the broker's integer protocol-volume scale
    (cTrader represents 0.01 underlying units per volume unit). The loss
    coefficient must be the account-currency loss at the stop for exactly
    one protocol-volume unit, including the correct symbol contract and
    currency conversion. Unknown or approximate coefficients must not be used.
    """
    budget = _positive_decimal("risk_budget", risk_budget)
    unit_loss = _positive_decimal("loss_per_volume_unit", loss_per_volume_unit)
    minimum = _positive_decimal("min_volume", min_volume)
    maximum = _positive_decimal("max_volume", max_volume)
    step = _positive_decimal("volume_step", volume_step)

    if any(x != x.to_integral_value() for x in (minimum, maximum, step)):
        raise PositionSizingError("Broker volume limits must be integer protocol units.")
    minimum, maximum, step = int(minimum), int(maximum), int(step)
    if minimum > maximum or minimum % step or maximum < minimum:
        raise PositionSizingError("Broker volume limits or step are inconsistent.")

    raw = int((budget / unit_loss).to_integral_value(rounding=ROUND_FLOOR))
    volume = min(raw - (raw % step), maximum - (maximum % step))
    if volume < minimum:
        raise PositionSizingError("Minimum broker volume would exceed the risk budget.")

    estimated_loss = unit_loss * volume
    if estimated_loss > budget:
        raise PositionSizingError("Calculated volume exceeds the risk budget.")
    return PositionSize(
        volume=volume,
        estimated_stop_loss=estimated_loss,
        risk_budget=budget,
    )


def calculate_asset_loss_per_protocol_volume_unit(*, entry_price, stop_price, quote_to_deposit_rate):
    """Return account-currency stop loss per protocol unit for a verified base asset.

    cTrader protocol volume is expressed in hundredths of the symbol's base
    asset units. For metals, callers must also validate broker lotSize and
    measurementUnits before using this coefficient.
    """
    entry = _positive_decimal("entry price", entry_price)
    stop = _positive_decimal("stop price", stop_price)
    conversion = _positive_decimal("quote-to-deposit conversion rate", quote_to_deposit_rate)
    price_distance = abs(entry - stop)
    if price_distance <= 0:
        raise PositionSizingError("Stop distance must be positive.")
    loss = price_distance * Decimal("0.01") * conversion
    if not loss.is_finite() or loss <= 0:
        raise PositionSizingError("Calculated per-unit stop loss is invalid.")
    return loss


def calculate_fx_loss_per_protocol_volume_unit(*, entry_price, stop_price, quote_to_deposit_rate):
    """Return deposit-currency loss for one cTrader protocol volume unit.

    cTrader FX volume is represented in hundredths of a unit. This helper is
    deliberately FX-only: it must not be used for CFDs, metals, indices, or
    symbols whose contract definition is not a standard base/quote FX pair.
    """
    return calculate_asset_loss_per_protocol_volume_unit(
        entry_price=entry_price, stop_price=stop_price,
        quote_to_deposit_rate=quote_to_deposit_rate,
    )
