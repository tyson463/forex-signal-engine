"""Strict cTrader DEMO execution-event reconciliation; never submits orders."""
from __future__ import annotations

from math import isclose, isfinite


class ExecutionVerificationError(ValueError):
    """Raised when broker execution cannot be reconciled safely."""


def _has(message, field):
    try:
        return bool(message.HasField(field))
    except (AttributeError, ValueError, TypeError):
        return getattr(message, field, None) is not None


def verify_demo_execution_event(event, *, account_id, client_order_id,
                                symbol_id, side, requested_volume,
                                relative_stop_loss, relative_take_profit,
                                price_tolerance=0.00001):
    """Only report FILLED when broker order, deal and protected position reconcile."""
    if int(event.ctidTraderAccountId) != account_id:
        raise ExecutionVerificationError("Execution event belongs to a different account.")
    if not _has(event, "order"):
        raise ExecutionVerificationError("Execution event does not contain the correlated order.")
    order = event.order
    if not _has(order, "clientOrderId") or order.clientOrderId != client_order_id:
        raise ExecutionVerificationError("Execution event client order ID does not match.")
    execution_type = int(event.executionType)
    if execution_type == 2:
        return {"status": "ACCEPTED_NOT_FILLED", "orders_submitted": True}
    if execution_type == 7:
        return {"status": "REJECTED", "orders_submitted": True}
    if execution_type == 11:
        return {
            "status": "PARTIAL_FILL_REQUIRES_RECONCILIATION",
            "orders_submitted": True,
            "requires_reconciliation": True,
        }
    if execution_type != 3:
        return {"status": "NON_FINAL_EVENT", "orders_submitted": True}
    if not _has(order, "orderStatus") or int(order.orderStatus) != 2:
        raise ExecutionVerificationError("Broker fill event does not show a fully filled order.")
    if not _has(order, "executedVolume") or int(order.executedVolume) != requested_volume:
        raise ExecutionVerificationError("Filled volume does not equal the requested volume.")
    if not _has(event, "deal") or int(event.deal.dealStatus) != 2:
        raise ExecutionVerificationError("Broker filled deal is missing or not fully filled.")
    if int(event.deal.filledVolume) <= 0:
        raise ExecutionVerificationError("Broker execution deal has no filled volume.")
    if not _has(event, "position"):
        raise ExecutionVerificationError("Filled order has no reconciled position.")
    position = event.position
    if int(position.positionStatus) != 1:
        raise ExecutionVerificationError("Broker position is not open after the fill.")
    trade = position.tradeData
    if _has(event.deal, "positionId") and int(event.deal.positionId) != int(position.positionId):
        raise ExecutionVerificationError("Execution deal and open position IDs do not match.")
    if _has(event.deal, "symbolId") and int(event.deal.symbolId) != symbol_id:
        raise ExecutionVerificationError("Execution deal symbol does not match.")
    expected_side = 1 if str(side).upper() == "BUY" else 2
    if int(trade.symbolId) != symbol_id or int(trade.tradeSide) != expected_side:
        raise ExecutionVerificationError("Filled position symbol or direction does not match.")
    if int(trade.volume) != requested_volume:
        raise ExecutionVerificationError("Open position volume does not match the requested volume.")
    missing = [field for field in ("price", "stopLoss", "takeProfit") if not _has(position, field)]
    if missing:
        raise ExecutionVerificationError(
            "Broker position is missing protective protection fields: " + ",".join(missing)
        )
    entry = float(position.price)
    stop = float(position.stopLoss)
    target = float(position.takeProfit)
    if not all(isfinite(x) for x in (entry, stop, target)):
        raise ExecutionVerificationError("Broker position contains non-finite protection prices.")
    scale = 100000.0
    if str(side).upper() == "BUY":
        expected_stop = entry - relative_stop_loss / scale
        expected_target = entry + relative_take_profit / scale
    elif str(side).upper() == "SELL":
        expected_stop = entry + relative_stop_loss / scale
        expected_target = entry - relative_take_profit / scale
    else:
        raise ExecutionVerificationError("Expected side must be BUY or SELL.")
    if not isclose(stop, expected_stop, rel_tol=0, abs_tol=price_tolerance):
        raise ExecutionVerificationError(
            "Broker stop-loss mismatch: "
            f"side={str(side).upper()} entry={entry:.10f} observed={stop:.10f} "
            f"expected={expected_stop:.10f} error={abs(stop-expected_stop):.10f} "
            f"tolerance={price_tolerance:.10f} relative_units={relative_stop_loss}."
        )
    if not isclose(target, expected_target, rel_tol=0, abs_tol=price_tolerance):
        raise ExecutionVerificationError(
            "Broker take-profit mismatch: "
            f"side={str(side).upper()} entry={entry:.10f} observed={target:.10f} "
            f"expected={expected_target:.10f} error={abs(target-expected_target):.10f} "
            f"tolerance={price_tolerance:.10f} relative_units={relative_take_profit}."
        )
    return {
        "status": "FILLED_AND_PROTECTED",
        "orders_submitted": True,
        "order_id": int(order.orderId),
        "deal_id": int(event.deal.dealId),
        "position_id": int(position.positionId),
        "filled_volume": requested_volume,
        "entry_price": entry,
        "deal_execution_price": (
            float(event.deal.executionPrice) if _has(event.deal, "executionPrice") else None
        ),
        "deal_execution_timestamp": (
            int(event.deal.executionTimestamp) if _has(event.deal, "executionTimestamp") else None
        ),
        "stop_loss": stop,
        "take_profit": target,
        "protection_verified": True,
    }


def verify_demo_reconciled_position(position, *, symbol_id, side, requested_volume,
                                   relative_stop_loss, relative_take_profit,
                                   price_tolerance=0.00001):
    """Verify a position found by account reconciliation before treating it as protected.

    Reconciliation responses do not carry the original execution event's order/deal
    envelope. This validates the open position itself instead of closing every
    position merely because the event envelope was incomplete.
    """
    if int(position.positionStatus) != 1:
        raise ExecutionVerificationError("Reconciled broker position is not open.")
    trade = position.tradeData
    expected_side = 1 if str(side).upper() == "BUY" else 2 if str(side).upper() == "SELL" else 0
    if not expected_side:
        raise ExecutionVerificationError("Expected side must be BUY or SELL.")
    if int(trade.symbolId) != int(symbol_id) or int(trade.tradeSide) != expected_side:
        raise ExecutionVerificationError("Reconciled position symbol or direction does not match.")
    if int(trade.volume) != int(requested_volume):
        raise ExecutionVerificationError("Reconciled position volume does not match the requested volume.")
    missing = [field for field in ("price", "stopLoss", "takeProfit") if not _has(position, field)]
    if missing:
        raise ExecutionVerificationError(
            "Reconciled position is missing protective protection fields: " + ",".join(missing)
        )
    entry, stop, target = (float(position.price), float(position.stopLoss), float(position.takeProfit))
    if not all(isfinite(value) and value > 0 for value in (entry, stop, target)):
        raise ExecutionVerificationError("Reconciled position contains invalid protection prices.")
    scale = 100000.0
    if expected_side == 1:
        expected_stop = entry - int(relative_stop_loss) / scale
        expected_target = entry + int(relative_take_profit) / scale
    else:
        expected_stop = entry + int(relative_stop_loss) / scale
        expected_target = entry - int(relative_take_profit) / scale
    if not isclose(stop, expected_stop, rel_tol=0, abs_tol=price_tolerance):
        raise ExecutionVerificationError(
            "Reconciled broker stop-loss mismatch: "
            f"side={str(side).upper()} entry={entry:.10f} observed={stop:.10f} "
            f"expected={expected_stop:.10f} error={abs(stop-expected_stop):.10f} "
            f"tolerance={price_tolerance:.10f} relative_units={relative_stop_loss}."
        )
    if not isclose(target, expected_target, rel_tol=0, abs_tol=price_tolerance):
        raise ExecutionVerificationError(
            "Reconciled broker take-profit mismatch: "
            f"side={str(side).upper()} entry={entry:.10f} observed={target:.10f} "
            f"expected={expected_target:.10f} error={abs(target-expected_target):.10f} "
            f"tolerance={price_tolerance:.10f} relative_units={relative_take_profit}."
        )
    return {
        "status": "FILLED_AND_PROTECTED",
        "orders_submitted": True,
        "position_id": int(position.positionId),
        "filled_volume": int(requested_volume),
        "entry_price": entry,
        "stop_loss": stop,
        "take_profit": target,
        "protection_verified": True,
        "reconciled_without_execution_envelope": True,
    }
