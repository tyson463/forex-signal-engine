import pytest

import m1_intrabar_candidate_builder as builder
from m1_intrabar_candidate_builder import calculate_completed_m1_atr
from m1_intrabar_engine import STRATEGY_VERSION
from order_ledger import make_client_order_id, make_signal_key


def fixture_inputs(now=1205.0):
    decision = {
        "mode": "DEMO",
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        "strategy_version": STRATEGY_VERSION,
        "signal": "BUY",
        "symbol": "EURUSD",
        "pip_size": 0.0001,
        "candle_timestamp": 1200,
        "candle_complete": False,
        "entry_reference": 1.1006,
        "observed_at_timestamp": 1205.0,
    }
    candle = {
        "symbol": "EURUSD",
        "timestamp": 1200,
        "open": 1.1000,
        "high": 1.1006,
        "low": 1.1000,
        "close": 1.1005,
        "complete": False,
    }
    quote = {
        "mode": "DEMO",
        "account_id": 123,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        "prices": [{
            "symbol": "EURUSD",
            "status": "available",
            "bid": 1.1005,
            "ask": 1.1006,
            "bid_received_at": now - 0.5,
            "ask_received_at": now - 0.5,
            "event_timestamp": 1205.0,
        }],
    }
    contract = {
        "mode": "DEMO",
        "account_id": 123,
        "account_classification_confirmed": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        "contract": {
            "symbol_name": "EURUSD",
            "digits": 5,
            "pip_position": 4,
            "symbol_id": 1,
            "quote_asset_id": 2,
        },
    }
    conversion = {
        "mode": "DEMO",
        "account_id": 123,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        "source_asset_id": 2,
        "deposit_asset_id": 3,
        "conversion_rate": 1.0,
        "quotes": [],
    }
    account = {
        "mode": "DEMO",
        "account_id": 123,
        "account_classification_confirmed": True,
        "trading_permission_confirmed": True,
        "live_trading_enabled": False,
        "token_trade_permission_confirmed": True,
        "daily_loss_status": "VERIFIED",
        "risk_ready": True,
        "equity": 10000,
        "balance": 10000,
        "daily_loss_pct": 0,
        "open_positions_count": 0,
        "deposit_asset_id": 3,
    }
    return decision, candle, quote, contract, conversion, account


def test_builder_revalidates_live_signal_and_returns_protected_research_preview(monkeypatch):
    captured = {}

    def fake_size(**kwargs):
        captured.update(kwargs)
        return {
            "approved_for_sizing": True,
            "volume_protocol_units": 1000,
            "risk_budget": 50.0,
            "estimated_stop_loss": 49.0,
            "reward_risk_ratio": 2.0,
        }

    monkeypatch.setattr(builder, "size_verified_demo_trade", fake_size)
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    result = builder.build_m1_intrabar_demo_candidate(
        decision=decision,
        current_candle=candle,
        atr=0.0005,
        quote_snapshot=quote,
        contract_response=contract,
        conversion_snapshot=conversion,
        account_state=account,
        now_timestamp=1205.5,
    )

    assert result["candidate"] is True
    assert result["signal"] == "BUY"
    assert result["entry_price"] == 1.1006
    assert result["stop_loss"] == 1.09995
    assert result["take_profit"] == 1.1019
    assert result["volume_protocol_units"] == 1000
    assert result["orders_submitted"] is False
    assert result["execution_enabled"] is False
    assert result["research_only"] is True
    assert result["live_trading_enabled"] is False
    assert result["client_order_id"].startswith("FSE-")
    assert captured["risk_pct"] == 0.5
    assert captured["spread_pips"] == pytest.approx(1.0)


def test_builder_rejects_signal_when_current_quote_reverses(monkeypatch):
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    quote["prices"][0]["bid"] = 1.0998
    quote["prices"][0]["ask"] = 1.0999
    with pytest.raises(builder.M1CandidateBuildError, match="no longer passes"):
        builder.build_m1_intrabar_demo_candidate(
            decision=decision,
            current_candle=candle,
            atr=0.0005,
            quote_snapshot=quote,
            contract_response=contract,
            conversion_snapshot=conversion,
            account_state=account,
            now_timestamp=1205.5,
        )


def test_builder_rejects_stale_or_mismatched_candle_and_live_flags():
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    candle["timestamp"] = 1260
    with pytest.raises(builder.M1CandidateBuildError, match="does not match"):
        builder.build_m1_intrabar_demo_candidate(
            decision=decision, current_candle=candle, atr=0.0005,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=1205.5,
        )

    decision, candle, quote, contract, conversion, account = fixture_inputs()
    decision["live_trading_enabled"] = True
    with pytest.raises(builder.M1CandidateBuildError, match="non-live"):
        builder.build_m1_intrabar_demo_candidate(
            decision=decision, current_candle=candle, atr=0.0005,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=1205.5,
        )


def test_builder_requires_fresh_quotes_and_verified_account_permissions():
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    quote["prices"][0]["bid_received_at"] = 1200.0
    quote["prices"][0]["ask_received_at"] = 1200.0
    with pytest.raises(builder.M1CandidateBuildError, match="freshness"):
        builder.build_m1_intrabar_demo_candidate(
            decision=decision, current_candle=candle, atr=0.0005,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=1205.5,
        )

    decision, candle, quote, contract, conversion, account = fixture_inputs()
    account["token_trade_permission_confirmed"] = False
    with pytest.raises(builder.M1CandidateBuildError, match="permissions"):
        builder.build_m1_intrabar_demo_candidate(
            decision=decision, current_candle=candle, atr=0.0005,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=1205.5,
        )



def test_builder_derives_outward_rounded_sell_protection_from_ask_exit_side(monkeypatch):
    monkeypatch.setattr(
        builder, "size_verified_demo_trade",
        lambda **_kwargs: {"approved_for_sizing": True, "volume_protocol_units": 1000},
    )
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    decision["signal"] = "SELL"
    decision["entry_reference"] = 1.0995
    candle.update({
        "open": 1.1000,
        "high": 1.1006,
        "low": 1.0994,
        "close": 1.0995,
    })
    quote["prices"][0]["bid"] = 1.0995
    quote["prices"][0]["ask"] = 1.0996
    result = builder.build_m1_intrabar_demo_candidate(
        decision=decision,
        current_candle=candle,
        atr=0.0005,
        quote_snapshot=quote,
        contract_response=contract,
        conversion_snapshot=conversion,
        account_state=account,
        now_timestamp=1205.5,
    )
    assert result["signal"] == "SELL"
    assert result["entry_price"] == 1.0995
    assert result["stop_loss"] == 1.10065
    assert result["take_profit"] == 1.0972
    assert result["orders_submitted"] is False



def test_order_request_builder_creates_protected_request_without_sending(monkeypatch):
    import ctrader_session

    captured = {}

    def fake_build(**kwargs):
        captured.update(kwargs)
        return "BUILT_REQUEST"

    monkeypatch.setattr(ctrader_session, "build_demo_market_order_request", fake_build)
    candidate = {
        "mode": "DEMO",
        "approved_for_sizing": True,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        "strategy_execution_enabled": False,
        "candidate": True,
        "strategy_version": STRATEGY_VERSION,
        "candle_timestamp": 1200,
        "signal": "BUY",
        "symbol": "EURUSD",
        "account_id": 123,
        "symbol_id": 1,
        "volume_protocol_units": 1000,
        "side": "BUY",
        "entry_price": 1.1006,
        "stop_loss": 1.0999,
        "take_profit": 1.1020,
        "client_order_id": "",
    }
    candidate["signal_key"] = make_signal_key(
        account_id=123, symbol="EURUSD", side="BUY",
        strategy_version=STRATEGY_VERSION,
        h4_timestamp=1200, h1_timestamp=1200, m15_timestamp=1200,
    )
    candidate["client_order_id"] = make_client_order_id(
        account_id=123, signal_key=candidate["signal_key"]
    )
    assert builder.build_m1_intrabar_order_request(candidate) == "BUILT_REQUEST"
    assert captured == {
        "account_id": 123,
        "symbol_id": 1,
        "side": "BUY",
        "volume": 1000,
        "entry_price": 1.1006,
        "stop_loss": 1.0999,
        "take_profit": 1.1020,
        "client_order_id": "FSE-test-id",
    }


def test_order_request_builder_rejects_any_non_demo_or_executable_preview():
    candidate = {
        "mode": "DEMO",
        "approved_for_sizing": True,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "live_trading_enabled": False,
        "strategy_execution_enabled": False,
        "candidate": True,
        "strategy_version": STRATEGY_VERSION,
        "candle_timestamp": 1200,
        "signal": "BUY",
        "symbol": "EURUSD",
        "account_id": 123,
        "symbol_id": 1,
        "volume_protocol_units": 1000,
        "side": "BUY",
        "entry_price": 1.1006,
        "stop_loss": 1.0999,
        "take_profit": 1.1020,
        "client_order_id": "",
    }
    candidate["signal_key"] = make_signal_key(
        account_id=123, symbol="EURUSD", side="BUY",
        strategy_version=STRATEGY_VERSION,
        h4_timestamp=1200, h1_timestamp=1200, m15_timestamp=1200,
    )
    candidate["client_order_id"] = make_client_order_id(
        account_id=123, signal_key=candidate["signal_key"]
    )
    for changes in (
        {"mode": "LIVE"},
        {"execution_enabled": True},
        {"live_trading_enabled": True},
        {"orders_submitted": True},
        {"strategy_execution_enabled": True},
        {"client_order_id": "FSE-other-candle"},
    ):
        with pytest.raises(builder.M1CandidateBuildError):
            builder.build_m1_intrabar_order_request({**candidate, **changes})



def test_atr_uses_only_consecutive_completed_m1_bars():
    candles = [
        {"timestamp": 1020, "open": 1.099, "high": 1.101, "low": 1.099, "close": 1.100, "complete": True},
        {"timestamp": 1080, "open": 1.100, "high": 1.102, "low": 1.099, "close": 1.101, "complete": True},
        {"timestamp": 1140, "open": 1.101, "high": 1.103, "low": 1.100, "close": 1.102, "complete": True},
        {"timestamp": 1200, "open": 1.102, "high": 1.104, "low": 1.101, "close": 1.103, "complete": True},
    ]
    assert calculate_completed_m1_atr(candles, period=3) == pytest.approx(0.003)


def test_atr_rejects_missing_or_incomplete_m1_bars():
    candles = [
        {"timestamp": 1020, "high": 1.101, "low": 1.099, "close": 1.100, "complete": True},
        {"timestamp": 1080, "high": 1.102, "low": 1.099, "close": 1.101, "complete": True},
        {"timestamp": 1200, "high": 1.104, "low": 1.101, "close": 1.103, "complete": True},
        {"timestamp": 1260, "high": 1.105, "low": 1.102, "close": 1.104, "complete": True},
    ]
    with pytest.raises(builder.M1CandidateBuildError, match="missing M1"):
        calculate_completed_m1_atr(candles, period=3)

    contiguous = [
        {"timestamp": 1020, "high": 1.101, "low": 1.099, "close": 1.100, "complete": True},
        {"timestamp": 1080, "high": 1.102, "low": 1.099, "close": 1.101, "complete": True},
        {"timestamp": 1140, "high": 1.103, "low": 1.100, "close": 1.102, "complete": True},
        {"timestamp": 1200, "high": 1.104, "low": 1.101, "close": 1.103, "complete": False},
    ]
    with pytest.raises(builder.M1CandidateBuildError, match="completed"):
        calculate_completed_m1_atr(contiguous, period=3)



def test_builder_fails_closed_when_demo_risk_engine_rejects_candidate(monkeypatch):
    def reject(**_kwargs):
        raise builder.DemoRiskError("daily loss limit reached")

    monkeypatch.setattr(builder, "size_verified_demo_trade", reject)
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    with pytest.raises(builder.M1CandidateBuildError, match="daily loss limit"):
        builder.build_m1_intrabar_demo_candidate(
            decision=decision,
            current_candle=candle,
            atr=0.0005,
            quote_snapshot=quote,
            contract_response=contract,
            conversion_snapshot=conversion,
            account_state=account,
            now_timestamp=1205.5,
        )



def test_session_preview_gathers_quote_contract_conversion_and_completed_atr(monkeypatch):
    decision, candle, quote, contract, conversion, account = fixture_inputs()
    contract["contract"]["quote_asset_id"] = 2
    captured = {}

    class FakeSession:
        account_id = 123

        def intrabar_candle_snapshot(self, *, symbol):
            assert symbol == "EURUSD"
            return candle

        def spot_snapshot(self, **kwargs):
            assert kwargs["account_id"] == 123
            assert kwargs["max_quote_age_seconds"] == 3.0
            return quote

        def contract_snapshot(self, **kwargs):
            assert kwargs == {"account_id": 123, "symbol": "EURUSD"}
            return contract

        def conversion_quotes(self, **kwargs):
            assert kwargs == {
                "account_id": 123, "source_asset_id": 2, "deposit_asset_id": 3,
            }
            return conversion

        def historical_candles(self, **kwargs):
            assert kwargs == {
                "account_id": 123, "symbol": "EURUSD", "period": "M1", "count": 200,
            }
            return {
                "candles": [
                    {
                        "timestamp": 300 + index * 60,
                        "high": 1.101,
                        "low": 1.099,
                        "close": 1.100,
                        "complete": True,
                    }
                    for index in range(15)
                ]
            }

    def fake_build(**kwargs):
        captured.update(kwargs)
        return {"preview": True}

    monkeypatch.setattr(builder, "build_m1_intrabar_demo_candidate", fake_build)
    result = builder.build_m1_intrabar_demo_candidate_from_session(
        session=FakeSession(),
        decision=decision,
        account_state=account,
        now_timestamp=1205.5,
    )
    assert result == {"preview": True}
    assert captured["atr"] == pytest.approx(0.002)
    assert captured["current_candle"] == candle
    assert captured["account_state"] is account


def test_session_preview_rejects_account_mismatch_before_any_read():
    decision, _candle, _quote, _contract, _conversion, account = fixture_inputs()

    class WrongSession:
        account_id = 999

    with pytest.raises(builder.M1CandidateBuildError, match="IDs do not match"):
        builder.build_m1_intrabar_demo_candidate_from_session(
            session=WrongSession(), decision=decision, account_state=account
        )
