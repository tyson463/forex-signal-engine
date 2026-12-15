import pytest

from conversion_chain import ConversionChainError, validate_conversion_chain


class LightSymbol:
    def __init__(self, symbolId, symbolName, baseAssetId, quoteAssetId):
        self.symbolId = symbolId
        self.symbolName = symbolName
        self.baseAssetId = baseAssetId
        self.quoteAssetId = quoteAssetId


def test_accepts_broker_ordered_multi_leg_chain():
    chain = validate_conversion_chain(
        [
            LightSymbol(7, "EURUSD", 1, 2),
            LightSymbol(8, "USDJPY", 2, 3),
        ],
        first_asset_id=1, last_asset_id=3,
    )
    assert [item["direction"] for item in chain] == [
        "BASE_TO_QUOTE", "BASE_TO_QUOTE"
    ]


def test_accepts_reverse_leg():
    chain = validate_conversion_chain(
        [LightSymbol(9, "USDJPY", 2, 3)],
        first_asset_id=3, last_asset_id=2,
    )
    assert chain[0]["direction"] == "QUOTE_TO_BASE"


def test_rejects_disconnected_chain_and_wrong_endpoint():
    with pytest.raises(ConversionChainError):
        validate_conversion_chain(
            [LightSymbol(7, "EURUSD", 1, 2), LightSymbol(8, "AUDJPY", 4, 3)],
            first_asset_id=1, last_asset_id=3,
        )


def test_rejects_duplicate_symbol_and_empty_chain():
    symbol = LightSymbol(7, "EURUSD", 1, 2)
    with pytest.raises(ConversionChainError):
        validate_conversion_chain([symbol, symbol], first_asset_id=1, last_asset_id=2)
    with pytest.raises(ConversionChainError):
        validate_conversion_chain([], first_asset_id=1, last_asset_id=2)

def test_rejects_missing_asset_metadata():
    class Incomplete:
        symbolId = 5
        symbolName = "EURUSD"
        baseAssetId = 1

    with pytest.raises(ConversionChainError):
        validate_conversion_chain([Incomplete()], first_asset_id=1, last_asset_id=2)


def test_conversion_chain_rejects_asset_cycles():
    symbols = [
        LightSymbol(1, "EURUSD", 1, 2),
        LightSymbol(2, "USDEUR", 2, 1),
        LightSymbol(3, "EURJPY", 1, 3),
    ]
    with pytest.raises(ConversionChainError, match="cycle"):
        validate_conversion_chain(symbols, first_asset_id=1, last_asset_id=3)
