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
