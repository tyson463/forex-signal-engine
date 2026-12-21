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



def test_daily_history_reuses_account_list_but_refreshes_permission_metadata(monkeypatch):
    import ctrader_daily_loss

    accounts = [{"ctidTraderAccountId": 99, "isLive": False,
                 "classification_confirmed": True}]
    permission = {"accounts": [{"ctidTraderAccountId": 99}],
                  "permission_scope": "trading",
                  "trade_permission_confirmed": True}
    calls = []

    def discover(**kwargs):
        calls.append(kwargs)
        return permission

    monkeypatch.setattr(ctrader_daily_loss, "discover_authorized_accounts", discover)
    monkeypatch.setattr(ctrader_daily_loss, "select_demo_account", lambda values, account_id: values)
    resolved_accounts, authorization = ctrader_daily_loss._resolve_daily_history_authorization(
        client_id="client", client_secret="secret", access_token="token",
        account_id=99, timeout=20, authorized_accounts=accounts,
    )
    assert resolved_accounts is accounts
    assert authorization["permission_scope"] == "trading"
    assert authorization["trade_permission_confirmed"] is True
    assert len(calls) == 1


def test_daily_history_parse_error_exposes_safe_diagnostics_only():
    from ctrader_daily_loss import _daily_history_parse_error

    error = _daily_history_parse_error("history", 2127, ValueError("sensitive broker payload"))
    assert isinstance(error, CTraderAuthError)
    assert "stage=history" in str(error)
    assert "payload_type=2127" in str(error)
    assert "error_type=ValueError" in str(error)
    assert "sensitive broker payload" not in str(error)


def test_daily_history_parse_error_sanitizes_unknown_metadata():
    from ctrader_daily_loss import _daily_history_parse_error

    error = _daily_history_parse_error("unexpected", "not-an-id", TypeError("private detail"))
    assert "stage=unknown" in str(error)
    assert "payload_type=unknown" in str(error)
    assert "error_type=TypeError" in str(error)
    assert "private detail" not in str(error)


@pytest.mark.parametrize(
    "now_utc, expected_start_utc",
    [
        ("2026-12-21T20:59:59+00:00", "2026-12-20T21:00:00+00:00"),
        ("2026-12-21T21:00:00+00:00", "2026-12-21T21:00:00+00:00"),
        ("2026-12-21T23:59:59+00:00", "2026-12-21T21:00:00+00:00"),
        ("2026-12-22T00:00:00+00:00", "2026-12-21T21:00:00+00:00"),
    ],
)
def test_nairobi_daily_history_window_resets_at_midnight_kenya(now_utc, expected_start_utc):
    from datetime import datetime
    from ctrader_daily_loss import nairobi_daily_history_window

    start_ms, end_ms = nairobi_daily_history_window(datetime.fromisoformat(now_utc))
    expected_ms = int(datetime.fromisoformat(expected_start_utc).timestamp() * 1000)
    assert start_ms == expected_ms
    assert end_ms == int(datetime.fromisoformat(now_utc).timestamp() * 1000)


def test_nairobi_daily_history_window_requires_aware_datetime():
    from datetime import datetime
    from ctrader_daily_loss import nairobi_daily_history_window

    with pytest.raises(ValueError, match="timezone-aware"):
        nairobi_daily_history_window(datetime(2026, 12, 21, 12, 0, 0))
