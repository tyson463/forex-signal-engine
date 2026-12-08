from decision_engine import evaluate_trade_setup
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


def test_wait_signal_never_creates_approved_setup():
    intent = TradeIntent("EURUSD", "BUY", 1.1, 1.09, 1.12, 0.5)
    account = AccountSnapshot(10_000, 0, 0)
    quote = QuoteSnapshot(1.0999, 1.1000, 1, 1)
    decision = evaluate_trade_setup([1.1] * 60, intent, account, quote)
    assert decision.signal == "WAIT"
    assert not decision.approved
