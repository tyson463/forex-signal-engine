"""Read-only cTrader demo account discovery over the official Open API SDK.

This module performs application auth and account-list retrieval only. It never
authenticates a trading account, requests prices, or creates/modifies orders.
"""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout
import hashlib
import logging
import threading
import time

from ctrader_auth import CTraderAuthError
from ctrader_session import build_application_auth_request, build_account_list_request

logger = logging.getLogger(__name__)

_REACTOR = None
_REACTOR_THREAD = None
_REACTOR_LOCK = threading.Lock()
_REACTOR_READY = threading.Event()

# A short-lived cache avoids repeatedly asking cTrader for the same authorised
# account list during one read-only scan. The cache key is a one-way token hash;
# raw access tokens are never retained here.
_ACCOUNT_CACHE_TTL_SECONDS = 300
_ACCOUNT_CACHE_LOCK = threading.Lock()
_ACCOUNT_CACHE = {}


def _configure_response_timeout(client, timeout):
    """Give every Open API request a bounded response window, not the SDK's 5s default."""
    response_timeout = max(45.0, min(float(timeout), 60.0))
    original_send = client.send

    def send_with_timeout(message, *args, **kwargs):
        kwargs.setdefault("responseTimeoutInSeconds", response_timeout)
        return original_send(message, *args, **kwargs)

    client.send = send_with_timeout
    return client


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


@serialize_ctrader_connection
def discover_authorized_accounts(
    *, client_id: str, client_secret: str, access_token: str, timeout: float = 20.0
):
    """Fetch the user's authorised account list from cTrader DEMO endpoint."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Discovery timeout must be between 0 and 60 seconds.")

    cache_key = hashlib.sha256(
        (str(client_id) + ":" + str(access_token)).encode("utf-8")
    ).hexdigest()
    now = time.monotonic()
    with _ACCOUNT_CACHE_LOCK:
        cached = _ACCOUNT_CACHE.get(cache_key)
        if cached and now - cached["stored_at"] < _ACCOUNT_CACHE_TTL_SECONDS:
            return {
                **cached["value"],
                "accounts": [dict(item) for item in cached["value"]["accounts"]],
                "cache_hit": True,
            }
        if cached:
            _ACCOUNT_CACHE.pop(cache_key, None)

    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoHeartbeatEvent
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes,
            ProtoOAGetAccountListByAccessTokenRes,
            ProtoOAErrorRes,
        )

        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        heartbeat_call = {"call": None}

        def send_heartbeat():
            if result.done():
                return
            try:
                connected = client.whenConnected()
                connected.addCallbacks(
                    lambda protocol: protocol.heartbeat(),
                    lambda failure: logger.warning(
                        "cTrader DEMO heartbeat dispatch failed detail=%s",
                        str(getattr(failure, "value", failure))[:180],
                    ),
                )
            except Exception:
                logger.exception("cTrader DEMO heartbeat dispatch failed")
            if not result.done():
                heartbeat_call["call"] = reactor.callLater(8.0, send_heartbeat)

        def finish(value=None, error=None):
            if result.done():
                return
            if heartbeat_call["call"] is not None and heartbeat_call["call"].active():
                heartbeat_call["call"].cancel()
            try:
                client.stopService()
            except Exception:
                pass
            if error is not None:
                result.set_exception(error)
            else:
                result.set_result(value)

        def on_error(failure):
            failure_value = getattr(failure, "value", failure)
            failure_type = type(failure_value).__name__
            failure_detail = str(failure_value)[:240]
            logger.error(
                "cTrader DEMO account discovery transport failure at stage=%s failure_type=%s detail=%s",
                stage["value"], failure_type, failure_detail,
            )
            finish(error=CTraderAuthError("cTrader demo account discovery request failed."))

        def on_connected(_client):
            logger.warning("cTrader DEMO TCP/TLS connection established; sending application auth request")
            heartbeat_call["call"] = reactor.callLater(8.0, send_heartbeat)
            deferred = client.send(build_application_auth_request(client_id, client_secret))
            deferred.addCallbacks(
                lambda response: logger.info(
                    "cTrader DEMO application-auth request completed response_type=%s",
                    type(response).__name__,
                ),
                on_error,
            )

        def on_disconnected(_client, reason):
            reason_value = getattr(reason, "value", reason)
            logger.error(
                "cTrader DEMO connection disconnected at stage=%s reason_type=%s reason=%s; ending this attempt so the next scheduled scan can reconnect",
                stage["value"], type(reason_value).__name__, str(reason_value)[:240],
            )
            # A disconnected client cannot complete account discovery. Resolve the
            # in-flight attempt immediately; the caller records the failure and the
            # next scheduled scan creates a fresh client/socket. This avoids holding
            # the serialized cTrader connection lock until the long timeout expires.
            finish(error=CTraderAuthError(
                "cTrader demo connection disconnected; a fresh connection will be attempted on the next scan."
            ))

        def on_message(_client, message):
            try:
                logger.info(
                    "cTrader DEMO response received at stage=%s payload_type=%s",
                    stage["value"], int(message.payloadType),
                )
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    error = Protobuf.extract(message)
                    error_code = str(getattr(error, "errorCode", "") or "UNKNOWN")[:80]
                    description = str(getattr(error, "description", "") or "")[:180]
                    account_id = (
                        int(error.ctidTraderAccountId)
                        if hasattr(error, "HasField") and error.HasField("ctidTraderAccountId")
                        else None
                    )
                    logger.error(
                        "cTrader DEMO account discovery broker error at stage=%s code=%s account_id=%s description=%s",
                        stage["value"], error_code, account_id, description,
                    )
                    detail = f"cTrader rejected the read-only discovery request ({error_code})"
                    if description:
                        detail += f": {description}"
                    finish(error=CTraderAuthError(detail))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    logger.warning("cTrader DEMO application authentication accepted")
                    stage["value"] = "account_list"
                    logger.warning("cTrader DEMO account-list request dispatching")
                    deferred = client.send(build_account_list_request(access_token))
                    deferred.addCallbacks(
                        lambda response: logger.info(
                            "cTrader DEMO account-list request completed response_type=%s",
                            type(response).__name__,
                        ),
                        on_error,
                    )
                    return
                if stage["value"] == "account_list" and message.payloadType == ProtoOAGetAccountListByAccessTokenRes().payloadType:
                    response = Protobuf.extract(message)
                    accounts = [_account_summary(item) for item in response.ctidTraderAccount]
                    scope = (
                        int(response.permissionScope)
                        if response.HasField("permissionScope") else None
                    )
                    value = {
                        "mode": "DEMO",
                        "accounts": accounts,
                        "account_count": len(accounts),
                        "permission_scope": scope,
                        "trade_permission_confirmed": scope == 1,
                        "live_trading_enabled": False,
                        "orders_submitted": False,
                    }
                    logger.warning(
                        "cTrader DEMO account-list response accepted account_count=%s permission_scope=%s",
                        len(accounts), scope,
                    )
                    with _ACCOUNT_CACHE_LOCK:
                        _ACCOUNT_CACHE[cache_key] = {
                            "stored_at": time.monotonic(),
                            "value": {
                                **value,
                                "accounts": [dict(item) for item in accounts],
                            },
                        }
                    finish(value=value)
            except Exception as exc:
                logger.exception(
                    "cTrader DEMO message handler failed at stage=%s exception_type=%s detail=%s",
                    stage["value"], type(exc).__name__, str(exc)[:240],
                )
                finish(error=CTraderAuthError("cTrader account discovery message handling failed; inspect service logs."))

        client.setConnectedCallback(on_connected)
        client.setDisconnectedCallback(on_disconnected)
        client.setMessageReceivedCallback(on_message)
        logger.info("Starting cTrader DEMO Open API client host=%s port=%s", EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("cTrader demo account discovery timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader demo account discovery timed out.") from exc
