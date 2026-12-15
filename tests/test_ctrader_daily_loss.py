from types import SimpleNamespace

import pytest

from ctrader_auth import CTraderAuthError
from ctrader_daily_loss import summarise_daily_loss


class Message(SimpleNamespace):
    def HasField(self, name):
        return name in self.__dict__ and self.__dict__[name] is not None


def fixtures():
    detail = Message(
        grossProfit=-900, swap=0, commission=-100, moneyDigits=2,
    )
    deal = Message(
        dealId=10, dealStatus=2, executionTimestamp=1500,
        commission=-100, moneyDigits=2, closePositionDetail=detail,
    )
    deals = Message(ctidTraderAccountId=99, deal=[deal], hasMore=False)
    cashflow = Message(
        ctidTraderAccountId=99,
        depositWithdraw=[Message(
            balanceHistoryId=5, changeBalanceTimestamp=1400,
            operationType=0, delta=10000, moneyDigits=2,
        )],
    )
    return deals, cashflow


def test_daily_loss_reconciles_realized_unrealized_and_deposits():
    deals, cashflow = fixtures()
    result = summarise_daily_loss(
        account_id=99, deals_response=deals, cashflow_response=cashflow,
        current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
        money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
    )
    assert result["daily_loss_status"] == "VERIFIED"
    assert result["history_complete"] is True
    assert result["realized_pnl"] == -10
    assert result["unrealized_pnl"] == -5
    assert result["cashflow_adjustment"] == 100
    assert result["day_start_balance"] == 910
    assert result["daily_pnl"] == -15
    assert result["daily_loss_pct"] == pytest.approx(15 / 910 * 100)
    assert result["risk_ready"] is True


def test_daily_loss_fails_closed_when_deal_history_is_truncated():
    deals, cashflow = fixtures()
    deals.hasMore = True
    with pytest.raises(CTraderAuthError, match="truncated"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )


def test_daily_loss_rejects_non_cash_deposit_adjustments():
    deals, cashflow = fixtures()
    cashflow.depositWithdraw[0].operationType = 22
    with pytest.raises(CTraderAuthError, match="Unsupported"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )


def test_daily_loss_rejects_account_mismatch_and_equity_mismatch():
    deals, cashflow = fixtures()
    deals.ctidTraderAccountId = 100
    with pytest.raises(CTraderAuthError, match="different"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )
    deals, cashflow = fixtures()
    with pytest.raises(CTraderAuthError, match="do not reconcile"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=990, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )


def test_daily_loss_rejects_out_of_window_duplicate_history_and_missing_precision():
    deals, cashflow = fixtures()
    deals.deal[0].executionTimestamp = 999
    with pytest.raises(CTraderAuthError, match="outside"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )
    deals, cashflow = fixtures()
    cashflow.depositWithdraw[0].moneyDigits = None
    with pytest.raises(CTraderAuthError, match="precision"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )


def test_daily_loss_requires_account_currency_precision():
    deals, cashflow = fixtures()
    with pytest.raises(CTraderAuthError, match="precision"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=None, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
        )


def test_daily_loss_counts_partially_filled_deal_execution():
    deals, cashflow = fixtures()
    deals.deal[0].dealStatus = 3
    result = summarise_daily_loss(
        account_id=99, deals_response=deals, cashflow_response=cashflow,
        current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
        money_digits=2, bonus_balances={"manager_bonus": 0, "ib_bonus": 0, "non_withdrawable_bonus": 0}, from_timestamp=1000, to_timestamp=2000,
    )
    assert result["realized_pnl"] == -10


def test_daily_loss_fails_closed_for_active_or_unknown_bonus_balances():
    deals, cashflow = fixtures()
    with pytest.raises(CTraderAuthError, match="bonus balances"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2,
            bonus_balances={"manager_bonus": 50, "ib_bonus": 0, "non_withdrawable_bonus": 0},
            from_timestamp=1000, to_timestamp=2000,
        )
    with pytest.raises(CTraderAuthError, match="unavailable"):
        summarise_daily_loss(
            account_id=99, deals_response=deals, cashflow_response=cashflow,
            current_balance=1000, current_equity=995, net_unrealized_pnl=-5,
            money_digits=2, bonus_balances=None,
            from_timestamp=1000, to_timestamp=2000,
        )
