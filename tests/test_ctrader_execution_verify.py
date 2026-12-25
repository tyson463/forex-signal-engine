from types import SimpleNamespace

import pytest

from ctrader_execution_verify import ExecutionVerificationError, verify_demo_execution_event


class Message(SimpleNamespace):
    def HasField(self, name):
        return name in self.__dict__ and self.__dict__[name] is not None


def filled_event():
    order = Message(
        clientOrderId="demo-123", orderStatus=2,
        executedVolume=1000, orderId=501,
    )
    deal = Message(dealStatus=2, filledVolume=1000, dealId=601, positionId=701, symbolId=1, executionPrice=1.1002, executionTimestamp=1766620800123)
    position = Message(
        positionStatus=1, positionId=701, price=1.1001,
        stopLoss=1.0951, takeProfit=1.1101,
        tradeData=Message(symbolId=1, tradeSide=1, volume=1000),
    )
    return Message(
        ctidTraderAccountId=99, executionType=3,
        order=order, deal=deal, position=position,
    )


def kwargs():
    return dict(
        account_id=99, client_order_id="demo-123",
        symbol_id=1, side="BUY", requested_volume=1000,
        relative_stop_loss=500, relative_take_profit=1000,
    )


def test_filled_event_requires_exact_volume_and_protected_open_position():
    result = verify_demo_execution_event(filled_event(), **kwargs())
    assert result["status"] == "FILLED_AND_PROTECTED"
    assert result["protection_verified"] is True
    assert result["position_id"] == 701


def test_filled_event_exposes_actual_broker_deal_price_and_timestamp():
    result = verify_demo_execution_event(filled_event(), **kwargs())
    assert result["deal_execution_price"] == 1.1002
    assert result["deal_execution_timestamp"] == 1766620800123


@pytest.mark.parametrize("execution_type,expected", [
    (2, "ACCEPTED_NOT_FILLED"),
    (7, "REJECTED"),
    (11, "PARTIAL_FILL_REQUIRES_RECONCILIATION"),
])
def test_non_final_or_failed_execution_types_are_not_reported_as_filled(execution_type, expected):
    event = filled_event()
    event.executionType = execution_type
    result = verify_demo_execution_event(event, **kwargs())
    assert result["status"] == expected


def test_fill_is_rejected_when_protection_is_missing_or_wrong():
    event = filled_event()
    event.position.stopLoss = None
    with pytest.raises(ExecutionVerificationError, match="protective"):
        verify_demo_execution_event(event, **kwargs())
    event = filled_event()
    event.position.stopLoss = 1.099
    with pytest.raises(ExecutionVerificationError, match="stop-loss"):
        verify_demo_execution_event(event, **kwargs())


def test_fill_is_rejected_when_account_or_client_order_id_does_not_match():
    event = filled_event()
    event.ctidTraderAccountId = 100
    with pytest.raises(ExecutionVerificationError, match="different account"):
        verify_demo_execution_event(event, **kwargs())
    event = filled_event()
    event.order.clientOrderId = "other-order"
    with pytest.raises(ExecutionVerificationError, match="client order ID"):
        verify_demo_execution_event(event, **kwargs())


def test_order_aggregate_volume_allows_multiple_filled_deals():
    event = filled_event()
    event.deal.filledVolume = 400
    result = verify_demo_execution_event(event, **kwargs())
    assert result["status"] == "FILLED_AND_PROTECTED"


def test_fill_is_rejected_when_execution_deal_position_does_not_match():
    event = filled_event()
    event.deal.positionId = 999
    with pytest.raises(ExecutionVerificationError, match="deal and open position"):
        verify_demo_execution_event(event, **kwargs())


def test_reconciled_open_position_is_accepted_only_when_protection_matches():
    from ctrader_execution_verify import verify_demo_reconciled_position
    position = Message(
        positionStatus=1, positionId=701, price=1.1001,
        stopLoss=1.0951, takeProfit=1.1101,
        tradeData=Message(symbolId=1, tradeSide=1, volume=1000),
    )
    result = verify_demo_reconciled_position(
        position, symbol_id=1, side="BUY", requested_volume=1000,
        relative_stop_loss=500, relative_take_profit=1000,
    )
    assert result["status"] == "FILLED_AND_PROTECTED"
    assert result["protection_verified"] is True


def test_reconciled_open_position_with_missing_or_wrong_protection_is_rejected():
    from ctrader_execution_verify import verify_demo_reconciled_position
    position = Message(
        positionStatus=1, positionId=701, price=1.1001,
        stopLoss=None, takeProfit=1.1101,
        tradeData=Message(symbolId=1, tradeSide=1, volume=1000),
    )
    with pytest.raises(ExecutionVerificationError, match="protective"):
        verify_demo_reconciled_position(
            position, symbol_id=1, side="BUY", requested_volume=1000,
            relative_stop_loss=500, relative_take_profit=1000,
        )
    position.stopLoss = 1.099
    with pytest.raises(ExecutionVerificationError, match="stop-loss"):
        verify_demo_reconciled_position(
            position, symbol_id=1, side="BUY", requested_volume=1000,
            relative_stop_loss=500, relative_take_profit=1000,
        )
