import pytest

from ctrader_contracts import ContractMetadataError, parse_symbol_contract


class Proto:
    def __init__(self, **values):
        self.__dict__.update(values)

    def HasField(self, name):
        return name in self.__dict__ and self.__dict__[name] is not None


def pair():
    light = Proto(
        symbolId=1, symbolName="EURUSD", enabled=True,
        baseAssetId=2, quoteAssetId=1,
    )
    full = Proto(
        symbolId=1, digits=5, pipPosition=4,
        minVolume=100, maxVolume=1000000, stepVolume=100,
        enableShortSelling=True, tradingMode=0, lotSize=10000000,
        measurementUnits="EUR",
    )
    return light, full


def test_parses_complete_matching_contract_without_claiming_risk_ready():
    light, full = pair()
    result = parse_symbol_contract(light, full, expected_symbol_id=1)
    assert result["symbol_name"] == "EURUSD"
    assert result["min_volume"] == 100
    assert result["step_volume"] == 100
    assert result["lot_size"] == 10000000
    assert result["measurement_units"] == "EUR"
    assert result["risk_sizing_ready"] is False
    assert result["account_currency_loss_per_volume_unit"] is None


def test_rejects_mismatched_symbol_ids():
    light, full = pair()
    full.symbolId = 2
    with pytest.raises(ContractMetadataError):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_rejects_missing_volume_step():
    light, full = pair()
    del full.stepVolume
    with pytest.raises(ContractMetadataError):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_rejects_disabled_symbol():
    light, full = pair()
    light.enabled = False
    with pytest.raises(ContractMetadataError):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_rejects_missing_short_permission_or_trading_mode():
    light, full = pair()
    del full.enableShortSelling
    with pytest.raises(ContractMetadataError):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_rejects_inconsistent_volume_step():
    light, full = pair()
    full.minVolume = 101
    with pytest.raises(ContractMetadataError):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_parses_precise_broker_commission_and_conversion_fee_metadata():
    light, full = pair()
    full.commission = 0
    full.commissionType = 1
    full.preciseTradingCommissionRate = 0
    full.minCommission = 0
    full.preciseMinCommission = 0
    full.pnlConversionFeeRate = 0
    result = parse_symbol_contract(light, full, expected_symbol_id=1)
    assert result["commission"] == 0
    assert result["commission_type"] == 1
    assert result["precise_trading_commission_rate"] == 0
    assert result["pnl_conversion_fee_rate"] == 0


def test_gold_contract_preserves_broker_lot_size_and_measurement_units():
    light, full = pair()
    light.symbolName = "XAUUSD"
    full.lotSize = 10000
    full.measurementUnits = "OZ"
    result = parse_symbol_contract(light, full, expected_symbol_id=1)
    assert result["symbol_name"] == "XAUUSD"
    assert result["lot_size"] == 10000
    assert result["measurement_units"] == "OZ"
    assert result["risk_sizing_ready"] is False


def test_gold_contract_rejects_missing_lot_size():
    light, full = pair()
    light.symbolName = "XAUUSD"
    full.lotSize = 0
    full.measurementUnits = "OZ"
    with pytest.raises(ContractMetadataError, match="lotSize"):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_gold_contract_rejects_non_ounce_measurement_units():
    light, full = pair()
    light.symbolName = "XAUUSD"
    full.lotSize = 10000
    full.measurementUnits = "GRAMS"
    with pytest.raises(ContractMetadataError, match="measurementUnits"):
        parse_symbol_contract(light, full, expected_symbol_id=1)


def test_gold_contract_accepts_verified_ounce_measurement_units():
    light, full = pair()
    light.symbolName = "XAUUSD"
    full.lotSize = 10000
    full.measurementUnits = "TROY OUNCE"
    result = parse_symbol_contract(light, full, expected_symbol_id=1)
    assert result["lot_size"] == 10000
    assert result["measurement_units"] == "TROY OUNCE"


def test_unknown_optional_measurement_units_field_is_unavailable_for_fx():
    light, full = pair()
    original_has_field = full.HasField

    def has_field(name):
        if name == "measurementUnits":
            raise ValueError("unknown field")
        return original_has_field(name)

    full.HasField = has_field
    result = parse_symbol_contract(light, full, expected_symbol_id=1)
    assert result["measurement_units"] is None


def test_gold_still_fails_closed_when_measurement_units_field_is_unavailable():
    light, full = pair()
    light.symbolName = "XAUUSD"
    full.lotSize = 10000
    original_has_field = full.HasField

    def has_field(name):
        if name == "measurementUnits":
            raise ValueError("unknown field")
        return original_has_field(name)

    full.HasField = has_field
    with pytest.raises(ContractMetadataError, match="measurementUnits"):
        parse_symbol_contract(light, full, expected_symbol_id=1)
