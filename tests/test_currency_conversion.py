import pytest

from currency_conversion import (
    ConversionQuote, CurrencyConversionError, conversion_rate,
)


def test_direct_base_to_quote_uses_bid():
    rate = conversion_rate(
        source_asset_id=1, target_asset_id=2,
        quotes=[ConversionQuote(10, 1, 2, 1.1000, 1.1002, 1.0)],
    )
    assert rate == pytest.approx(1.1000)


def test_reverse_quote_to_base_uses_inverse_ask():
    rate = conversion_rate(
        source_asset_id=2, target_asset_id=1,
        quotes=[ConversionQuote(10, 1, 2, 1.1000, 1.1002, 1.0)],
    )
    assert rate == pytest.approx(1 / 1.1002)


def test_multi_leg_conversion_uses_conservative_sides():
    rate = conversion_rate(
        source_asset_id=1, target_asset_id=3,
        quotes=[
            ConversionQuote(10, 1, 2, 2.0, 2.1, 1.0),
            ConversionQuote(11, 2, 3, 3.0, 3.1, 1.0),
        ],
    )
    assert rate == pytest.approx(6.0)


def test_rejects_stale_or_crossed_quotes():
    with pytest.raises(CurrencyConversionError):
        conversion_rate(
            source_asset_id=1, target_asset_id=2,
            quotes=[ConversionQuote(10, 1, 2, 1.1, 1.2, 31.0)],
        )
    with pytest.raises(CurrencyConversionError):
        conversion_rate(
            source_asset_id=1, target_asset_id=2,
            quotes=[ConversionQuote(10, 1, 2, 1.2, 1.1, 1.0)],
        )


def test_rejects_duplicate_symbol_and_missing_path():
    q = ConversionQuote(10, 1, 2, 1.1, 1.2, 1.0)
    with pytest.raises(CurrencyConversionError):
        conversion_rate(source_asset_id=1, target_asset_id=2, quotes=[q, q])
    with pytest.raises(CurrencyConversionError):
        conversion_rate(source_asset_id=1, target_asset_id=3, quotes=[q])


def test_same_currency_is_one():
    assert conversion_rate(source_asset_id=4, target_asset_id=4, quotes=[]) == 1.0
