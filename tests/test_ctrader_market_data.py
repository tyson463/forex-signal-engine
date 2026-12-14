from ctrader_market_data import MAJOR_PAIRS, _normalise_symbol_name


def test_symbol_normalisation_handles_separator_variants():
    assert _normalise_symbol_name("EUR/USD") == "EURUSD"
    assert _normalise_symbol_name("eur-usd") == "EURUSD"


def test_locked_major_pair_universe_contains_seven_pairs():
    assert MAJOR_PAIRS == (
        "EURUSD", "GBPUSD", "USDJPY", "USDCHF",
        "AUDUSD", "USDCAD", "NZDUSD",
    )
