import pytest

from candle_candidate_engine import build_demo_candle_candidate, CandleCandidateError
from demo_risk import DemoRiskError


def _base(signal="BUY"):
    candle = {
        "timestamp": 1_800_000_000, "open": 1.1000, "high": 1.1020,
        "low": 1.0990, "close": 1.1018, "complete": True,
    }
    quote = {
        "mode": "DEMO", "account_id": 123,
        "prices": [{
            "symbol": "EURUSD", "status": "available",
            "bid": 1.1017, "ask": 1.1018,
            "bid_timestamp": 1_800_000_000_000,
            "ask_timestamp": 1_800_000_000_000,
        }],
    }
    contract = {
        "mode": "DEMO",
        "contract": {
            "symbol_name": "EURUSD", "symbol_id": 1, "digits": 5,
            "pip_position": 4, "quote_asset_id": 2, "base_asset_id": 1,
            "volume_unit": "ctrader_protocol_cents",
            "commission": 0, "precise_trading_commission_rate": 0,
            "min_commission": 0, "precise_min_commission": 0,
            "pnl_conversion_fee_rate": 0, "trading_mode": 0,
            "short_selling_enabled": True, "min_volume": 100,
            "max_volume": 100000, "step_volume": 100,
        },
    }
    conversion = {
        "mode": "DEMO", "source_asset_id": 2,
        "deposit_asset_id": 2, "conversion_rate": 1,
        "same_currency": True, "quotes": [],
    }
    account = {
        "mode": "DEMO", "account_id": 123, "deposit_asset_id": 2,
        "account_classification_confirmed": True,
        "trading_permission_confirmed": True,
        "token_trade_permission_confirmed": True,
        "daily_loss_status": "VERIFIED", "risk_ready": True,
        "equity": 1000, "balance": 1000, "daily_loss_pct": 0,
        "open_positions_count": 0, "open_positions": [],
    }
    return candle, quote, contract, conversion, account


def test_wait_signal_never_builds_an_order_candidate(monkeypatch):
    from candle_candidate_engine import evaluate_candle_opportunity

    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "WAIT", "reason": "weak impulse"},
    )
    candle, quote, contract, conversion, account = _base()
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
    )
    assert result["candidate"] is False
    assert result["orders_submitted"] is False
    assert result["signal"] == "WAIT"


def test_strong_single_candle_builds_stably_identified_demo_candidate(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "BUY", "strategy_version": "single-candle-impulse-0.1"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        },
    )
    candle, quote, contract, conversion, account = _base()
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
    )
    assert result["candidate"] is True
    assert result["signal"] == result["side"] == "BUY"
    assert result["stop_loss"] < candle["low"]
    assert result["take_profit"] > result["entry_price"]
    assert result["signal_key"]
    assert result["client_order_id"].startswith("FSE-")
    assert result["orders_submitted"] is False
    assert result["execution_enabled"] is False



def test_rounded_stop_geometry_keeps_reward_risk_at_or_above_two(monkeypatch):
    captured = {}

    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "BUY", "strategy_version": "single-candle-impulse-0.1"},
    )

    def capture_sizing(**kwargs):
        captured.update(kwargs)
        return {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        }

    monkeypatch.setattr("candle_candidate_engine.size_verified_demo_trade", capture_sizing)
    candle, quote, contract, conversion, account = _base()
    candle["low"] = 1.098926  # Produces a non-tick-aligned raw stop before rounding.

    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.0001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
    )

    risk = result["entry_price"] - result["stop_loss"]
    reward = result["take_profit"] - result["entry_price"]
    assert reward / risk >= 2.0
    assert captured["take_profit"] == result["take_profit"]
    assert result["orders_submitted"] is False


def test_reward_risk_rejection_includes_exact_candidate_geometry(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "SELL", "strategy_version": "single-candle-impulse-0.1"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: (_ for _ in ()).throw(
            DemoRiskError("Risk checks rejected the setup: Reward-to-risk ratio is below the configured minimum.")
        ),
    )
    candle, quote, contract, conversion, account = _base()
    with pytest.raises(CandleCandidateError, match=r"observed_rr=.*required_rr=2\.0000") as error:
        build_demo_candle_candidate(
            symbol="EURUSD", candle=candle, atr=0.001,
            quote_snapshot=quote, contract_response=contract,
            conversion_snapshot=conversion, account_state=account,
            now_timestamp=1_800_000_001,
        )
    assert "entry=" in str(error.value)
    assert "stop=" in str(error.value)
    assert "target=" in str(error.value)


def test_fresh_local_receive_time_overrides_old_broker_price_update_timestamp(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "BUY", "strategy_version": "single-candle-impulse-0.1"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        },
    )
    candle, quote, contract, conversion, account = _base()
    quote["prices"][0]["bid_timestamp"] = 1_799_999_000_000
    quote["prices"][0]["ask_timestamp"] = 1_799_999_000_000
    quote["prices"][0]["bid_received_at"] = 1_800_000_000.5
    quote["prices"][0]["ask_received_at"] = 1_800_000_000.5

    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
    )

    assert result["candidate"] is True
    assert result["quote_age_seconds"] == pytest.approx(0.5)


def test_received_quote_timestamps_are_forwarded_to_signal_evaluator_in_seconds(monkeypatch):
    captured = {}
    def evaluate(**kwargs):
        captured.update(kwargs)
        return {"signal": "WAIT", "reason": "test"}

    monkeypatch.setattr("candle_candidate_engine.evaluate_candle_opportunity", evaluate)
    candle, quote, contract, conversion, account = _base()
    quote["prices"][0]["bid_received_at"] = 1_800_000_000.25
    quote["prices"][0]["ask_received_at"] = 1_800_000_000.50

    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
    )

    assert result["candidate"] is False
    assert captured["bid_timestamp"] == 1_800_000_000.25
    assert captured["ask_timestamp"] == 1_800_000_000.50
    assert captured["now_timestamp"] == 1_800_000_001



def test_same_candle_strong_direction_consensus_corrects_impulse_side(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "SELL", "strategy_version": "single-candle-direction-consensus-0.2"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        },
    )
    candle, quote, contract, conversion, account = _base()
    assessment = {
        "status": "ASSESSED", "preferred_side": "BUY", "score": 74,
        "structure": "BULLISH", "market_regime": "TRENDING_UP",
        "components": {"ema_trend": 25, "short_momentum": 20, "market_structure": 25},
    }
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
        direction_assessment=assessment,
        assessment_candle_timestamp=candle["timestamp"],
    )
    assert result["candidate"] is True
    assert result["side"] == "BUY"
    assert result["direction_selection"]["override_applied"] is True
    assert result["orders_submitted"] is False


def test_strong_sell_consensus_can_correct_buy_impulse_symmetrically(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "BUY", "strategy_version": "single-candle-direction-consensus-0.2"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        },
    )
    candle, quote, contract, conversion, account = _base()
    assessment = {
        "status": "ASSESSED", "preferred_side": "SELL", "score": -74,
        "structure": "BEARISH", "market_regime": "TRENDING_DOWN",
        "components": {"ema_trend": -25, "short_momentum": -20, "market_structure": -25},
    }
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
        direction_assessment=assessment,
        assessment_candle_timestamp=candle["timestamp"],
    )
    assert result["candidate"] is True
    assert result["side"] == "SELL"
    assert result["direction_selection"]["override_applied"] is True
    assert result["direction_selection"]["assessment_score"] == -74


def test_material_opposing_directional_evidence_blocks_conflicted_impulse(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "BUY", "strategy_version": "single-candle-direction-consensus-0.2"},
    )
    candle, quote, contract, conversion, account = _base()
    assessment = {
        "status": "ASSESSED", "preferred_side": "SELL", "score": -48,
        "structure": "BEARISH", "market_regime": "TRENDING_DOWN",
        "components": {"ema_trend": -18, "short_momentum": -15, "market_structure": -15},
    }
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
        direction_assessment=assessment,
        assessment_candle_timestamp=candle["timestamp"],
    )
    assert result["candidate"] is False
    assert result["signal"] == "WAIT"
    assert result["decision"]["direction_selection"]["reason"] == "material_opposing_directional_evidence"
    assert result["orders_submitted"] is False


def test_entry_does_not_chase_price_more_than_point_three_five_atr_from_signal_close(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "BUY", "strategy_version": "single-candle-direction-consensus-0.2"},
    )
    candle, quote, contract, conversion, account = _base()
    quote["prices"][0]["bid"] = 1.1022
    quote["prices"][0]["ask"] = 1.1023
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
    )
    assert result["candidate"] is False
    assert result["signal"] == "WAIT"
    assert result["decision"]["entry_distance_atr"] == pytest.approx(0.5)
    assert result["orders_submitted"] is False


def test_direction_consensus_must_match_candidate_candle_timestamp(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "SELL", "strategy_version": "single-candle-direction-consensus-0.2"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        },
    )
    candle, quote, contract, conversion, account = _base()
    assessment = {
        "status": "ASSESSED", "preferred_side": "BUY", "score": 80,
        "structure": "BULLISH", "market_regime": "TRENDING_UP",
        "components": {"ema_trend": 30, "short_momentum": 20, "market_structure": 25},
    }
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
        direction_assessment=assessment,
        assessment_candle_timestamp=candle["timestamp"] - 60,
    )
    assert result["candidate"] is True
    assert result["side"] == "SELL"
    assert result["direction_selection"]["override_applied"] is False



def test_neutral_direction_assessment_records_opposing_market_structure(monkeypatch):
    monkeypatch.setattr(
        "candle_candidate_engine.evaluate_candle_opportunity",
        lambda **kwargs: {"signal": "SELL", "strategy_version": "single-candle-direction-consensus-0.2"},
    )
    monkeypatch.setattr(
        "candle_candidate_engine.size_verified_demo_trade",
        lambda **kwargs: {
            "mode": "DEMO", "symbol": "EURUSD", "symbol_id": 1,
            "digits": 5, "pip_position": 4, "quote_asset_id": 2,
            "deposit_asset_id": 2, "volume_protocol_units": 100,
            "risk_budget": 5.0, "estimated_stop_loss": 4.5,
            "risk_pct": 0.5, "orders_submitted": False,
        },
    )
    candle, quote, contract, conversion, account = _base()
    assessment = {
        "status": "ASSESSED", "preferred_side": "NEUTRAL", "score": 8,
        "structure": "BULLISH", "market_regime": "TRANSITION",
        "components": {"ema_trend": 4, "short_momentum": -6, "market_structure": 25},
    }
    result = build_demo_candle_candidate(
        symbol="EURUSD", candle=candle, atr=0.001,
        quote_snapshot=quote, contract_response=contract,
        conversion_snapshot=conversion, account_state=account,
        now_timestamp=1_800_000_001,
        direction_assessment=assessment,
        assessment_candle_timestamp=candle["timestamp"],
    )
    assert result["candidate"] is True
    assert result["side"] == "SELL"
    assert result["direction_selection"]["structure_conflict"] is True
    assert result["direction_selection"]["conflict_detected"] is True
    assert result["direction_selection"]["assessment_preferred_side"] == "NEUTRAL"
    assert result["orders_submitted"] is False
