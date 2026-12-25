"""Read-only cTrader DEMO deal history retrieval for execution-cost reconciliation.

This module only requests broker history. It never submits, modifies, or closes orders.
"""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeout

from ctrader_connection_lock import serialize_ctrader_connection
from ctrader_accounts import (
    _configure_response_timeout, _get_reactor, discover_authorized_accounts,
)
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_application_auth_request, build_demo_account_auth_request,
)


def validate_deal_history_window(from_timestamp: int, to_timestamp: int) -> None:
    """Validate cTrader's millisecond history bounds without coercion."""
    if (
        isinstance(from_timestamp, bool) or isinstance(to_timestamp, bool)
        or not isinstance(from_timestamp, int) or not isinstance(to_timestamp, int)
        or from_timestamp <= 0 or to_timestamp <= from_timestamp
        or to_timestamp > 2147483646000
    ):
        raise CTraderAuthError("Deal-history time window is invalid.")


@serialize_ctrader_connection
def fetch_demo_deal_history(
    *, client_id: str, client_secret: str, access_token: str, account_id: int,
    from_timestamp: int, to_timestamp: int, timeout: float = 20.0,
):
    """Fetch broker-confirmed DEMO deals for a bounded time range; read-only."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive DEMO account ID is required.")
    validate_deal_history_window(from_timestamp, to_timestamp)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Deal-history timeout must be between 0 and 60 seconds.")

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
            ProtoOADealListReq, ProtoOADealListRes,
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
            finish(error=CTraderAuthError(
                f"cTrader DEMO deal-history transport failed at {stage['value']}."
            ))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish(error=CTraderAuthError(
                        f"cTrader rejected the DEMO deal-history request at {stage['value']}."
                    ))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth).addErrback(on_error)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    auth_response = Protobuf.extract(message)
                    if int(auth_response.ctidTraderAccountId) != account_id:
                        finish(error=CTraderAuthError("cTrader authenticated a different DEMO account."))
                        return
                    request = ProtoOADealListReq()
                    request.ctidTraderAccountId = account_id
                    request.fromTimestamp = from_timestamp
                    request.toTimestamp = to_timestamp
                    stage["value"] = "history"
                    client.send(request).addErrback(on_error)
                    return
                if stage["value"] == "history" and message.payloadType == ProtoOADealListRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(response.ctidTraderAccountId) != account_id:
                        finish(error=CTraderAuthError("Deal history belongs to a different DEMO account."))
                        return
                    finish(value=response)
            except CTraderAuthError as exc:
                finish(error=exc)
            except Exception:
                finish(error=CTraderAuthError("cTrader returned malformed DEMO deal-history data."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(
            max(timeout, 45.0), finish, None,
            CTraderAuthError("cTrader DEMO deal-history request timed out."),
        )

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader DEMO deal-history request timed out.") from exc
