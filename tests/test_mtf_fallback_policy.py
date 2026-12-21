from mtf_fallback_policy import select_mtf_fallback_symbol, should_run_mtf_fallback


def test_ambiguous_or_filled_m1_symbol_does_not_block_other_pairs():
    result = {
        "signals": 2,
        "decisions": [
            {"symbol": "AUDUSD", "signal": "SELL", "execution": {
                "status": "UNKNOWN", "orders_submitted": None,
            }},
            {"symbol": "NZDUSD", "signal": "BUY", "execution": {
                "status": "FILLED", "orders_submitted": True,
            }},
        ],
    }
    # Tick 4 normally selects AUDUSD; it rotates to the next eligible pair.
    assert select_mtf_fallback_symbol(result, 4) == "USDCAD"
    assert should_run_mtf_fallback(
        result, "ALLOW_DEMO", enabled=True, fallback_symbol="USDCAD",
    )


def test_confirmed_rejection_does_not_block_its_symbol():
    result = {
        "signals": 1,
        "decisions": [
            {"symbol": "AUDUSD", "signal": "SELL", "execution": {
                "status": "REJECTED", "orders_submitted": True,
            }},
        ],
    }
    assert select_mtf_fallback_symbol(result, 4) == "AUDUSD"


def test_ambiguous_outcome_blocks_only_its_symbol():
    result = {
        "signals": 1,
        "decisions": [
            {"symbol": "AUDUSD", "signal": "SELL", "execution": {
                "status": "UNKNOWN", "orders_submitted": None,
            }},
        ],
    }
    assert select_mtf_fallback_symbol(result, 4) == "USDCAD"


def test_fallback_still_requires_demo_gate_and_enabled_switch():
    result = {"signals": 1, "decisions": []}
    assert not should_run_mtf_fallback(
        result, "BLOCK", enabled=True, fallback_symbol="EURUSD",
    )
    assert not should_run_mtf_fallback(
        result, "ALLOW_DEMO", enabled=False, fallback_symbol="EURUSD",
    )
