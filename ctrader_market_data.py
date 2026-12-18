"""Read-only symbol metadata retrieval from an explicitly verified cTrader demo account."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_application_auth_request,
    build_demo_account_auth_request,
    build_symbols_list_request,
)

from config import MAJOR_PAIRS, RESEARCH_CROSS_PAIRS, WATCH_SYMBOLS, GOLD_SYMBOL


def _normalise_symbol_name(value: str) -> str:
    return "".join(char for char in value.upper() if char.isalpha())


@serialize_ctrader_connection
def fetch_demo_symbols(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, timeout: float = 20.0,
):
    """Authenticate a confirmed demo account and return read-only symbol IDs.

    This function does not request quotes, subscribe to prices, or submit orders.
    Research crosses are reported separately and are not execution-enabled.
    """
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Symbol lookup timeout must be between 0 and 60 seconds.")

    account_result = discover_authorized_accounts(
        client_id=client_id,
        client_secret=client_secret,
        access_token=access_token,
        timeout=timeout,
    )
    accounts = account_result.get("accounts", [])
    select_demo_account(accounts, account_id)
    account_auth_request = build_demo_account_auth_request(accounts, account_id, access_token)

    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes,
            ProtoOAApplicationAuthRes,
            ProtoOAErrorRes,
            ProtoOASymbolsListRes,
        )

        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}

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
            finish(error=CTraderAuthError("Read-only demo symbol request failed."))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish(error=CTraderAuthError("cTrader rejected the read-only demo request."))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth_request).addErrback(on_error)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    stage["value"] = "symbols"
                    client.send(build_symbols_list_request(account_id)).addErrback(on_error)
                    return
                if stage["value"] == "symbols" and message.payloadType == ProtoOASymbolsListRes().payloadType:
                    response = Protobuf.extract(message)
                    available = []
                    matched = []
                    wanted = set(WATCH_SYMBOLS)
                    for item in response.symbol:
                        name = str(getattr(item, "symbolName", "") or "")
                        symbol_id = getattr(item, "symbolId", None)
                        if not name or not symbol_id:
                            continue
                        record = {"symbol_id": int(symbol_id), "symbol_name": name}
                        available.append(record)
                        if _normalise_symbol_name(name) in wanted:
                            matched.append(record)
                    found = {_normalise_symbol_name(item["symbol_name"]) for item in matched}
                    major_found = [item for item in matched if _normalise_symbol_name(item["symbol_name"]) in MAJOR_PAIRS]
                    crosses_found = [item for item in matched if _normalise_symbol_name(item["symbol_name"]) in RESEARCH_CROSS_PAIRS]
                    gold_found = [item for item in matched if _normalise_symbol_name(item["symbol_name"]) == GOLD_SYMBOL]
                    finish(value={
                        "mode": "DEMO",
                        "account_id": account_id,
                        "account_classification_confirmed": True,
                        "read_only": True,
                        "orders_submitted": False,
                        "market_prices_available": False,
                        "available_symbol_count": len(available),
                        "major_pairs_found": major_found,
                        "major_pairs_found_count": len(major_found),
                        "major_pairs_missing": [pair for pair in MAJOR_PAIRS if pair not in found],
                        "research_cross_pairs_found": crosses_found,
                        "research_cross_pairs_found_count": len(crosses_found),
                        "research_cross_pairs_missing": [pair for pair in RESEARCH_CROSS_PAIRS if pair not in found],
                        "gold_found": gold_found,
                        "gold_available": bool(gold_found),
                    })
            except Exception:
                finish(error=CTraderAuthError("cTrader returned an unreadable symbol-list response."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("Read-only demo symbol lookup timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("Read-only demo symbol lookup timed out.") from exc
