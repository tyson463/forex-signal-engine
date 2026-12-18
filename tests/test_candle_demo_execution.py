from candle_demo_execution import execute_completed_candle


def test_non_entry_candle_decision_never_fetches_account_or_submits():
    def forbidden():
        raise AssertionError("token provider must not be called for WAIT")

    result = execute_completed_candle(
        decision={"signal": "WAIT", "symbol": "EURUSD"},
        account_id=123, token_provider=forbidden,
        db_connect=forbidden,
    )
    assert result == {
        "status": "SKIPPED",
        "reason": "not_an_entry_signal",
        "orders_submitted": False,
    }
