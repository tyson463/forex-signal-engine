from config import EXECUTION_SYMBOLS, MAJOR_PAIRS, RESEARCH_CROSS_PAIRS, RESEARCH_SYMBOLS


def test_research_universe_covers_all_eleven_fx_pairs():
    assert len(RESEARCH_SYMBOLS) == 11
    assert RESEARCH_SYMBOLS == MAJOR_PAIRS + RESEARCH_CROSS_PAIRS
    assert len(set(RESEARCH_SYMBOLS)) == len(RESEARCH_SYMBOLS)


def test_research_crosses_do_not_expand_execution_allowlist():
    assert EXECUTION_SYMBOLS == MAJOR_PAIRS
    assert set(RESEARCH_CROSS_PAIRS).isdisjoint(EXECUTION_SYMBOLS)
    assert set(RESEARCH_CROSS_PAIRS).issubset(RESEARCH_SYMBOLS)


def test_research_universe_contains_expected_crosses():
    assert RESEARCH_CROSS_PAIRS == ("EURJPY", "GBPJPY", "EURGBP", "AUDJPY")
