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



def _fresh_history_fixture(*, milliseconds=False):
    base = 1_700_000_000
    rows = []
    for index in range(20):
        stamp = base + index * 60
        close = 1.1000 + index * 0.0001
        row = {
            "timestamp": stamp * (1000 if milliseconds else 1),
            "open": close - 0.00005,
            "high": close + 0.00010,
            "low": close - 0.00015,
            "close": close,
            "complete": True,
        }
        rows.append(row)
    return rows, base + 19 * 60 + 60 + 10


def test_fresh_m1_context_uses_newest_closed_bar_and_normalizes_milliseconds():
    from candle_demo_execution import _fresh_completed_m1_context

    rows, now = _fresh_history_fixture(milliseconds=True)
    candle, atr, age = _fresh_completed_m1_context(
        {"candles": rows}, now_timestamp=now,
    )
    assert candle["timestamp"] == rows[-1]["timestamp"] / 1000
    assert atr > 0
    assert age == 10


def test_fresh_m1_context_fails_closed_when_latest_completed_bar_is_stale():
    import pytest
    from candle_demo_execution import (
        CandleExecutionPipelineError, _fresh_completed_m1_context,
    )

    rows, now = _fresh_history_fixture()
    with pytest.raises(CandleExecutionPipelineError, match="stale"):
        _fresh_completed_m1_context(
            {"candles": rows}, now_timestamp=now + 91,
        )


def test_fresh_refresh_preserves_original_trigger_candle_when_still_fresh():
    from candle_demo_execution import _fresh_completed_m1_context

    rows, now = _fresh_history_fixture()
    original_stamp = rows[-2]["timestamp"]
    candle, atr, age = _fresh_completed_m1_context(
        {"candles": rows}, now_timestamp=now,
        preferred_candle_timestamp=original_stamp,
    )

    assert candle["timestamp"] == original_stamp
    assert age == 70
    assert atr > 0


def test_fresh_refresh_uses_newest_candle_when_original_trigger_is_too_old():
    from candle_demo_execution import _fresh_completed_m1_context

    rows, now = _fresh_history_fixture()
    now += 30
    original_stamp = rows[-2]["timestamp"]
    candle, atr, age = _fresh_completed_m1_context(
        {"candles": rows}, now_timestamp=now,
        preferred_candle_timestamp=original_stamp,
    )

    assert candle["timestamp"] == rows[-1]["timestamp"]
    assert age == 40
    assert atr > 0




def test_refreshed_direction_assessment_uses_exact_execution_candle_and_no_future_bars(monkeypatch):
    from candle_demo_execution import _assess_refreshed_direction

    base = 1_800_000_000
    rows = []
    for index in range(70):
        close = 1.1000 + index * 0.00001
        rows.append({
            "timestamp": (base + index * 60) * 1000,
            "open": close - 0.00002,
            "high": close + 0.00003,
            "low": close - 0.00003,
            "close": close,
            "complete": True,
        })
    target = base + 64 * 60
    captured = {}

    def fake_assess(candles):
        captured["candles"] = candles
        return {"status": "ASSESSED", "preferred_side": "BUY", "score": 66}

    monkeypatch.setattr("candle_demo_execution.assess_direction", fake_assess)
    result = _assess_refreshed_direction(
        {"candles": rows}, candle_timestamp=target,
        now_timestamp=base + 70 * 60,
    )

    assert result["status"] == "ASSESSED"
    assert len(captured["candles"]) == 65
    assert captured["candles"][-1]["timestamp"] == target
    assert all(row["timestamp"] <= target for row in captured["candles"])


def test_refreshed_direction_assessment_rejects_missing_execution_candle():
    import pytest
    from candle_demo_execution import (
        CandleExecutionPipelineError, _assess_refreshed_direction,
    )

    rows, now = _fresh_history_fixture()
    with pytest.raises(CandleExecutionPipelineError, match="exact execution candle"):
        _assess_refreshed_direction(
            {"candles": rows}, candle_timestamp=now + 10,
            now_timestamp=now + 100,
        )



def test_preferred_execution_candle_atr_excludes_later_completed_bars():
    from candle_demo_execution import _fresh_completed_m1_context
    from candle_shadow_evaluator import calculate_atr

    rows, now = _fresh_history_fixture()
    preferred = rows[-2]["timestamp"]
    # A large completed candle after the selected trigger must not inflate
    # the ATR used to size the earlier, still-fresh execution candle.
    rows[-1]["high"] += 0.0100
    rows[-1]["low"] -= 0.0100

    candle, atr, age = _fresh_completed_m1_context(
        {"candles": rows}, now_timestamp=now,
        preferred_candle_timestamp=preferred,
    )

    expected = calculate_atr(rows[:-1], period=14)
    assert candle["timestamp"] == preferred
    assert atr == expected
    assert age == 70


def test_daily_risk_snapshot_logs_verified_breakdown(caplog):
    import logging
    from candle_demo_execution import _log_daily_risk_snapshot

    daily = {
        "daily_loss_status": "VERIFIED",
        "daily_loss_pct": 1.6,
        "daily_pnl": -16.0,
        "day_start_balance": 1000.0,
        "realized_pnl": -12.0,
        "unrealized_pnl": -4.0,
        "cashflow_adjustment": 0.0,
    }
    with caplog.at_level(logging.INFO, logger="candle-demo-execution"):
        _log_daily_risk_snapshot("EURUSD", daily)

    message = caplog.text
    assert "CANDLE_DAILY_RISK" in message
    assert "symbol=EURUSD" in message
    assert "daily_loss_pct=1.600000" in message
    assert "limit_pct=1.500000" in message
    assert "realized_pnl=-12.00" in message
    assert "unrealized_pnl=-4.00" in message


def test_execution_audit_uses_fresh_candidate_side_and_preserves_scan_signal():
    from candle_demo_execution import _execution_signal_audit_fields

    audit = _execution_signal_audit_fields(
        {"signal": "SELL", "candle_timestamp": 100},
        {
            "signal": "BUY", "side": "BUY", "candle_timestamp": 160,
            "direction_selection": {"reason": "fresh_candle_recomputed"},
            "entry_price": 1.2500, "stop_loss": 1.2480, "take_profit": 1.2540,
            "volume_protocol_units": 500000,
        },
    )
    assert audit["signal"] == "BUY"
    assert audit["side"] == "BUY"
    assert audit["scan_signal"] == "SELL"
    assert audit["scan_candle_timestamp"] == 100
    assert audit["executed_candle_timestamp"] == 160
    assert audit["planned_entry_price"] == 1.2500
    assert audit["planned_stop_loss_price"] == 1.2480
    assert audit["planned_take_profit_price"] == 1.2540
    assert audit["planned_volume_protocol_units"] == 500000


def test_execution_audit_rejects_candidate_signal_side_disagreement():
    from candle_demo_execution import (
        CandleExecutionPipelineError, _execution_signal_audit_fields,
    )

    try:
        _execution_signal_audit_fields(
            {"signal": "BUY"},
            {"signal": "BUY", "side": "SELL"},
        )
    except CandleExecutionPipelineError as exc:
        assert "signal and execution side disagree" in str(exc)
    else:
        raise AssertionError("mismatched candidate must not be sent")
