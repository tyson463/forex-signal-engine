from app import _should_run_mtf_demo_fallback


def test_unresolved_intents_on_other_symbols_do_not_disable_mtf_fallback():
    assert _should_run_mtf_demo_fallback(
        {"signals": 0}, "ALLOW_DEMO", 5, enabled=True,
    )


def test_mtf_fallback_still_requires_enabled_gate_and_zero_m1_signals():
    assert not _should_run_mtf_demo_fallback(
        {"signals": 0}, "BLOCK", 0, enabled=True,
    )
    assert not _should_run_mtf_demo_fallback(
        {"signals": 1}, "ALLOW_DEMO", 0, enabled=True,
    )
    assert not _should_run_mtf_demo_fallback(
        {"signals": 0}, "ALLOW_DEMO", 0, enabled=False,
    )



def test_mtf_fallback_runs_after_definitive_m1_not_sent_result():
    assert _should_run_mtf_demo_fallback(
        {
            "signals": 1,
            "decisions": [{
                "signal": "BUY", "duplicate": False,
                "execution": {"status": "NOT_SENT", "orders_submitted": False},
            }],
        },
        "ALLOW_DEMO", 5, enabled=True,
    )


def test_mtf_fallback_runs_after_broker_rejection_but_not_ambiguous_send():
    rejected = {
        "signals": 1,
        "decisions": [{
            "signal": "SELL", "duplicate": False,
            "execution": {"status": "REJECTED", "orders_submitted": True},
        }],
    }
    ambiguous = {
        "signals": 1,
        "decisions": [{
            "signal": "SELL", "duplicate": False,
            "execution": {"status": "UNKNOWN", "orders_submitted": None},
        }],
    }
    filled = {
        "signals": 1,
        "decisions": [{
            "signal": "BUY", "duplicate": False,
            "execution": {"status": "FILLED_AND_PROTECTED", "orders_submitted": True},
        }],
    }
    assert _should_run_mtf_demo_fallback(rejected, "ALLOW_DEMO", 5, enabled=True)
    assert not _should_run_mtf_demo_fallback(ambiguous, "ALLOW_DEMO", 5, enabled=True)
    assert not _should_run_mtf_demo_fallback(filled, "ALLOW_DEMO", 5, enabled=True)
