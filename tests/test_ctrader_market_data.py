from ctrader_market_data import MAJOR_PAIRS, _normalise_symbol_name
from config import RESEARCH_CROSS_PAIRS, WATCH_SYMBOLS
from ctrader_spot_prices import _price_from_relative
from ctrader_auth import CTraderAuthError


def test_symbol_normalisation_handles_separator_variants():
    assert _normalise_symbol_name("EUR/USD") == "EURUSD"
    assert _normalise_symbol_name("eur-usd") == "EURUSD"


def test_locked_major_pair_execution_universe_remains_seven_pairs():
    assert MAJOR_PAIRS == (
        "EURUSD", "GBPUSD", "USDJPY", "USDCHF",
        "AUDUSD", "USDCAD", "NZDUSD",
    )


def test_four_crosses_are_added_to_research_watchlist_only():
    assert RESEARCH_CROSS_PAIRS == ("EURJPY", "GBPJPY", "EURGBP", "AUDJPY")
    assert all(pair in WATCH_SYMBOLS for pair in RESEARCH_CROSS_PAIRS)
    assert not set(RESEARCH_CROSS_PAIRS).intersection(MAJOR_PAIRS)


def test_relative_prices_are_scaled_and_rounded_to_broker_digits():
    assert _price_from_relative(108123, 5) == 1.08123
    assert _price_from_relative(10812, 4) == 0.1081


def test_relative_price_rejects_invalid_precision():
    import pytest
    with pytest.raises(CTraderAuthError):
        _price_from_relative(108123, -1)
    with pytest.raises(CTraderAuthError):
        _price_from_relative(108123, 11)


def test_gold_is_in_read_only_watchlist_but_not_fx_execution_universe():
    assert "XAUUSD" in WATCH_SYMBOLS
    assert "XAUUSD" not in MAJOR_PAIRS
