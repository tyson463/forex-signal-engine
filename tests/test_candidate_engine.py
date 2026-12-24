import pytest

from candidate_engine import CandidateError, build_demo_candidate


def fixtures():
    features = {
        "H4": {"ema50": 1.11, "ema200": 1.10, "last_timestamp": 85_500},
        "H1": {"ema50": 1.11, "ema200": 1.10, "last_timestamp": 96_300},
        "M15": {
            "ema50": 1.11, "ema200": 1.10, "rsi14": 60,
            "atr14": 0.002, "last_close": 1.1120,
            "market_structure": {"direction": "BULLISH", "previous_high": 1.115, "previous_low": 1.085, "recent_high": 1.12, "recent_low": 1.09},
            "feature_version": "ohlc-features-0.1", "last_timestamp": 99_000,
        },
    }
    quote = {
        "mode": "DEMO", "account_id": 99,
        "prices": [{
            "symbol": "EURUSD", "status": "available",
            "bid": 1.1119, "ask": 1.1120, "event_timestamp": 1_000_000, "bid_timestamp": 1_000_000, "ask_timestamp": 1_000_000, "bid_received_at": 100_000, "ask_received_at": 100_000,
        }],
    }
    contract = {
        "mode": "DEMO", "contract": {
            "symbol_id": 1, "symbol_name": "EURUSD", "digits": 5,
            "base_asset_id": 1, "quote_asset_id": 2,
            "pip_position": 4, "min_volume": 1000,
            "max_volume": 10_000_000, "step_volume": 1000,
            "short_selling_enabled": True, "trading_mode": 0,
            "volume_unit": "ctrader_protocol_cents", "commission": 0, "precise_trading_commission_rate": 0, "min_commission": 0, "precise_min_commission": 0, "pnl_conversion_fee_rate": 0,
        },
    }
    conversion = {
        "mode": "DEMO", "account_id": 99, "source_asset_id": 2,
        "deposit_asset_id": 2, "conversion_rate": 1.0, "quotes": [], "same_currency": True,
    }
    account = {
        "mode": "DEMO", "account_id": 99, "deposit_asset_id": 2,
        "account_classification_confirmed": True,
        "trading_permission_confirmed": True, "token_trade_permission_confirmed": True, "daily_loss_status": "VERIFIED",
        "risk_ready": True, "daily_loss_pct": 0.1,
        "balance": 10_000, "equity": 10_000,
        "open_positions_count": 0, "open_positions": [],
    }
    return features, quote, contract, conversion, account


def test_candidate_engine_builds_a_sized_demo_candidate_without_orders():
    features, quote, contract, conversion, account = fixtures()
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is True
    assert result["signal"] == "BUY"
    assert result["orders_submitted"] is False
    assert result["strategy_research"]["research_only"] is True
    assert result["strategy_research"]["orders_submitted"] is False
    assert result["strategy_research"]["execution_enabled"] is False
    assert result["volume_protocol_units"] > 0
    assert result["estimated_stop_loss"] <= result["risk_budget"]
    assert result["reward_risk_ratio"] >= 2


def test_candidate_engine_returns_wait_without_a_confluent_signal():
    features, quote, contract, conversion, account = fixtures()
    features["H1"] = {"ema50": 1.09, "ema200": 1.10, "last_timestamp": 96_300}
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is False
    assert result["signal"] == "WAIT"
    assert result["orders_submitted"] is False
    assert result["strategy_research"]["research_only"] is True


def test_candidate_engine_allows_independent_aligned_breakout_when_generic_mtf_score_is_watch():
    features, quote, contract, conversion, account = fixtures()
    features["M15"]["market_structure"]["direction"] = "RANGE"
    features["M15"]["market_structure"]["previous_high"] = 1.115
    features["M15"]["last_close"] = 1.1158
    features["M15"]["rsi14"] = 75  # Generic trend momentum gate must fail; breakout gate must still qualify.
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is True
    assert result["signal"] == "BUY"
    assert any("Independent completed-bar breakout" in reason for reason in result["reasons"])
    assert result["orders_submitted"] is False


def test_candidate_engine_rejects_stale_quote_and_wrong_account():
    features, quote, contract, conversion, account = fixtures()
    with pytest.raises(CandidateError, match="stale"):
        build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_100,
        )
    features, quote, contract, conversion, account = fixtures()
    quote["account_id"] = 100
    with pytest.raises(CandidateError, match="same account"):
        build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_000,
        )


def test_candidate_engine_blocks_duplicate_symbol_position():
    features, quote, contract, conversion, account = fixtures()
    account["open_positions"] = [{"symbol_id": 1}]
    with pytest.raises(CandidateError, match="already exists"):
        build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_000,
        )


def test_completed_candle_age_uses_bar_close_timestamp():
    from candidate_engine import completed_candle_age_seconds

    # A broker timestamp is the M15 bar-open time; the candle closes 15 minutes later.
    assert completed_candle_age_seconds(
        {"last_timestamp": 1_000}, "M15", 2_800,
    ) == 900
    assert completed_candle_age_seconds(
        {"last_timestamp": 1_000}, "M15", 1_900,
    ) == 0


def test_candidate_engine_rejects_stale_timeframe_features():
    features, quote, contract, conversion, account = fixtures()
    features["M15"]["last_timestamp"] = 1
    quote["prices"][0]["event_timestamp"] = 2_800_000
    quote["prices"][0]["bid_timestamp"] = 2_800_000
    quote["prices"][0]["ask_timestamp"] = 2_800_000
    quote["prices"][0]["bid_received_at"] = 100_000
    quote["prices"][0]["ask_received_at"] = 100_000
    with pytest.raises(CandidateError, match="M15 completed candle data is stale") as exc_info:
        build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_000,
        )
    assert "age_seconds=99099.0" in str(exc_info.value)
    assert "max_age_seconds=1800.0" in str(exc_info.value)


def test_candidate_engine_rounds_jpy_protection_to_broker_tick():
    features, quote, contract, conversion, account = fixtures()
    contract["contract"].update({
        "symbol_id": 2, "symbol_name": "USDJPY",
        "base_asset_id": 4, "quote_asset_id": 3,
        "digits": 3, "pip_position": 2,
    })
    quote["prices"][0].update({
        "symbol": "USDJPY", "bid": 150.000, "ask": 150.010,
        "event_timestamp": 1_000_000, "bid_timestamp": 1_000_000, "ask_timestamp": 1_000_000,
    })
    conversion.update({"source_asset_id": 3, "deposit_asset_id": 3, "conversion_rate": 1.0, "same_currency": True})
    account.update({"deposit_asset_id": 3})
    features["H4"].update({"ema50": 150.0, "ema200": 149.9})
    features["H1"].update({"ema50": 150.0, "ema200": 149.9})
    features["M15"].update({
        "ema50": 150.0, "ema200": 149.9,
        "atr14": 0.2, "last_close": 150.0,
        "market_structure": {"direction": "BULLISH", "previous_high": 150.3, "previous_low": 149.5, "recent_high": 150.4, "recent_low": 149.6},
    })
    result = build_demo_candidate(
        symbol="USDJPY", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is True
    assert result["digits"] == 3
    assert result["stop_loss"] == pytest.approx(149.579)
    assert result["take_profit"] == pytest.approx(150.872)
    assert result["estimated_stop_loss"] <= result["risk_budget"]


def test_candidate_engine_rejects_one_stale_side_even_when_other_side_is_fresh():
    features, quote, contract, conversion, account = fixtures()
    quote["prices"][0]["bid_received_at"] = 900
    with pytest.raises(CandidateError, match="bid or ask quote is stale"):
        build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_000,
        )


def test_candidate_engine_rejects_conversion_quotes_that_age_during_pipeline():
    features, quote, contract, conversion, account = fixtures()
    conversion.update({
        "same_currency": False,
        "retrieved_at": "1970-01-01T00:15:00+00:00",
        "quotes": [{"age_seconds": 10}],
    })
    with pytest.raises(CandidateError, match="conversion quotes became stale"):
        build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_000,
        )



def test_candidate_engine_still_rejects_mtf_score_below_risk_review_threshold():
    features, quote, contract, conversion, account = fixtures()
    features["M15"]["market_structure"]["direction"] = "RANGE"
    features["M15"]["rsi14"] = 45  # MTF score falls below the 70-point threshold.
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is False
    assert result["signal"] == "WAIT"
    assert result["score"] == 65
    assert result["orders_submitted"] is False


def test_candidate_engine_does_not_let_research_extension_filter_veto_strong_mtf_setup():
    features, quote, contract, conversion, account = fixtures()
    features["M15"]["rsi14"] = 45  # Structure supplies the MTF confirmation.
    features["M15"]["last_close"] = 1.114  # Research strategy sees >1.5 ATR extension.
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is True
    assert result["signal"] == "BUY"
    assert result["score"] == 85
    assert result["strategy_research"]["research_only"] is True
    assert result["strategy_research"]["selected_signal"] == "WAIT"
    assert result["orders_submitted"] is False


def test_candidate_engine_blocks_gold_until_broker_ounces_units_are_verified():
    features, quote, contract, conversion, account = fixtures()
    with pytest.raises(CandidateError, match="Only configured DEMO execution symbols"):
        build_demo_candidate(
            symbol="XAUUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=100_000,
        )


def test_execution_symbol_rotation_covers_all_configured_fx_majors_in_seven_ticks():
    from config import EXECUTION_SYMBOLS, execution_symbol_for_tick

    first_cycle = [execution_symbol_for_tick(tick) for tick in range(len(EXECUTION_SYMBOLS))]
    second_cycle = [
        execution_symbol_for_tick(tick + len(EXECUTION_SYMBOLS))
        for tick in range(len(EXECUTION_SYMBOLS))
    ]
    assert len(first_cycle) == 7
    assert set(first_cycle) == set(EXECUTION_SYMBOLS)
    assert second_cycle == first_cycle


@pytest.mark.parametrize("invalid_tick", [-1, True, 1.5, "3"])
def test_execution_symbol_rotation_rejects_invalid_tick(invalid_tick):
    from config import execution_symbol_for_tick

    with pytest.raises(ValueError):
        execution_symbol_for_tick(invalid_tick)



def test_candidate_engine_allows_m15_pullback_only_when_momentum_and_structure_confirm():
    features, quote, contract, conversion, account = fixtures()
    # H4/H1 remain bullish; M15 EMA temporarily turns bearish, while RSI and
    # completed market structure still confirm the higher-timeframe BUY.
    features["M15"]["ema50"] = 1.09
    features["M15"]["ema200"] = 1.10

    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account, now_timestamp=100_000,
    )

    assert result["candidate"] is True
    assert result["signal"] == "BUY"
    assert result["score"] == 85
    assert result["orders_submitted"] is False


def test_candidate_engine_keeps_m15_conflict_blocked_without_both_confirmations():
    features, quote, contract, conversion, account = fixtures()
    features["M15"]["ema50"] = 1.09
    features["M15"]["ema200"] = 1.10
    features["M15"]["market_structure"]["direction"] = "RANGE"

    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account, now_timestamp=100_000,
    )

    assert result["candidate"] is False
    assert result["signal"] == "WAIT"
    assert result["orders_submitted"] is False



def test_research_only_candidate_bypasses_daily_risk_sizing_and_conversion_requirements():
    features, quote, contract, conversion, account = fixtures()
    account["daily_loss_status"] = "LIMIT_REACHED"
    account["risk_ready"] = False
    account["open_positions"] = [{"symbol_id": 1}]
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=None, account_state=account,
        now_timestamp=100_000, research_only=True,
    )
    assert result["candidate"] is True
    assert result["signal"] == "BUY"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert "volume_protocol_units" not in result


def test_candidate_engine_uses_local_receive_time_when_broker_last_update_is_old():
    features, quote, contract, conversion, account = fixtures()
    # cTrader's event timestamp can legitimately be old during a quiet market;
    # a newly received subscribed snapshot is still current market data.
    quote["prices"][0]["bid_timestamp"] = 100_000
    quote["prices"][0]["ask_timestamp"] = 100_000
    result = build_demo_candidate(
        symbol="EURUSD", features_by_timeframe=features,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=100_000,
    )
    assert result["candidate"] is True
    assert result["quote_age_seconds"] == 0
    assert result["orders_submitted"] is False


@pytest.mark.parametrize(
    ("h1_close_age", "should_reject"),
    [(7200.0, False), (7204.6, True)],
)
def test_h1_freshness_is_measured_from_completed_bar_close(h1_close_age, should_reject):
    features, quote, contract, conversion, account = fixtures()
    now = 100_000.0
    # cTrader last_timestamp is the bar OPEN; H1 close is one hour later.
    features["H1"]["last_timestamp"] = now - 3600 - h1_close_age

    if should_reject:
        with pytest.raises(CandidateError, match="H1 completed candle data is stale") as exc_info:
            build_demo_candidate(
                symbol="EURUSD", features_by_timeframe=features,
                quote_snapshot=quote, contract_response=contract,
                conversion_snapshot=conversion, account_state=account,
                now_timestamp=now,
            )
        assert "age_seconds=7204.6" in str(exc_info.value)
    else:
        result = build_demo_candidate(
            symbol="EURUSD", features_by_timeframe=features,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=now,
        )
        assert result["candidate"] is True
