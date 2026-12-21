"""Fetch live broker conversion-chain quotes from a verified cTrader DEMO account."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout
from datetime import datetime, timezone
import time
import logging

logger = logging.getLogger(__name__)

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_application_auth_request, build_demo_account_auth_request,
    build_conversion_symbols_request, build_symbols_by_id_request,
    build_subscribe_spots_request, build_unsubscribe_spots_request,
)
from conversion_chain import validate_conversion_chain
from ctrader_spot_prices import _merge_spot_quote
from currency_conversion import ConversionQuote, conversion_rate


@serialize_ctrader_connection
def fetch_demo_conversion_quotes(
    *, client_id: str, client_secret: str, access_token: str, account_id: int,
    source_asset_id: int, deposit_asset_id: int, timeout: float = 15.0,
    authorized_accounts: list[dict] | None = None,
) -> dict:
    """Fetch cTrader's ordered quote-asset->deposit-asset route and fresh bid/ask."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive DEMO account ID is required.")
    if any(isinstance(x, bool) or not isinstance(x, int) or x <= 0
           for x in (source_asset_id, deposit_asset_id)):
        raise CTraderAuthError("Conversion asset IDs must be positive integers.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Conversion quote timeout must be between 0 and 60 seconds.")
    accounts = authorized_accounts
    if accounts is None:
        authorised = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=timeout,
        )
        accounts = authorised.get("accounts", [])
    select_demo_account(accounts, account_id)
    account_auth = build_demo_account_auth_request(accounts, account_id, access_token)
    if source_asset_id == deposit_asset_id:
        return {
            "mode": "DEMO", "account_id": account_id,
            "source_asset_id": source_asset_id, "deposit_asset_id": deposit_asset_id,
            "conversion_rate": 1.0, "quotes": [], "same_currency": True,
        }
    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes, ProtoOAAccountAuthRes, ProtoOAErrorRes,
            ProtoOASymbolsForConversionRes, ProtoOASymbolByIdRes,
            ProtoOASubscribeSpotsRes, ProtoOASpotEvent,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        chain = []
        metadata = {}
        quotes = {}
        subscribed = []

        def finish(value=None, error=None):
            if result.done():
                return
            # Closing the cTrader client tears down its spot subscriptions.
            # Sending unsubscribe immediately before stopService leaves its
            # Deferred pending and can trigger an unhandled Twisted timeout.
            try:
                client.stopService()
            except Exception:
                pass
            if error:
                result.set_exception(error)
            else:
                result.set_result(value)

        def fail(failure):
            logger.warning(
                "cTrader DEMO conversion request transport failure stage=%s error=%s",
                stage["value"], str(getattr(failure, "value", failure))[:180],
            )
            finish(error=CTraderAuthError(
                f"Read-only DEMO conversion request failed at {stage['value']}."
            ))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(fail)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    response = Protobuf.extract(message)
                    error_code = str(getattr(response, "errorCode", "") or "UNKNOWN")[:80]
                    description = str(getattr(response, "description", "") or "")[:160]
                    logger.warning(
                        "cTrader DEMO conversion request rejected stage=%s code=%s description=%s",
                        stage["value"], error_code, description,
                    )
                    finish(error=CTraderAuthError(
                        f"cTrader rejected the DEMO conversion request at {stage['value']} "
                        f"(code={error_code})."
                    ))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth).addErrback(fail)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(response.ctidTraderAccountId) != account_id:
                        finish(error=CTraderAuthError("cTrader authenticated a different DEMO account."))
                        return
                    stage["value"] = "chain"
                    client.send(build_conversion_symbols_request(
                        account_id, source_asset_id, deposit_asset_id
                    )).addErrback(fail)
                    return
                if stage["value"] == "chain" and message.payloadType == ProtoOASymbolsForConversionRes().payloadType:
                    response = Protobuf.extract(message)
                    chain.extend(validate_conversion_chain(
                        response.symbol, first_asset_id=source_asset_id,
                        last_asset_id=deposit_asset_id,
                    ))
                    ids = [item["symbol_id"] for item in chain]
                    stage["value"] = "metadata"
                    client.send(build_symbols_by_id_request(account_id, ids)).addErrback(fail)
                    return
                if stage["value"] == "metadata" and message.payloadType == ProtoOASymbolByIdRes().payloadType:
                    response = Protobuf.extract(message)
                    for item in response.symbol:
                        sid = int(getattr(item, "symbolId", 0) or 0)
                        digits = int(getattr(item, "digits", -1))
                        if sid in {x["symbol_id"] for x in chain} and 0 <= digits <= 10:
                            metadata[sid] = digits
                    if set(metadata) != {x["symbol_id"] for x in chain}:
                        finish(error=CTraderAuthError("Conversion symbol precision is incomplete."))
                        return
                    subscribed.extend(x["symbol_id"] for x in chain)
                    stage["value"] = "subscribe"
                    client.send(build_subscribe_spots_request(account_id, subscribed)).addErrback(fail)
                    return
                if stage["value"] == "subscribe" and message.payloadType == ProtoOASubscribeSpotsRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(getattr(response, "ctidTraderAccountId", 0)) != account_id:
                        finish(error=CTraderAuthError("Conversion subscription acknowledged for a different account."))
                        return
                    stage["value"] = "spots"
                    return
                if message.payloadType == ProtoOASpotEvent().payloadType and stage["value"] == "spots":
                    event = Protobuf.extract(message)
                    if int(getattr(event, "ctidTraderAccountId", 0)) != account_id:
                        return
                    sid = int(getattr(event, "symbolId", 0))
                    if sid not in metadata:
                        return
                    merged = _merge_spot_quote(event, metadata[sid], quotes.get(sid))
                    if merged is not None:
                        quotes[sid] = merged
                    if len(quotes) == len(chain) and all(
                        all(key in quotes[item["symbol_id"]] for key in ("bid", "ask", "bid_timestamp", "ask_timestamp"))
                        for item in chain
                    ):
                        now = time.time()
                        rows = []
                        for item in chain:
                            quote = quotes[item["symbol_id"]]
                            bid_timestamp = quote.get("bid_timestamp")
                            ask_timestamp = quote.get("ask_timestamp")
                            if bid_timestamp is None or ask_timestamp is None:
                                finish(error=CTraderAuthError("Conversion bid/ask timestamps are incomplete."))
                                return
                            # cTrader spot event timestamps are Unix milliseconds.
                            bid_age = now - (bid_timestamp / 1000.0)
                            ask_age = now - (ask_timestamp / 1000.0)
                            age = max(bid_age, ask_age)
                            timestamp = max(bid_timestamp, ask_timestamp)
                            rows.append({
                                **item, "digits": metadata[item["symbol_id"]],
                                "bid": quote["bid"], "ask": quote["ask"],
                                "bid_timestamp": bid_timestamp, "ask_timestamp": ask_timestamp,
                                "bid_age_seconds": bid_age, "ask_age_seconds": ask_age,
                                "event_timestamp": timestamp, "age_seconds": age,
                            })
                        if any(
                            row["bid_age_seconds"] < 0 or row["bid_age_seconds"] > 30
                            or row["ask_age_seconds"] < 0 or row["ask_age_seconds"] > 30
                            for row in rows
                        ):
                            finish(error=CTraderAuthError("A conversion quote is stale or has an invalid broker timestamp."))
                            return
                        rate_quotes = [
                            ConversionQuote(
                                symbol_id=row["symbol_id"],
                                base_asset_id=row["base_asset_id"],
                                quote_asset_id=row["quote_asset_id"],
                                bid=row["bid"], ask=row["ask"],
                                age_seconds=row["age_seconds"],
                            )
                            for row in rows
                        ]
                        rate = conversion_rate(
                            source_asset_id=source_asset_id,
                            target_asset_id=deposit_asset_id,
                            quotes=rate_quotes,
                            max_quote_age_seconds=30.0,
                        )
                        finish(value={
                            "mode": "DEMO", "account_id": account_id,
                            "source_asset_id": source_asset_id,
                            "deposit_asset_id": deposit_asset_id,
                            "conversion_rate": rate,
                            "retrieved_at": datetime.now(timezone.utc).isoformat(),
                            "same_currency": False, "quotes": rows,
                        })
            except Exception as exc:
                logger.exception(
                    "Invalid cTrader DEMO conversion response stage=%s error_type=%s",
                    stage["value"], type(exc).__name__,
                )
                finish(error=CTraderAuthError(
                    f"cTrader returned invalid conversion-chain data at {stage['value']}."
                ))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("DEMO conversion quote request timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("DEMO conversion quote request timed out.") from exc
