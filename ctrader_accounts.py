"""Read-only cTrader demo account discovery over the official Open API SDK.

This module performs application auth and account-list retrieval only. It never
authenticates a trading account, requests prices, or creates/modifies orders.
"""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeout
import threading

from ctrader_auth import CTraderAuthError
from ctrader_session import build_application_auth_request, build_account_list_request

_REACTOR = None
_REACTOR_THREAD = None
_REACTOR_LOCK = threading.Lock()
_REACTOR_READY = threading.Event()


def _get_reactor():
    """Start Twisted's reactor once in a dedicated daemon thread."""
    global _REACTOR, _REACTOR_THREAD
    with _REACTOR_LOCK:
        if _REACTOR is None:
            from twisted.internet import reactor
            _REACTOR = reactor

            def run():
                reactor.callWhenRunning(_REACTOR_READY.set)
                reactor.run(installSignalHandlers=False)

            _REACTOR_THREAD = threading.Thread(
                target=run, name="ctrader-openapi-reactor", daemon=True
            )
            _REACTOR_THREAD.start()
    if not _REACTOR_READY.wait(timeout=10):
        raise CTraderAuthError("cTrader connection worker did not start.")
    return _REACTOR


def _account_summary(account):
    """Return only the account ID and explicit demo/live classification."""
    account_id = getattr(account, "ctidTraderAccountId", None)
    has_field = getattr(account, "HasField", None)
    try:
        has_live = bool(has_field("isLive")) if callable(has_field) else False
    except (ValueError, TypeError):
        has_live = False
    return {
        "ctidTraderAccountId": int(account_id) if account_id else None,
        "isLive": bool(getattr(account, "isLive")) if has_live else None,
        "classification_confirmed": has_live,
    }


def discover_authorized_accounts(
    *, client_id: str, client_secret: str, access_token: str, timeout: float = 20.0
):
    """Fetch the user's authorised account list from cTrader DEMO endpoint."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Discovery timeout must be between 0 and 60 seconds.")

    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes,
            ProtoOAGetAccountListByAccessTokenRes,
            ProtoOAErrorRes,
        )

        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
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

        def on_error(failure):
            finish(error=CTraderAuthError("cTrader demo account discovery request failed."))

        def on_connected(_client):
            deferred = client.send(build_application_auth_request(client_id, client_secret))
            deferred.addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish(error=CTraderAuthError("cTrader rejected the read-only discovery request."))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_list"
                    client.send(build_account_list_request(access_token)).addErrback(on_error)
                    return
                if stage["value"] == "account_list" and message.payloadType == ProtoOAGetAccountListByAccessTokenRes().payloadType:
                    response = Protobuf.extract(message)
                    accounts = [_account_summary(item) for item in response.ctidTraderAccount]
                    scope = (
                        int(response.permissionScope)
                        if response.HasField("permissionScope") else None
                    )
                    finish(value={
                        "mode": "DEMO",
                        "accounts": accounts,
                        "account_count": len(accounts),
                        "permission_scope": scope,
                        "trade_permission_confirmed": scope == 1,
                        "live_trading_enabled": False,
                        "orders_submitted": False,
                    })
            except Exception:
                finish(error=CTraderAuthError("cTrader returned an unreadable account-list response."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(timeout, finish, None, CTraderAuthError("cTrader demo account discovery timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=timeout + 5)
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader demo account discovery timed out.") from exc
