from dataclasses import replace

from decision_engine import evaluate_multi_timeframe_trade_setup, evaluate_trade_setup
from risk_engine import AccountSnapshot, QuoteSnapshot, TradeIntent


def rising_series():
    values = [1.0]
    changes = (0.0015, 0.0015, -0.002)
    for i in range(59):
        values.append(values[-1] + changes[i % 3])
    return values


def test_signal_and_risk_must_both_approve():
    intent = TradeIntent("EURUSD", "BUY", 1.06, 1.05, 1.08, 0.5)
    account = AccountSnapshot(10_000, 0, 0)
    quote = QuoteSnapshot(1.0599, 1.0600, 1, 1)
    decision = evaluate_trade_setup(rising_series(), intent, account, quote)
    assert decision.signal == "BUY"
    assert decision.approved


def test_strategy_side_mismatch_is_rejected_before_risk_approval():
    intent = TradeIntent("EURUSD", "SELL", 1.06, 1.07, 1.04, 0.5)
    account = AccountSnapshot(10_000, 0, 0)
    quote = QuoteSnapshot(1.0599, 1.0600, 1, 1)
    decision = evaluate_trade_setup(rising_series(), intent, account, quote)
    assert not decision.approved
    assert "does not match" in decision.reasons[0]


def _mtf_features(m15_fast=1.12, m15_slow=1.1, rsi=60, structure="BULLISH"):
    return {
        "H4": {"ema50": 1.2, "ema200": 1.1, "rsi14": 58,
               "market_structure": {"direction": "BULLISH"}},
        "H1": {"ema50": 1.15, "ema200": 1.1, "rsi14": 57,
               "market_structure": {"direction": "BULLISH"}},
        "M15": {"ema50": m15_fast, "ema200": m15_slow, "rsi14": rsi,
                "market_structure": {"direction": structure}},
    }


def test_mtf_confluence_and_risk_must_both_approve():
    intent = TradeIntent("EURUSD", "BUY", 1.1, 1.09, 1.12, 0.5)
    account = AccountSnapshot(10_000, 0, 0)
    quote = QuoteSnapshot(1.0999, 1.1, 1, 1)
    decision = evaluate_multi_timeframe_trade_setup(
        _mtf_features(), intent, account, quote
    )
    assert decision.signal == "BUY"
    assert decision.approved
    assert decision.strategy_version == "mtf-confluence-0.1"


def test_mtf_direction_mismatch_and_low_score_are_rejected():
    intent = TradeIntent("EURUSD", "SELL", 1.1, 1.11, 1.08, 0.5)
    account = AccountSnapshot(10_000, 0, 0)
    quote = QuoteSnapshot(1.0999, 1.1, 1, 1)
    mismatch = evaluate_multi_timeframe_trade_setup(
        _mtf_features(), intent, account, quote
    )
    assert not mismatch.approved
    assert any("does not match" in reason for reason in mismatch.reasons)

    weak = evaluate_multi_timeframe_trade_setup(
        _mtf_features(m15_fast=1.0, m15_slow=1.1, rsi=75, structure="BEARISH"),
        replace(intent, side="BUY", stop_loss=1.09, take_profit=1.12),
        account,
        quote,
    )
    assert not weak.approved
    assert weak.risk_decision is None


def test_mtf_candidate_still_fails_independent_account_risk_gate():
    intent = TradeIntent("EURUSD", "BUY", 1.1, 1.09, 1.12, 0.5)
    account = AccountSnapshot(10_000, 0, 2)
    quote = QuoteSnapshot(1.0999, 1.1, 1, 1)
    decision = evaluate_multi_timeframe_trade_setup(
        _mtf_features(), intent, account, quote
    )
    assert not decision.approved
    assert any("Maximum open positions" in reason for reason in decision.reasons)


def test_wait_signal_never_creates_approved_setup():
    intent = TradeIntent("EURUSD", "BUY", 1.1, 1.09, 1.12, 0.5)
    account = AccountSnapshot(10_000, 0, 0)
    quote = QuoteSnapshot(1.0999, 1.1000, 1, 1)
    decision = evaluate_trade_setup([1.1] * 60, intent, account, quote)
    assert decision.signal == "WAIT"
    assert not decision.approved
