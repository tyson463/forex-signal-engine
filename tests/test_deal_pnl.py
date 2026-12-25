from types import SimpleNamespace

import pytest

from deal_pnl import aggregate_position_deal_pnl


class ProtoLike:
    def __init__(self, **fields):
        self.__dict__.update(fields)

    def HasField(self, name):
        return name in self.__dict__


def test_aggregates_entry_and_close_commissions_with_net_close_pnl():
    entry = ProtoLike(
        dealId=10, positionId=700, dealStatus=2,
        commission=-7, moneyDigits=2,
    )
    close_detail = ProtoLike(
        positionId=700, closedVolume=1000,
        grossProfit=120, swap=-5, pnlConversionFee=2, moneyDigits=2,
    )
    close = ProtoLike(
        dealId=11, positionId=700, dealStatus=2,
        commission=-8, moneyDigits=2,
        closePositionDetail=close_detail,
    )

    result = aggregate_position_deal_pnl([entry, close])[700]

    assert result["status"] == "COMPLETE"
    assert result["gross_profit"] == 1.2
    assert result["swap"] == -0.05
    assert result["commission"] == -0.15
    assert result["pnl_conversion_fee"] == 0.02
    assert result["net_profit"] == pytest.approx(0.98)
    assert result["closed_volume"] == 1000
    assert result["deal_ids"] == [10, 11]


def test_does_not_claim_net_pnl_when_money_precision_is_missing():
    entry = ProtoLike(
        dealId=20, positionId=701, dealStatus=2,
        commission=-5,
    )
    close_detail = ProtoLike(
        positionId=701, closedVolume=500,
        grossProfit=100, swap=0, moneyDigits=2,
    )
    close = ProtoLike(
        dealId=21, positionId=701, dealStatus=2,
        moneyDigits=2, closePositionDetail=close_detail,
    )

    result = aggregate_position_deal_pnl([entry, close])[701]

    assert result["status"] == "INCOMPLETE"
    assert result["net_profit"] is None
    assert "deal_commission_precision_missing" in result["errors"]


def test_rejects_duplicate_deal_ids():
    deal = ProtoLike(
        dealId=30, positionId=702, dealStatus=2,
        commission=0, moneyDigits=2,
    )
    with pytest.raises(ValueError, match="invalid_or_duplicate_deal_id"):
        aggregate_position_deal_pnl([deal, deal])


def test_ignores_non_execution_deals():
    pending = ProtoLike(
        dealId=40, positionId=703, dealStatus=1,
        commission=-5, moneyDigits=2,
    )
    assert aggregate_position_deal_pnl([pending]) == {}



def test_missing_deal_commission_is_unknown_not_zero():
    entry = ProtoLike(dealId=50, positionId=705, dealStatus=2)
    close_detail = ProtoLike(
        positionId=705, closedVolume=100,
        grossProfit=100, swap=0, pnlConversionFee=0, moneyDigits=2,
    )
    close = ProtoLike(
        dealId=51, positionId=705, dealStatus=2, moneyDigits=2,
        commission=0, closePositionDetail=close_detail,
    )
    result = aggregate_position_deal_pnl([entry, close])[705]
    assert result["status"] == "INCOMPLETE"
    assert result["net_profit"] is None
    assert "deal_commission_missing" in result["errors"]


def test_missing_swap_or_conversion_fee_prevents_verified_net():
    entry = ProtoLike(dealId=60, positionId=706, dealStatus=2,
                      commission=0, moneyDigits=2)
    detail = ProtoLike(
        positionId=706, closedVolume=100, grossProfit=100, moneyDigits=2,
    )
    close = ProtoLike(dealId=61, positionId=706, dealStatus=2,
                      commission=0, moneyDigits=2, closePositionDetail=detail)
    result = aggregate_position_deal_pnl([entry, close])[706]
    assert result["status"] == "INCOMPLETE"
    assert result["net_profit"] is None
