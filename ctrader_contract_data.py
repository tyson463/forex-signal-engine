"""Retrieve complete broker contract metadata for one configured DEMO FX major."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_contracts import ContractMetadataError, parse_symbol_contract
from ctrader_session import (
    build_application_auth_request, build_demo_account_auth_request,
    build_symbols_list_request, build_symbols_by_id_request,
)
from config import WATCH_SYMBOLS


def _normalise(name):
    return "".join(ch for ch in str(name).upper() if ch.isalpha())


@serialize_ctrader_connection
def fetch_demo_symbol_contract(*, client_id, client_secret, access_token,
                               account_id, symbol, timeout=20.0, authorized_accounts=None):
    """Return matched light/full contract metadata; read-only DEMO only."""
    wanted = _normalise(symbol)
    if wanted not in {_normalise(symbol) for symbol in WATCH_SYMBOLS}:
        raise CTraderAuthError("Only configured DEMO watchlist symbols are supported.")
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Contract metadata timeout must be between 0 and 60 seconds.")
    accounts = authorized_accounts
    if accounts is None:
        authorised = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=timeout,
        )
        accounts = authorised.get("accounts", [])
    select_demo_account(accounts, account_id)
    account_auth = build_demo_account_auth_request(accounts, account_id, access_token)
    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes, ProtoOAAccountAuthRes, ProtoOAErrorRes,
            ProtoOASymbolsListRes, ProtoOASymbolByIdRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        light = None
        symbol_id = None

        def finish(value=None, error=None):
            if result.done():
                return
            try:
                client.stopService()
            except Exception:
                pass
            if error is not None:
                result.set_exception(error)
            else:
                result.set_result(value)

        def on_error(_failure):
            finish(error=CTraderAuthError("Read-only DEMO contract metadata request failed."))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            nonlocal light, symbol_id
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish(error=CTraderAuthError("cTrader rejected the DEMO contract metadata request."))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth).addErrback(on_error)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(response.ctidTraderAccountId) != account_id:
                        finish(error=CTraderAuthError("cTrader authenticated a different DEMO account."))
                        return
                    stage["value"] = "symbols"
                    client.send(build_symbols_list_request(account_id)).addErrback(on_error)
                    return
                if stage["value"] == "symbols" and message.payloadType == ProtoOASymbolsListRes().payloadType:
                    response = Protobuf.extract(message)
                    matches = [
                        item for item in response.symbol
                        if _normalise(getattr(item, "symbolName", "")) == wanted
                    ]
                    if len(matches) != 1:
                        finish(error=CTraderAuthError("Broker symbol is missing or ambiguous for this DEMO account."))
                        return
                    light = matches[0]
                    symbol_id = int(light.symbolId)
                    stage["value"] = "full_metadata"
                    client.send(build_symbols_by_id_request(account_id, [symbol_id])).addErrback(on_error)
                    return
                if stage["value"] == "full_metadata" and message.payloadType == ProtoOASymbolByIdRes().payloadType:
                    response = Protobuf.extract(message)
                    matches = [item for item in response.symbol if int(item.symbolId) == symbol_id]
                    if len(matches) != 1:
                        finish(error=CTraderAuthError("Full broker contract metadata is missing or ambiguous."))
                        return
                    contract = parse_symbol_contract(light, matches[0], expected_symbol_id=symbol_id)
                    finish(value={
                        "mode": "DEMO", "account_id": account_id,
                        "account_classification_confirmed": True,
                        "read_only": True, "orders_submitted": False,
                        "contract": contract,
                    })
            except (CTraderAuthError, ContractMetadataError) as exc:
                # These exception messages are authored by our validation code and
                # contain field/reason diagnostics only. Do not include broker
                # payloads, tokens, account identifiers, or raw protobuf objects.
                safe_reason = str(exc).strip() or "unspecified validation failure"
                finish(error=CTraderAuthError(
                    f"Broker contract metadata failed validation "
                    f"({type(exc).__name__}): {safe_reason}"
                ))
            except Exception:
                finish(error=CTraderAuthError("cTrader returned malformed DEMO contract metadata."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("DEMO contract metadata request timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("DEMO contract metadata request timed out.") from exc
