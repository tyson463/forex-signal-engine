from types import SimpleNamespace

import pytest

from ctrader_account_state import _money, summarise_account_state
from ctrader_auth import CTraderAuthError


class Message(SimpleNamespace):
    def HasField(self, name):
        return name in self.__dict__ and self.__dict__[name] is not None


def test_money_scaling_uses_broker_precision():
    assert _money(123456789, 2) == 1234567.89


def test_account_snapshot_reconciles_balance_equity_and_positions():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=1, balanceVersion=7)
    position = Message(
        positionId=77, positionStatus=1, price=1.1, stopLoss=1.09,
        takeProfit=1.12,
        tradeData=Message(symbolId=1, tradeSide=1, volume=1000),
    )
    reconcile = Message(ctidTraderAccountId=49889986, position=[position])
    pnl = Message(
        ctidTraderAccountId=49889986, moneyDigits=2,
        positionUnrealizedPnL=[Message(positionId=77, netUnrealizedPnL=1250)],
    )

    result = summarise_account_state(
        trader, reconcile, pnl, assets=[Message(assetId=1, name="USD")]
    )

    assert result["mode"] == "DEMO"
    assert result["deposit_asset_code"] == "USD"
    assert result["balance"] == 10000.0
    assert result["balance_version"] == 7
    assert result["deposit_asset_id"] == 1
    assert result["deposit_asset_diagnostic"] == {
        "asset_count": 1,
        "matching_asset_count": 1,
        "matched_asset_name": "USD",
        "matched_asset_display_name": None,
        "resolved": True,
    }
    assert result["manager_bonus"] == 0
    assert result["ib_bonus"] == 0
    assert result["non_withdrawable_bonus"] == 0
    assert result["is_limited_risk"] is False
    assert result["swap_free"] is False
    assert result["equity"] == 10012.5
    assert result["open_positions_count"] == 1
    assert result["open_positions"][0]["volume_units"] == 10.0
    assert result["read_only"] is True
    assert result["orders_submitted"] is False
    assert result["risk_ready"] is False
    assert result["trading_permission_confirmed"] is True
    assert result["daily_loss_pct"] is None


def test_account_snapshot_fails_closed_on_mismatched_account():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=1)
    reconcile = Message(ctidTraderAccountId=123, position=[])
    pnl = Message(ctidTraderAccountId=49889986, moneyDigits=2, positionUnrealizedPnL=[])

    with pytest.raises(CTraderAuthError, match="do not match"):
        summarise_account_state(trader, reconcile, pnl)


def test_account_snapshot_fails_closed_when_position_pnl_is_missing():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=1)
    position = Message(
        positionId=77, positionStatus=1,
        tradeData=Message(symbolId=1, tradeSide=1, volume=1000),
    )
    reconcile = Message(ctidTraderAccountId=49889986, position=[position])
    pnl = Message(ctidTraderAccountId=49889986, moneyDigits=2, positionUnrealizedPnL=[])

    with pytest.raises(CTraderAuthError, match="incomplete"):
        summarise_account_state(trader, reconcile, pnl)



def test_deposit_currency_is_not_guessed_from_asset_id_or_display_name():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=15)
    reconcile = Message(ctidTraderAccountId=49889986, position=[])
    pnl = Message(ctidTraderAccountId=49889986, moneyDigits=2, positionUnrealizedPnL=[])

    unknown = summarise_account_state(
        trader, reconcile, pnl, assets=[Message(assetId=15, name="US Dollar Display")]
    )
    wrong_asset = summarise_account_state(
        trader, reconcile, pnl, assets=[Message(assetId=16, name="USD")]
    )

    assert unknown["deposit_asset_code"] is None
    assert wrong_asset["deposit_asset_code"] is None
def test_deposit_currency_resolves_exact_broker_iso_code_or_known_asset_name():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=15)
    reconcile = Message(ctidTraderAccountId=49889986, position=[])
    pnl = Message(ctidTraderAccountId=49889986, moneyDigits=2, positionUnrealizedPnL=[])

    by_display_code = summarise_account_state(
        trader, reconcile, pnl,
        assets=[Message(assetId=15, name="US Dollar", displayName="USD")],
    )
    by_exact_name = summarise_account_state(
        trader, reconcile, pnl,
        assets=[Message(assetId=15, name="US Dollar", displayName="US Dollar")],
    )

    assert by_display_code["deposit_asset_code"] == "USD"
    assert by_exact_name["deposit_asset_code"] == "USD"


def test_deposit_currency_rejects_conflicting_or_duplicate_asset_metadata():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=15)
    reconcile = Message(ctidTraderAccountId=49889986, position=[])
    pnl = Message(ctidTraderAccountId=49889986, moneyDigits=2, positionUnrealizedPnL=[])

    conflict = summarise_account_state(
        trader, reconcile, pnl,
        assets=[Message(assetId=15, name="US Dollar", displayName="EUR")],
    )
    duplicate = summarise_account_state(
        trader, reconcile, pnl,
        assets=[
            Message(assetId=15, name="USD"),
            Message(assetId=15, name="USD"),
        ],
    )

    assert conflict["deposit_asset_code"] is None
    assert duplicate["deposit_asset_code"] is None

def test_account_snapshot_includes_pending_orders_from_reconcile():
    trader = Message(ctidTraderAccountId=49889986, balance=1000000, moneyDigits=2, accessRights=0, depositAssetId=1)
    pending = Message(
        orderId=90210, orderType=2, orderStatus=1, limitPrice=1.27,
        stopPrice=0, expirationTimestamp=0, utcLastUpdateTimestamp=123456,
        label="reconciliation-test",
        tradeData=Message(symbolId=7, tradeSide=2, volume=2500),
    )
    reconcile = Message(ctidTraderAccountId=49889986, position=[], order=[pending])
    pnl = Message(ctidTraderAccountId=49889986, moneyDigits=2, positionUnrealizedPnL=[])

    result = summarise_account_state(trader, reconcile, pnl)

    assert result["broker_reconciliation_complete"] is True
    assert result["pending_orders_count"] == 1
    assert result["pending_orders"][0]["order_id"] == 90210
    assert result["pending_orders"][0]["symbol_id"] == 7
    assert result["pending_orders"][0]["side"] == "SELL"
    assert result["pending_orders"][0]["volume_protocol_units"] == 2500

