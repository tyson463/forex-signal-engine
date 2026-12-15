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
    application_req, _, _, _ = _messages()
    request = application_req()
    request.clientId = client_id
    request.clientSecret = client_secret
    return request


def build_account_list_request(access_token: str):
    """Request only accounts explicitly granted by the cTrader account owner."""
    if not access_token:
        raise CTraderAuthError("A cTrader access token is required.")
    _, account_list_req, _, _ = _messages()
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
    _, _, account_auth_req, _ = _messages()
    request = account_auth_req()
    request.ctidTraderAccountId = selected_id
    request.accessToken = access_token
    return request
