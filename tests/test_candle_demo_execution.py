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



def test_no_candidate_result_preserves_fresh_quote_rejection_reason():
    from candle_demo_execution import _no_candidate_execution_result

    result = _no_candidate_execution_result(
        "USDCAD",
        {
            "candidate": False,
            "decision": {
                "signal": "WAIT",
                "reason": "Bid/ask quote is stale or timestamped in the future.",
                "cost_status": "BLOCKED",
                "spread_pips": 2.4,
                "candle_age_seconds": 62.0,
            },
        },
    )
    assert result["status"] == "NO_CANDIDATE"
    assert result["reason"] == "Bid/ask quote is stale or timestamped in the future."
    assert result["orders_submitted"] is False
    assert result["submission_state"] == "NOT_SENT"
    assert result["retry_allowed"] is True
    assert result["spread_pips"] == 2.4



def test_independent_broker_reads_are_fetched_concurrently():
    from threading import Barrier
    from candle_demo_execution import _fetch_concurrently

    barrier = Barrier(3)

    def first():
        barrier.wait(timeout=2)
        return "account"

    def second():
        barrier.wait(timeout=2)
        return "contract"

    def third():
        barrier.wait(timeout=2)
        return "daily_history"

    assert _fetch_concurrently(first, second, third) == (
        "account", "contract", "daily_history",
    )
