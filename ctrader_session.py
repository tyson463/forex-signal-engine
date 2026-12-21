"""Fail-closed cTrader Open API request builders for the demo session.

This module only constructs authentication requests. It does not submit orders.
"""
from __future__ import annotations

from ctrader_auth import CTraderAuthError, select_demo_account


def _messages():
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthReq,
            ProtoOAApplicationAuthReq,
            ProtoOAGetAccountListByAccessTokenReq,
            ProtoOASymbolsListReq,
            ProtoOASymbolByIdReq,
            ProtoOASubscribeSpotsReq,
            ProtoOAUnsubscribeSpotsReq,
        )
    except ImportError as exc:
        raise CTraderAuthError(
            "Install the official ctrader-open-api SDK before creating API requests."
        ) from exc
    return (
        ProtoOAApplicationAuthReq,
        ProtoOAGetAccountListByAccessTokenReq,
        ProtoOAAccountAuthReq,
        ProtoOASymbolsListReq,
        ProtoOASymbolByIdReq,
        ProtoOASubscribeSpotsReq,
        ProtoOAUnsubscribeSpotsReq,
    )


def build_application_auth_request(client_id: str, client_secret: str):
    """Create the application-level handshake request from runtime secrets."""
    if not client_id or not client_secret:
        raise CTraderAuthError("cTrader application credentials are required.")
    application_req = _messages()[0]
    request = application_req()
    request.clientId = client_id
    request.clientSecret = client_secret
    return request


def build_account_list_request(access_token: str):
    """Request only accounts explicitly granted by the cTrader account owner."""
    if not access_token:
        raise CTraderAuthError("A cTrader access token is required.")
    account_list_req = _messages()[1]
    request = account_list_req()
    request.accessToken = access_token
    return request


def build_symbols_list_request(account_id: int):
    """Request broker symbol metadata for an already authenticated demo account."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive demo account ID is required.")
    _, _, _, symbols_list_req, _, _, _ = _messages()
    request = symbols_list_req()
    request.ctidTraderAccountId = account_id
    request.includeArchivedSymbols = False
    return request



def _validated_symbol_ids(symbol_ids):
    try:
        ids = tuple(int(value) for value in symbol_ids)
    except (TypeError, ValueError) as exc:
        raise CTraderAuthError("Positive symbol IDs are required.") from exc
    if not ids or any(value <= 0 for value in ids):
        raise CTraderAuthError("At least one positive symbol ID is required.")
    return ids


def build_symbols_by_id_request(account_id: int, symbol_ids):
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive demo account ID is required.")
    ids = _validated_symbol_ids(symbol_ids)
    _, _, _, _, request_type, _, _ = _messages()
    request = request_type()
    request.ctidTraderAccountId = account_id
    request.symbolId.extend(ids)
    return request


def build_subscribe_spots_request(account_id: int, symbol_ids):
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive demo account ID is required.")
    ids = _validated_symbol_ids(symbol_ids)
    _, _, _, _, _, request_type, _ = _messages()
    request = request_type()
    request.ctidTraderAccountId = account_id
    request.symbolId.extend(ids)
    request.subscribeToSpotTimestamp = True
    return request


def build_unsubscribe_spots_request(account_id: int, symbol_ids):
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive demo account ID is required.")
    ids = _validated_symbol_ids(symbol_ids)
    _, _, _, _, _, _, request_type = _messages()
    request = request_type()
    request.ctidTraderAccountId = account_id
    request.symbolId.extend(ids)
    return request

def build_demo_account_auth_request(accounts, account_id: int, access_token: str):
    """Build account auth only after the selected account is proven to be demo."""
    if not access_token:
        raise CTraderAuthError("A cTrader access token is required.")
    selected_id = select_demo_account(accounts, account_id)
    account_auth_req = _messages()[2]
    request = account_auth_req()
    request.ctidTraderAccountId = selected_id
    request.accessToken = access_token
    return request


def build_asset_list_request(account_id: int):
    """Request the broker's account asset catalogue for currency identification."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive demo account ID is required.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAAssetListReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before creating API requests.") from exc
    request = ProtoOAAssetListReq()
    request.ctidTraderAccountId = account_id
    return request


def build_conversion_symbols_request(account_id: int, first_asset_id: int, last_asset_id: int):
    """Ask cTrader for the broker-defined shortest conversion symbol chain."""
    values = (account_id, first_asset_id, last_asset_id)
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in values):
        raise CTraderAuthError("Account and conversion asset IDs must be positive integers.")
    if first_asset_id == last_asset_id:
        raise CTraderAuthError("A conversion chain is unnecessary for identical assets.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOASymbolsForConversionReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before creating API requests.") from exc
    request = ProtoOASymbolsForConversionReq()
    request.ctidTraderAccountId = account_id
    request.firstAssetId = first_asset_id
    request.lastAssetId = last_asset_id
    return request


def build_daily_deals_request(account_id: int, from_timestamp: int, to_timestamp: int, max_rows: int = 1000):
    """Request the complete UTC-day deal history; caller rejects truncated results."""
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, from_timestamp, to_timestamp, max_rows)):
        raise CTraderAuthError("Daily deal history parameters must be positive integers.")
    if to_timestamp <= from_timestamp or to_timestamp - from_timestamp > 604800000:
        raise CTraderAuthError("Daily deal history window must be within one week.")
    if to_timestamp > 2147483646000 or max_rows > 10000:
        raise CTraderAuthError("Daily deal history request exceeds cTrader limits.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOADealListReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK.") from exc
    request = ProtoOADealListReq()
    request.ctidTraderAccountId = account_id
    request.fromTimestamp = from_timestamp
    request.toTimestamp = to_timestamp
    request.maxRows = max_rows
    return request


def build_daily_cashflow_request(account_id: int, from_timestamp: int, to_timestamp: int):
    """Request balance movements for a UTC-day window (cTrader limit: one week)."""
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, from_timestamp, to_timestamp)):
        raise CTraderAuthError("Daily cashflow history parameters must be positive integers.")
    if to_timestamp <= from_timestamp or to_timestamp - from_timestamp > 604800000:
        raise CTraderAuthError("Daily cashflow history window must be within one week.")
    if to_timestamp > 2147483646000:
        raise CTraderAuthError("Daily cashflow history request exceeds cTrader limits.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOACashFlowHistoryListReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK.") from exc
    request = ProtoOACashFlowHistoryListReq()
    request.ctidTraderAccountId = account_id
    request.fromTimestamp = from_timestamp
    request.toTimestamp = to_timestamp
    return request


def build_demo_market_order_request(*, account_id: int, symbol_id: int, side: str,
                                    volume: int, entry_price, stop_loss, take_profit,
                                    client_order_id: str):
    """Build a protected MARKET request for a DEMO account; caller owns idempotency."""
    from decimal import Decimal, InvalidOperation

    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, symbol_id, volume)):
        raise CTraderAuthError("DEMO order account, symbol and volume must be positive integers.")
    direction = str(side).upper()
    if direction not in {"BUY", "SELL"}:
        raise CTraderAuthError("DEMO order side must be BUY or SELL.")
    if not isinstance(client_order_id, str) or not client_order_id.strip() or len(client_order_id) > 50:
        raise CTraderAuthError("A unique client order ID of at most 50 characters is required.")
    try:
        entry = Decimal(str(entry_price))
        stop = Decimal(str(stop_loss))
        target = Decimal(str(take_profit))
        if not all(x.is_finite() and x > 0 for x in (entry, stop, target)):
            raise ValueError
        if direction == "BUY":
            valid = stop < entry < target
            stop_distance, target_distance = entry - stop, target - entry
        else:
            valid = target < entry < stop
            stop_distance, target_distance = stop - entry, entry - target
        if not valid or target_distance < stop_distance * Decimal("2"):
            raise ValueError
        stop_units = stop_distance * Decimal(100000)
        target_units = target_distance * Decimal(100000)
        if stop_units != stop_units.to_integral_value() or target_units != target_units.to_integral_value():
            raise ValueError
        stop_units, target_units = int(stop_units), int(target_units)
        if stop_units <= 0 or target_units <= 0:
            raise ValueError
    except (InvalidOperation, TypeError, ValueError, ArithmeticError) as exc:
        raise CTraderAuthError("DEMO order prices or protective distances are invalid.") from exc
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOANewOrderReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before building orders.") from exc
    request = ProtoOANewOrderReq()
    request.ctidTraderAccountId = account_id
    request.symbolId = symbol_id
    request.orderType = 1  # MARKET
    request.tradeSide = 1 if direction == "BUY" else 2
    request.volume = volume
    request.relativeStopLoss = stop_units
    request.relativeTakeProfit = target_units
    request.clientOrderId = client_order_id.strip()
    request.label = "ForexSignalEngine-DEMO"
    request.comment = "DEMO-only automated strategy; protected market order."
    return request



def build_demo_amend_position_sltp_request(*, account_id: int, position_id: int,
                                            stop_loss, take_profit):
    """Build an account-scoped absolute SL/TP repair for an existing DEMO position."""
    from decimal import Decimal, InvalidOperation

    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in (account_id, position_id)):
        raise CTraderAuthError("DEMO protection repair identifiers must be positive integers.")
    try:
        stop = Decimal(str(stop_loss))
        target = Decimal(str(take_profit))
        if not all(value.is_finite() and value > 0 for value in (stop, target)):
            raise ValueError
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CTraderAuthError("DEMO protection repair prices must be finite and positive.") from exc
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAAmendPositionSLTPReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before amending protection.") from exc
    request = ProtoOAAmendPositionSLTPReq()
    request.ctidTraderAccountId = account_id
    request.positionId = position_id
    request.stopLoss = float(stop)
    request.takeProfit = float(target)
    return request


def build_demo_close_position_request(*, account_id: int, position_id: int, volume: int):
    """Build a full/partial position close request scoped to a positive DEMO position."""
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, position_id, volume)):
        raise CTraderAuthError("DEMO close account, position and volume must be positive integers.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAClosePositionReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before building close requests.") from exc
    request = ProtoOAClosePositionReq()
    request.ctidTraderAccountId = account_id
    request.positionId = position_id
    request.volume = volume
    return request


def build_demo_reconcile_request(account_id: int):
    """Request a broker position snapshot including attached protection orders."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive DEMO account ID is required.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAReconcileReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before building reconcile requests.") from exc
    request = ProtoOAReconcileReq()
    request.ctidTraderAccountId = account_id
    return request


def build_demo_order_details_request(*, account_id: int, order_id: int):
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, order_id)):
        raise CTraderAuthError("DEMO order details account and order IDs must be positive integers.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAOrderDetailsReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before building order details requests.") from exc
    request = ProtoOAOrderDetailsReq()
    request.ctidTraderAccountId = account_id
    request.orderId = order_id
    return request


def build_demo_cancel_order_request(*, account_id: int, order_id: int):
    """Cancel the unfilled remainder of a partially filled DEMO market order."""
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, order_id)):
        raise CTraderAuthError("DEMO cancel account and order IDs must be positive integers.")
    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOACancelOrderReq
    except ImportError as exc:
        raise CTraderAuthError("Install the official ctrader-open-api SDK before building cancel requests.") from exc
    request = ProtoOACancelOrderReq()
    request.ctidTraderAccountId = account_id
    request.orderId = order_id
    return request
