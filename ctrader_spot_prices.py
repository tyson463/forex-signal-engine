"""Read-only cTrader DEMO symbol metadata and spot-price snapshots."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import logging
import math
import time

logger = logging.getLogger(__name__)

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_account_list_request,
    build_application_auth_request,
    build_demo_account_auth_request,
    build_symbols_list_request,
    build_symbols_by_id_request,
    build_subscribe_spots_request,
    build_unsubscribe_spots_request,
)

from config import EXECUTION_SYMBOLS, WATCH_SYMBOLS

# Keep the spot-subscription gate identical to the candle strategy's
# executable-quote freshness limit. A 30s portfolio limit must not be used
# to declare a quote ready when the M1 strategy rejects it after 10s.
CANDLE_MAX_QUOTE_AGE_SECONDS = 10


def _normalise_symbol_name(value: str) -> str:
    return "".join(char for char in value.upper() if char.isalpha())


def _resolve_authorized_accounts(*, client_id, client_secret, access_token,
                                 account_id, timeout, authorized_accounts=None):
    """Reuse the scan's verified DEMO account list when it is already available."""
    if authorized_accounts is None:
        account_result = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=timeout,
        )
        accounts = account_result.get("accounts", [])
    else:
        accounts = authorized_accounts
    select_demo_account(accounts, account_id)
    return accounts


def _has_field(message, name: str) -> bool:
    try:
        return bool(message.HasField(name))
    except (AttributeError, ValueError, TypeError):
        return getattr(message, name, None) not in (None, 0, "")


def _price_from_relative(value, digits: int) -> float:
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise CTraderAuthError("Broker returned invalid symbol price precision.")
    try:
        price = Decimal(int(value)) / Decimal(100000)
        quantum = Decimal(1).scaleb(-digits)
        return float(price.quantize(quantum))
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise CTraderAuthError("Broker returned an invalid relative price.") from exc


def _timestamp_seconds(value):
    """Normalise cTrader epoch timestamps, which may be seconds or milliseconds."""
    try:
        timestamp = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(timestamp):
        return None
    if timestamp > 10_000_000_000:
        timestamp /= 1000.0
    return timestamp


def _quote_has_fresh_sides(quote, *, now_timestamp=None, max_age_seconds=None):
    """Require recently received broker snapshots for both executable sides.

    cTrader's first spot event after subscription contains its latest bid/ask,
    even when the market is closed. Its Unix timestamp describes the last spot
    update, not when this client received the current snapshot. Freshness must
    therefore use local receive timestamps; broker timestamps remain audit data.
    """
    if not isinstance(quote, dict):
        return False
    now = time.time() if now_timestamp is None else float(now_timestamp)
    max_age = CANDLE_MAX_QUOTE_AGE_SECONDS if max_age_seconds is None else float(max_age_seconds)
    for side in ("bid", "ask"):
        received = quote.get(f"{side}_received_at")
        timestamp = _timestamp_seconds(received if received is not None else quote.get(f"{side}_timestamp"))
        if timestamp is None:
            return False
        age = now - timestamp
        if not math.isfinite(age) or age < 0 or age > max_age:
            return False
    return True


def _merge_spot_quote(event, digits: int, previous=None, *, received_at=None):
    """Merge optional bid/ask fields across spot events for one symbol."""
    quote = dict(previous or {})
    timestamp = int(event.timestamp) if _has_field(event, "timestamp") else None
    received = time.time() if received_at is None else float(received_at)
    if _has_field(event, "bid"):
        quote["bid"] = _price_from_relative(event.bid, digits)
        if timestamp is not None:
            quote["bid_timestamp"] = timestamp
            quote["bid_received_at"] = received
    if _has_field(event, "ask"):
        quote["ask"] = _price_from_relative(event.ask, digits)
        if timestamp is not None:
            quote["ask_timestamp"] = timestamp
            quote["ask_received_at"] = received
    if "bid" not in quote or "ask" not in quote:
        return quote or None
    bid, ask = quote["bid"], quote["ask"]
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    quote["spread"] = round(ask - bid, digits)
    if _has_field(event, "timestamp"):
        quote["event_timestamp"] = int(event.timestamp)
    return quote


def _quote_is_snapshot_available(quote, *, now_timestamp=None):
    """A quote is usable only if both sides remain fresh when the snapshot ends."""
    if not isinstance(quote, dict) or not all(
        key in quote for key in ("bid", "ask", "bid_timestamp", "ask_timestamp",
                                 "bid_received_at", "ask_received_at")
    ):
        return False
    return _quote_has_fresh_sides(
        quote, now_timestamp=now_timestamp,
        max_age_seconds=CANDLE_MAX_QUOTE_AGE_SECONDS,
    )


def _has_any_fresh_quote(quotes, *, now_timestamp=None):
    """Return true only when at least one symbol has a complete fresh bid/ask."""
    return any(
        _quote_is_snapshot_available(quote, now_timestamp=now_timestamp)
        for quote in (quotes or {}).values()
    )


@serialize_ctrader_connection
def fetch_demo_symbols(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, timeout: float = 20.0,
):
    """Authenticate a confirmed demo account and return broker symbol IDs only."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Symbol lookup timeout must be between 0 and 60 seconds.")
    account_result = discover_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, timeout=timeout,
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
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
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
                elif stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth_request).addErrback(on_error)
                elif stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    stage["value"] = "symbols"
                    client.send(build_symbols_list_request(account_id)).addErrback(on_error)
                elif stage["value"] == "symbols" and message.payloadType == ProtoOASymbolsListRes().payloadType:
                    response = Protobuf.extract(message)
                    matched = []
                    wanted = set(WATCH_SYMBOLS)
                    for item in response.symbol:
                        name = str(getattr(item, "symbolName", "") or "")
                        symbol_id = getattr(item, "symbolId", None)
                        if name and symbol_id and _normalise_symbol_name(name) in wanted:
                            matched.append({"symbol_id": int(symbol_id), "symbol_name": name})
                    found = {_normalise_symbol_name(item["symbol_name"]) for item in matched}
                    finish(value={
                        "mode": "DEMO", "account_id": account_id,
                        "account_classification_confirmed": True, "read_only": True,
                        "orders_submitted": False, "market_prices_available": False,
                        "available_symbol_count": len(response.symbol),
                        "major_pairs_found": matched, "major_pairs_found_count": len(matched),
                        "major_pairs_missing": [pair for pair in WATCH_SYMBOLS if pair not in found],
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


@serialize_ctrader_connection
def fetch_demo_spot_prices(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, symbols=None, timeout: float = 15.0,
    authorized_accounts: list[dict] | None = None,
):
    """Return a bounded read-only snapshot; absent broker fields stay unavailable."""
    selected_symbols = tuple(symbols) if symbols is not None else tuple(EXECUTION_SYMBOLS)
    if not selected_symbols or any(symbol not in WATCH_SYMBOLS for symbol in selected_symbols):
        raise CTraderAuthError("Spot snapshot symbols must be selected from the configured DEMO watchlist.")
    if len(set(selected_symbols)) != len(selected_symbols):
        raise CTraderAuthError("Spot snapshot symbols must be unique.")
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Spot snapshot timeout must be between 0 and 60 seconds.")
    accounts = _resolve_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, account_id=account_id,
        timeout=timeout, authorized_accounts=authorized_accounts,
    )
    account_auth_request = build_demo_account_auth_request(accounts, account_id, access_token)
    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
            ProtoOASymbolsListRes, ProtoOASymbolByIdRes, ProtoOASubscribeSpotsRes,
            ProtoOASpotEvent,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        metadata = {}
        symbol_names = {}
        quotes = {}
        subscribed_ids = []
        diagnostic = {"stage": "application_auth", "subscription_ack_received": False,
                      "subscribed_symbol_ids": [], "spot_event_count": 0,
                      "spot_event_symbol_ids": [], "last_payload_type": None,
                      "metadata_symbol_ids": [], "metadata_missing_symbol_ids": [],
                      "broker_error_code": None, "broker_error_description": None}

        def stop_client():
            try:
                client.stopService()
            except Exception:
                pass

        def snapshot():
            retrieved = datetime.now(timezone.utc).isoformat()
            logger.info(
                "cTrader DEMO spot snapshot stage=%s ack=%s events=%s symbols=%s quotes=%s",
                diagnostic["stage"], diagnostic["subscription_ack_received"],
                diagnostic["spot_event_count"], diagnostic["spot_event_symbol_ids"],
                sorted(quotes),
            )
            rows = []
            for pair in selected_symbols:
                symbol_id = symbol_names.get(pair, {}).get("symbol_id")
                quote = quotes.get(symbol_id) if symbol_id is not None else None
                if _quote_is_snapshot_available(quote, now_timestamp=time.time()):
                    rows.append({
                        "symbol": pair, "symbol_id": symbol_id,
                        "symbol_name": symbol_names[pair]["symbol_name"],
                        "digits": metadata[symbol_id]["digits"],
                        **quote, "status": "available",
                    })
                else:
                    rows.append({
                        "symbol": pair, "symbol_id": symbol_id,
                        "symbol_name": symbol_names.get(pair, {}).get("symbol_name"),
                        "digits": metadata.get(symbol_id, {}).get("digits"),
                        "bid": None, "ask": None, "spread": None,
                        "event_timestamp": None, "status": "unavailable",
                        "reason": "quote_snapshot_stale" if quote else "quote_unavailable",
                    })
            return {
                "mode": "DEMO", "account_id": account_id,
                "account_classification_confirmed": True, "read_only": True,
                "orders_submitted": False, "retrieved_at": retrieved,
                "market_prices_available": any(row["status"] == "available" for row in rows),
                "complete": all(row["status"] == "available" for row in rows),
                "market_data_diagnostics": diagnostic,
                "prices": rows,
            }

        def finish(error=None):
            if result.done():
                return
            # Closing the cTrader client tears down its spot subscriptions.
            # Do not send an asynchronous unsubscribe and immediately stop the
            # service: that cancels the unsubscribe Deferred and produces an
            # unhandled Twisted timeout during normal snapshot cleanup.
            stop_client()
            if error is not None:
                result.set_exception(error)
            else:
                result.set_result(snapshot())

        def on_error(failure):
            logger.error("cTrader market-data transport failure at stage=%s: %s", stage["value"], failure)
            # A transport timeout after the spot subscription is established
            # must not discard already received, still-fresh quotes for every
            # other symbol. snapshot() revalidates each bid/ask receive time;
            # missing or stale symbols remain explicitly unavailable and can
            # never reach execution as usable prices.
            if stage["value"] == "spots" and _has_any_fresh_quote(quotes, now_timestamp=time.time()):
                diagnostic["transport_partial_snapshot"] = True
                diagnostic["transport_error"] = str(failure)[:240]
                logger.warning(
                    "cTrader DEMO spot transport ended after partial fresh snapshot; "
                    "returning per-symbol availability instead of failing all symbols"
                )
                finish()
                return
            finish(CTraderAuthError("Read-only DEMO market-data request failed; inspect service logs for the transport error."))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                diagnostic["last_payload_type"] = int(message.payloadType)
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    error = Protobuf.extract(message)
                    diagnostic["broker_error_code"] = str(getattr(error, "errorCode", "unknown"))
                    diagnostic["broker_error_description"] = str(getattr(error, "description", "") or "")[:240]
                    logger.error("cTrader market-data broker error at stage=%s code=%s description=%s",
                                 stage["value"], diagnostic["broker_error_code"], diagnostic["broker_error_description"])
                    finish(CTraderAuthError("cTrader rejected the read-only DEMO market-data request; inspect service logs for its error code."))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    diagnostic["stage"] = stage["value"]
                    client.send(account_auth_request).addErrback(on_error)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    stage["value"] = "symbols"
                    diagnostic["stage"] = stage["value"]
                    client.send(build_symbols_list_request(account_id)).addErrback(on_error)
                    return
                if stage["value"] == "symbols" and message.payloadType == ProtoOASymbolsListRes().payloadType:
                    response = Protobuf.extract(message)
                    for item in response.symbol:
                        name = str(getattr(item, "symbolName", "") or "")
                        symbol_id = int(getattr(item, "symbolId", 0) or 0)
                        pair = _normalise_symbol_name(name)
                        if pair in selected_symbols and symbol_id:
                            symbol_names[pair] = {"symbol_id": symbol_id, "symbol_name": name}
                    ids = [symbol_names[pair]["symbol_id"] for pair in selected_symbols if pair in symbol_names]
                    if len(ids) != len(selected_symbols):
                        finish()
                        return
                    stage["value"] = "metadata"
                    diagnostic["stage"] = stage["value"]
                    client.send(build_symbols_by_id_request(account_id, ids)).addErrback(on_error)
                    return
                if stage["value"] == "metadata" and message.payloadType == ProtoOASymbolByIdRes().payloadType:
                    response = Protobuf.extract(message)
                    ids = [symbol_names[pair]["symbol_id"] for pair in selected_symbols]
                    # The light-symbol response already maps each requested ID to
                    # its pair. Full symbol metadata is keyed by symbolId; do not
                    # require symbolName to be repeated in this response.
                    for item in response.symbol:
                        symbol_id = int(getattr(item, "symbolId", 0) or 0)
                        digits = int(getattr(item, "digits", -1))
                        if symbol_id in ids and 0 <= digits <= 10:
                            metadata[symbol_id] = {"digits": digits}
                    diagnostic["metadata_symbol_ids"] = sorted(metadata)
                    diagnostic["metadata_missing_symbol_ids"] = sorted(set(ids) - set(metadata))
                    logger.info(
                        "cTrader symbol metadata received: symbols=%d matched=%d missing_ids=%s",
                        len(response.symbol), len(metadata), diagnostic["metadata_missing_symbol_ids"],
                    )
                    if set(metadata) != set(ids):
                        diagnostic["stage"] = "metadata_incomplete"
                        finish()
                        return
                    stage["value"] = "subscribe_ack"
                    diagnostic["stage"] = stage["value"]
                    subscribed_ids.extend(ids)
                    client.send(build_subscribe_spots_request(account_id, ids)).addErrback(on_error)
                    return
                if stage["value"] == "subscribe_ack" and message.payloadType == ProtoOASubscribeSpotsRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(getattr(response, "ctidTraderAccountId", 0)) != account_id:
                        finish(CTraderAuthError("cTrader acknowledged a different DEMO account subscription."))
                        return
                    # ProtoOASubscribeSpotsRes contains only the account ID;
                    # the symbol IDs are carried by the request, not echoed in
                    # the acknowledgement. A matching account ID confirms that
                    # the requested subscription was queued.
                    diagnostic["subscription_ack_received"] = True
                    acknowledged = sorted(subscribed_ids)
                    diagnostic["subscribed_symbol_ids"] = acknowledged
                    stage["value"] = "spots"
                    diagnostic["stage"] = stage["value"]
                    logger.info("cTrader spot subscription acknowledged for %d DEMO symbols", len(acknowledged))
                    return
                if message.payloadType == ProtoOASpotEvent().payloadType:
                    diagnostic["spot_event_count"] += 1
                    event = Protobuf.extract(message)
                    event_symbol_id = int(getattr(event, "symbolId", 0))
                    seen_ids = set(diagnostic["spot_event_symbol_ids"])
                    if event_symbol_id and event_symbol_id not in seen_ids:
                        diagnostic["spot_event_symbol_ids"].append(event_symbol_id)
                    # Spot events can arrive immediately after the subscribe request,
                    # including before its acknowledgement. The request has already
                    # been sent in the subscribe_ack stage, so buffer valid events
                    # rather than dropping the initial quote and waiting for a change.
                    if stage["value"] not in {"subscribe_ack", "spots"}:
                        return
                    if int(getattr(event, "ctidTraderAccountId", 0)) != account_id:
                        return
                    symbol_id = event_symbol_id
                    if symbol_id not in metadata:
                        return
                    pair = next((p for p, item in symbol_names.items() if item["symbol_id"] == symbol_id), None)
                    if not pair:
                        return
                    # Stamp receipt locally. The broker timestamp is retained
                    # separately because it represents the last price update,
                    # not the time this latest snapshot reached the client.
                    quote = _merge_spot_quote(
                        event, metadata[symbol_id]["digits"], quotes.get(symbol_id),
                        received_at=time.time(),
                    )
                    if quote is None:
                        return
                    quotes[symbol_id] = quote
                    # cTrader can replay an old initial spot snapshot immediately
                    # after subscription. Keep listening until both sides for every
                    # requested symbol have independently fresh timestamps.
                    all_symbols_fresh = all(
                        symbol_names.get(pair, {}).get("symbol_id") in quotes
                        and _quote_has_fresh_sides(quotes[symbol_names[pair]["symbol_id"]])
                        for pair in selected_symbols
                    )
                    if all_symbols_fresh:
                        finish()
            except Exception:
                logger.exception("Unexpected cTrader market-data response at stage=%s", stage["value"])
                finish(CTraderAuthError("cTrader returned an unreadable DEMO market-data response; inspect service logs."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish)

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("Read-only DEMO spot snapshot timed out.") from exc
