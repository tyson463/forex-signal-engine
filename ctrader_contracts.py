"""Strict parser for cTrader symbol contract metadata.

This module only validates broker-returned metadata. It does not infer pip value,
account-currency conversion, trading-session availability, or submit orders.
"""
from __future__ import annotations


class ContractMetadataError(ValueError):
    """Raised when the broker contract cannot be proven safe to use."""


def _required_int(message, field: str) -> int:
    try:
        if not message.HasField(field):
            raise ContractMetadataError(f"Broker contract field {field} is missing.")
        value = int(getattr(message, field))
    except (AttributeError, TypeError, ValueError) as exc:
        if isinstance(exc, ContractMetadataError):
            raise
        raise ContractMetadataError(f"Broker contract field {field} is invalid.") from exc
    return value


def _optional_int(message, field: str):
    try:
        if not message.HasField(field):
            return None
        return int(getattr(message, field))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ContractMetadataError(f"Broker contract field {field} is invalid.") from exc


def _optional_string(message, field: str):
    try:
        if not message.HasField(field):
            return None
        value = str(getattr(message, field) or "").strip()
        return value or None
    except ValueError as exc:
        # Some generated cTrader protobuf versions omit optional fields such as
        # measurementUnits. Treat an unknown field as unavailable metadata.
        # Instrument-specific safety checks (notably XAUUSD ounces) still fail
        # closed when the required value is absent.
        descriptor = getattr(message, "DESCRIPTOR", None)
        fields = getattr(descriptor, "fields_by_name", {}) if descriptor else {}
        field_descriptor = fields.get(field)
        if field_descriptor is None:
            return None
        if not getattr(field_descriptor, "has_presence", True):
            value = str(getattr(message, field, "") or "").strip()
            return value or None
        raise ContractMetadataError(f"Broker contract field {field} is invalid.") from exc
    except (AttributeError, TypeError) as exc:
        raise ContractMetadataError(f"Broker contract field {field} is invalid.") from exc


def parse_symbol_contract(light_symbol, full_symbol, *, expected_symbol_id: int) -> dict:
    """Validate matching light/full cTrader symbol records and return raw limits.

    cTrader symbol volume limits are expressed in protocol volume cents. The
    caller must not treat this result as an account-currency pip-value estimate.
    """
    if isinstance(expected_symbol_id, bool) or not isinstance(expected_symbol_id, int) or expected_symbol_id <= 0:
        raise ContractMetadataError("A positive expected symbol ID is required.")

    light_id = _required_int(light_symbol, "symbolId")
    full_id = _required_int(full_symbol, "symbolId")
    if light_id != expected_symbol_id or full_id != expected_symbol_id:
        raise ContractMetadataError("Broker symbol metadata does not match the requested symbol.")

    name = str(getattr(light_symbol, "symbolName", "") or "").strip()
    if not name:
        raise ContractMetadataError("Broker symbol name is unavailable.")
    if light_symbol.HasField("enabled") and not bool(light_symbol.enabled):
        raise ContractMetadataError("Broker reports this symbol as disabled.")

    base_asset_id = _required_int(light_symbol, "baseAssetId")
    quote_asset_id = _required_int(light_symbol, "quoteAssetId")
    digits = _required_int(full_symbol, "digits")
    pip_position = _required_int(full_symbol, "pipPosition")
    min_volume = _required_int(full_symbol, "minVolume")
    max_volume = _required_int(full_symbol, "maxVolume")
    step_volume = _required_int(full_symbol, "stepVolume")
    commission = _optional_int(full_symbol, "commission")
    commission_type = _optional_int(full_symbol, "commissionType")
    precise_commission_rate = _optional_int(full_symbol, "preciseTradingCommissionRate")
    min_commission = _optional_int(full_symbol, "minCommission")
    precise_min_commission = _optional_int(full_symbol, "preciseMinCommission")
    pnl_conversion_fee_rate = _optional_int(full_symbol, "pnlConversionFeeRate")
    lot_size = _optional_int(full_symbol, "lotSize")
    measurement_units = _optional_string(full_symbol, "measurementUnits")

    if base_asset_id <= 0 or quote_asset_id <= 0 or base_asset_id == quote_asset_id:
        raise ContractMetadataError("Broker base/quote asset metadata is invalid.")
    if not 2 <= digits <= 10 or not 1 <= pip_position <= digits:
        raise ContractMetadataError("Broker price precision metadata is invalid.")
    if min_volume <= 0 or max_volume < min_volume or step_volume <= 0:
        raise ContractMetadataError("Broker volume limits are invalid.")
    if min_volume % step_volume:
        raise ContractMetadataError("Broker minimum volume is not aligned to its volume step.")

    if not full_symbol.HasField("enableShortSelling"):
        raise ContractMetadataError("Broker short-selling permission is unavailable.")
    if not full_symbol.HasField("tradingMode"):
        raise ContractMetadataError("Broker trading mode is unavailable.")

    # XAUUSD is a metal CFD: never treat an unknown unit as a standard FX asset.
    if "".join(ch for ch in name.upper() if ch.isalpha()) == "XAUUSD":
        accepted_units = {"OZ", "OUNCE", "OUNCES", "TROY OZ", "TROY OUNCE", "TROY OUNCES"}
        if lot_size is None or lot_size <= 0:
            raise ContractMetadataError("Gold broker contract field lotSize is missing or invalid.")
        if measurement_units is None or measurement_units.upper() not in accepted_units:
            raise ContractMetadataError("Gold broker contract measurementUnits must identify ounces.")

    return {
        "symbol_id": full_id,
        "symbol_name": name,
        "base_asset_id": base_asset_id,
        "quote_asset_id": quote_asset_id,
        "digits": digits,
        "pip_position": pip_position,
        "min_volume": min_volume,
        "max_volume": max_volume,
        "step_volume": step_volume,
        "short_selling_enabled": bool(full_symbol.enableShortSelling),
        "trading_mode": int(full_symbol.tradingMode),
        "commission": commission,
        "commission_type": commission_type,
        "precise_trading_commission_rate": precise_commission_rate,
        "min_commission": min_commission,
        "precise_min_commission": precise_min_commission,
        "pnl_conversion_fee_rate": pnl_conversion_fee_rate,
        "lot_size": lot_size,
        "measurement_units": measurement_units,
        "volume_unit": "ctrader_protocol_cents",
        "account_currency_loss_per_volume_unit": None,
        "risk_sizing_ready": False,
    }
