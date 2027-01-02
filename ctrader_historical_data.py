"""Read-only historical OHLC retrieval from a verified cTrader DEMO account."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_application_auth_request,
    build_demo_account_auth_request,
    build_symbols_list_request,
    build_symbols_by_id_request,
)
from ctrader_spot_prices import _normalise_symbol_name
from config import WATCH_SYMBOLS
from ctrader_trendbars import build_trendbars_request, decode_trendbars
from ctrader_tick_data import (
    MAX_TICK_WINDOW_MS, MAX_TO_TIMESTAMP_MS, build_tick_request, split_tick_windows,
    decode_tick_series, next_tick_page_to_timestamp,
    pair_bid_ask_ticks, summarize_spread_distribution, summarize_bid_ask_tick_maps,
)


def _map_broker_symbol_ids(symbol_rows, selected_symbols):
    """Resolve each requested normalized major-pair name to exactly one broker ID."""
    rows = {}
    for item in symbol_rows:
        name = _normalise_symbol_name(str(getattr(item, "symbolName", "") or ""))
        symbol_id = int(getattr(item, "symbolId", 0) or 0)
        if name in selected_symbols and symbol_id > 0:
            rows.setdefault(name, []).append(symbol_id)
    symbol_ids, errors = {}, {}
    for symbol in selected_symbols:
        matches = rows.get(symbol, [])
        if len(matches) == 1:
            symbol_ids[symbol] = matches[0]
        else:
            errors[symbol] = "Broker symbol was not found uniquely."
    return symbol_ids, errors


def _map_broker_symbol_digits(symbol_rows, symbol_ids):
    """Resolve broker price precision for each symbol ID without guessing."""
    rows = {}
    for item in symbol_rows:
        symbol_id = int(getattr(item, "symbolId", 0) or 0)
        if symbol_id > 0:
            rows.setdefault(symbol_id, []).append(item)
    digits_by_symbol, errors = {}, {}
    for symbol, symbol_id in symbol_ids.items():
        matches = rows.get(symbol_id, [])
        if len(matches) != 1:
            errors[symbol] = "Broker price precision was not returned uniquely."
            continue
        digits = int(getattr(matches[0], "digits", -1))
        if not 0 <= digits <= 10:
            errors[symbol] = "Broker returned invalid price precision."
            continue
        digits_by_symbol[symbol] = digits
    return digits_by_symbol, errors


def _resolve_authorized_accounts(*, client_id, client_secret, access_token,
                                 account_id, timeout, authorized_accounts=None):
    """Reuse a scan's already-verified DEMO account list when supplied."""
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


@serialize_ctrader_connection
def fetch_demo_historical_candles(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, symbol: str, period: str, count: int = 250,
    timeout: float = 25.0, authorized_accounts: list[dict] | None = None,
):
    """Fetch completed historical candles for one major pair; never submits orders."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if _normalise_symbol_name(symbol) not in WATCH_SYMBOLS:
        raise CTraderAuthError("Only configured DEMO watchlist symbols are supported.")
    if period not in {"M1", "M5", "M15", "H1", "H4"}:
        raise CTraderAuthError("Unsupported cTrader candle period.")
    if isinstance(count, bool) or not isinstance(count, int) or not 200 <= count <= 500:
        raise CTraderAuthError("Candle count must be between 200 and 500.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Historical-data timeout must be between 0 and 60 seconds.")

    if authorized_accounts is None:
        account_result = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=timeout,
        )
        accounts = account_result.get("accounts", [])
    else:
        accounts = authorized_accounts
    select_demo_account(accounts, account_id)
    account_auth_request = build_demo_account_auth_request(accounts, account_id, access_token)
    wanted = _normalise_symbol_name(symbol)
    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
            ProtoOASymbolsListRes, ProtoOASymbolByIdRes, ProtoOAGetTrendbarsRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        selected = {"symbol_id": None, "digits": None}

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
            failure_type = type(getattr(failure, "value", failure)).__name__
            finish(error=CTraderAuthError(
                f"cTrader DEMO historical-data transport failed at {stage['value']} ({failure_type})."
            ))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    error_response = Protobuf.extract(message)
                    error_code = str(getattr(error_response, "errorCode", "") or "UNKNOWN")[:80]
                    description = str(getattr(error_response, "description", "") or "")[:120]
                    detail = f"cTrader rejected historical request at {stage['value']} ({error_code})"
                    if description:
                        detail += f": {description}"
                    finish(error=CTraderAuthError(detail))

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
                    matches = [
                        int(item.symbolId) for item in response.symbol
                        if _normalise_symbol_name(str(getattr(item, "symbolName", "") or "")) == wanted
                        and int(getattr(item, "symbolId", 0) or 0) > 0
                    ]
                    if len(matches) != 1:
                        finish(error=CTraderAuthError("The requested major pair was not found uniquely in broker symbols."))
                        return
                    selected["symbol_id"] = matches[0]
                    stage["value"] = "metadata"
                    client.send(build_symbols_by_id_request(account_id, matches)).addErrback(on_error)
                    return
                if stage["value"] == "metadata" and message.payloadType == ProtoOASymbolByIdRes().payloadType:
                    response = Protobuf.extract(message)
                    rows = [item for item in response.symbol
                            if int(getattr(item, "symbolId", 0) or 0) == selected["symbol_id"]]
                    if len(rows) != 1:
                        finish(error=CTraderAuthError("Broker price precision for the selected pair is unavailable."))
                        return
                    digits = int(getattr(rows[0], "digits", -1))
                    if not 0 <= digits <= 10:
                        finish(error=CTraderAuthError("Broker returned invalid price precision."))
                        return
                    selected["digits"] = digits
                    stage["value"] = "trendbars"
                    request = build_trendbars_request(
                        account_id, selected["symbol_id"], period, count=count
                    )
                    client.send(request).addErrback(on_error)
                    return
                if stage["value"] == "trendbars" and message.payloadType == ProtoOAGetTrendbarsRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(getattr(response, "ctidTraderAccountId", 0)) != account_id:
                        finish(error=CTraderAuthError("Historical response belongs to a different account."))
                        return
                    if int(getattr(response, "period", 0)) != build_trendbars_request(
                        account_id, selected["symbol_id"], period, count=count
                    ).period:
                        finish(error=CTraderAuthError("Historical response timeframe did not match the request."))
                        return
                    candles = decode_trendbars(
                        response, digits=selected["digits"], period=period
                    )
                    finish(value={
                        "mode": "DEMO", "account_id": account_id,
                        "account_classification_confirmed": True,
                        "read_only": True, "orders_submitted": False,
                        "symbol": wanted, "symbol_id": selected["symbol_id"],
                        "digits": selected["digits"], "timeframe": period,
                        "requested_count": count, "returned_count": len(candles),
                        "has_more": bool(getattr(response, "hasMore", False)),
                        "candles": candles,
                    })
            except Exception:
                finish(error=CTraderAuthError("cTrader returned an unreadable DEMO historical-data response."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("cTrader DEMO historical-data request timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader DEMO historical-data request timed out.") from exc


@serialize_ctrader_connection
def fetch_demo_historical_candles_batch(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, symbols, period: str, count: int = 200,
    timeout: float = 25.0, authorized_accounts: list[dict] | None = None,
    to_timestamp_ms: int | dict[str, int] | None = None,
    from_timestamp_ms: int | dict[str, int] | None = None,
):
    """Fetch several major-pair histories over one authenticated DEMO connection.

    Trendbar requests are sent one at a time because cTrader trendbar responses
    do not reliably carry the requested symbol ID for correlation. The account
    and symbol catalogues are fetched once, then each response is assigned to
    the one outstanding symbol request.
    """
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    selected_symbols = tuple(_normalise_symbol_name(str(symbol)) for symbol in symbols)
    if (not selected_symbols or len(set(selected_symbols)) != len(selected_symbols)
            or any(symbol not in WATCH_SYMBOLS for symbol in selected_symbols)):
        raise CTraderAuthError("Only unique configured DEMO watchlist symbols are supported.")
    if period not in {"M1", "M5", "M15", "H1", "H4"}:
        raise CTraderAuthError("Unsupported cTrader candle period.")
    if isinstance(count, bool) or not isinstance(count, int) or not 200 <= count <= 500:
        raise CTraderAuthError("Candle count must be between 200 and 500.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Historical-data timeout must be between 0 and 60 seconds.")
    if isinstance(to_timestamp_ms, dict):
        for cursor_symbol, cursor_value in to_timestamp_ms.items():
            if cursor_symbol not in selected_symbols or (
                isinstance(cursor_value, bool) or not isinstance(cursor_value, int)
                or cursor_value <= 0
            ):
                raise CTraderAuthError("Historical-data symbol cursors must map selected pairs to positive UTC milliseconds.")
    elif to_timestamp_ms is not None and (
        isinstance(to_timestamp_ms, bool) or not isinstance(to_timestamp_ms, int)
        or to_timestamp_ms <= 0
    ):
        raise CTraderAuthError("Historical-data page cursor must be a positive UTC millisecond timestamp.")
    if isinstance(from_timestamp_ms, dict):
        for cursor_symbol, cursor_value in from_timestamp_ms.items():
            if cursor_symbol not in selected_symbols or (
                isinstance(cursor_value, bool) or not isinstance(cursor_value, int)
                or cursor_value <= 0
            ):
                raise CTraderAuthError("Historical-data from-cursors must map selected pairs to positive UTC milliseconds.")
    elif from_timestamp_ms is not None and (
        isinstance(from_timestamp_ms, bool) or not isinstance(from_timestamp_ms, int)
        or from_timestamp_ms <= 0
    ):
        raise CTraderAuthError("Historical-data from-cursor must be a positive UTC millisecond timestamp.")

    accounts = _resolve_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, account_id=account_id,
        timeout=timeout, authorized_accounts=authorized_accounts,
    )
    account_auth_request = build_demo_account_auth_request(accounts, account_id, access_token)
    reactor = _get_reactor()
    result = Future()
    overall_timeout = min(240.0, max(90.0, timeout * len(selected_symbols) + 30.0))

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
            ProtoOASymbolsListRes, ProtoOASymbolByIdRes, ProtoOAGetTrendbarsRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        symbol_ids = {}
        metadata_queue = []
        trendbar_queue = []
        current = {"symbol": None, "symbol_id": None, "digits": None, "period": None}
        output = {}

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

        def record_symbol_error(symbol, reason):
            output[symbol] = {"symbol": symbol, "error": str(reason)[:180]}

        def request_next_trendbar():
            if result.done():
                return
            if not trendbar_queue:
                finish(value=output)
                return
            symbol, symbol_id, digits = trendbar_queue.pop(0)
            symbol_cursor = (
                to_timestamp_ms.get(symbol)
                if isinstance(to_timestamp_ms, dict) else to_timestamp_ms
            )
            symbol_from = (
                from_timestamp_ms.get(symbol)
                if isinstance(from_timestamp_ms, dict) else from_timestamp_ms
            )
            request = build_trendbars_request(
                account_id, symbol_id, period, count=count,
                to_timestamp_ms=symbol_cursor,
                from_timestamp_ms=symbol_from,
            )
            current.update({
                "symbol": symbol, "symbol_id": symbol_id,
                "digits": digits, "period": int(request.period),
            })
            stage["value"] = "trendbars"
            client.send(request).addErrback(on_error)

        def on_error(failure):
            failure_type = type(getattr(failure, "value", failure)).__name__
            reason = f"cTrader historical transport failed at {stage['value']} ({failure_type})."
            if stage["value"] == "trendbars" and current["symbol"]:
                record_symbol_error(current["symbol"], reason)
                request_next_trendbar()
            else:
                finish(error=CTraderAuthError(reason))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    error_response = Protobuf.extract(message)
                    error_code = str(getattr(error_response, "errorCode", "") or "UNKNOWN")[:80]
                    description = str(getattr(error_response, "description", "") or "")[:120]
                    reason = f"cTrader rejected historical request ({error_code})"
                    if description:
                        reason += f": {description}"
                    if stage["value"] == "trendbars" and current["symbol"]:
                        record_symbol_error(current["symbol"], reason)
                        request_next_trendbar()
                    else:
                        finish(error=CTraderAuthError(reason))
                    return

                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth_request).addErrback(on_error)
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
                    if int(getattr(response, "ctidTraderAccountId", account_id)) != account_id:
                        finish(error=CTraderAuthError("Broker symbol list belongs to a different DEMO account."))
                        return
                    resolved_ids, id_errors = _map_broker_symbol_ids(
                        response.symbol, selected_symbols,
                    )
                    for symbol, reason in id_errors.items():
                        record_symbol_error(symbol, reason)
                    symbol_ids.update(resolved_ids)
                    if not symbol_ids:
                        finish(value=output)
                        return
                    stage["value"] = "metadata"
                    client.send(build_symbols_by_id_request(
                        account_id, list(symbol_ids.values())
                    )).addErrback(on_error)
                    return

                if stage["value"] == "metadata" and message.payloadType == ProtoOASymbolByIdRes().payloadType:
                    response = Protobuf.extract(message)
                    digits_by_symbol, digit_errors = _map_broker_symbol_digits(
                        response.symbol, symbol_ids,
                    )
                    for symbol, reason in digit_errors.items():
                        record_symbol_error(symbol, reason)
                    for symbol, symbol_id in symbol_ids.items():
                        digits = digits_by_symbol.get(symbol)
                        if digits is not None:
                            trendbar_queue.append((symbol, symbol_id, digits))
                    request_next_trendbar()
                    return

                if stage["value"] == "trendbars" and message.payloadType == ProtoOAGetTrendbarsRes().payloadType:
                    response = Protobuf.extract(message)
                    symbol = current["symbol"]
                    if int(getattr(response, "ctidTraderAccountId", 0)) != account_id:
                        record_symbol_error(symbol, "Historical response belongs to a different account.")
                    elif int(getattr(response, "period", 0)) != current["period"]:
                        record_symbol_error(symbol, "Historical response timeframe did not match the request.")
                    else:
                        candles = decode_trendbars(
                            response, digits=current["digits"], period=period,
                        )
                        output[symbol] = {
                            "mode": "DEMO", "account_id": account_id,
                            "account_classification_confirmed": True,
                            "read_only": True, "orders_submitted": False,
                            "symbol": symbol, "symbol_id": current["symbol_id"],
                            "digits": current["digits"], "timeframe": period,
                            "requested_count": count, "returned_count": len(candles),
                            "has_more": bool(getattr(response, "hasMore", False)),
                            "candles": candles,
                        }
                    current["symbol"] = None
                    request_next_trendbar()
            except Exception:
                if stage["value"] == "trendbars" and current["symbol"]:
                    record_symbol_error(current["symbol"], "Unreadable broker trendbar response.")
                    current["symbol"] = None
                    request_next_trendbar()
                else:
                    finish(error=CTraderAuthError("cTrader returned an unreadable DEMO historical-data response."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(
            overall_timeout, finish, None,
            CTraderAuthError("cTrader DEMO batch historical-data request timed out."),
        )

    reactor.callFromThread(start)
    try:
        return result.result(timeout=overall_timeout + 5.0)
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader DEMO batch historical-data request timed out.") from exc



def _decode_demo_tick_page_response(response, *, account_id: int, digits: int):
    """Validate the account-scoped cTrader response and decode one tick page."""
    response_account_id = int(getattr(response, "ctidTraderAccountId", 0) or 0)
    if response_account_id != account_id:
        raise CTraderAuthError("Historical tick response belongs to a different account.")
    has_more = getattr(response, "hasMore", None)
    if not isinstance(has_more, bool):
        raise CTraderAuthError("Historical tick response omitted its pagination flag.")
    tick_data = getattr(response, "tickData", None)
    if tick_data is None:
        raise CTraderAuthError("Historical tick response omitted its tick data.")
    try:
        ticks = decode_tick_series(tick_data, digits=digits)
    except (TypeError, ValueError) as exc:
        raise CTraderAuthError("cTrader returned malformed historical tick data.") from exc
    return {"ticks": ticks, "has_more": has_more}


@serialize_ctrader_connection
def fetch_demo_historical_tick_page(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, symbol_id: int, quote_type: str,
    from_timestamp_ms: int, to_timestamp_ms: int, digits: int,
    timeout: float = 25.0, authorized_accounts: list[dict] | None = None,
):
    """Fetch one read-only BID or ASK tick page from a verified DEMO account."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Historical tick timeout must be between 0 and 60 seconds.")
    accounts = _resolve_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, account_id=account_id,
        timeout=timeout, authorized_accounts=authorized_accounts,
    )
    account_auth_request = build_demo_account_auth_request(accounts, account_id, access_token)
    try:
        request = build_tick_request(
            account_id, symbol_id, quote_type,
            from_timestamp_ms, to_timestamp_ms,
        )
    except (RuntimeError, TypeError, ValueError) as exc:
        raise CTraderAuthError("Historical tick request parameters or cTrader SDK are invalid.") from exc
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise CTraderAuthError("Broker price precision must be between zero and ten digits.")

    reactor = _get_reactor()
    result = Future()
    stage = {"value": "connection"}

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
            ProtoOAGetTickDataRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)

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
            failure_type = type(getattr(failure, "value", failure)).__name__
            finish(error=CTraderAuthError(
                f"cTrader DEMO historical-tick transport failed at {stage['value']} ({failure_type})."
            ))

        def on_connected(_client):
            stage["value"] = "application_auth"
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    error_response = Protobuf.extract(message)
                    error_code = str(getattr(error_response, "errorCode", "") or "UNKNOWN")[:80]
                    finish(error=CTraderAuthError(
                        f"cTrader rejected historical tick request at {stage['value']} ({error_code})."
                    ))
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth_request).addErrback(on_error)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    stage["value"] = "tick_data"
                    client.send(request).addErrback(on_error)
                    return
                if stage["value"] == "tick_data" and message.payloadType == ProtoOAGetTickDataRes().payloadType:
                    response = Protobuf.extract(message)
                    page = _decode_demo_tick_page_response(
                        response, account_id=account_id, digits=digits,
                    )
                    finish(value={
                        "mode": "DEMO", "account_id": account_id,
                        "account_classification_confirmed": True,
                        "read_only": True, "orders_submitted": False,
                        "symbol_id": symbol_id, "quote_type": str(quote_type).upper(),
                        "from_timestamp_ms": from_timestamp_ms,
                        "to_timestamp_ms": to_timestamp_ms,
                        **page,
                    })
            except CTraderAuthError as exc:
                finish(error=exc)
            except Exception:
                finish(error=CTraderAuthError(
                    "cTrader returned an unreadable DEMO historical-tick response."
                ))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(
            max(timeout, 45.0), finish, None,
            CTraderAuthError(
                "cTrader DEMO historical-tick request timed out at "
                f"{stage['value']} (symbol_id={symbol_id}, quote_type={str(quote_type).upper()}, "
                f"from_ms={from_timestamp_ms}, to_ms={to_timestamp_ms})."
            ),
        )

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError(
            "cTrader DEMO historical-tick request timed out at "
            f"{stage['value']} (symbol_id={symbol_id}, quote_type={str(quote_type).upper()}, "
            f"from_ms={from_timestamp_ms}, to_ms={to_timestamp_ms})."
        ) from exc



@serialize_ctrader_connection
def fetch_demo_historical_quote_history(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, symbol_id: int, digits: int, pip_size: float,
    from_timestamp_ms: int, to_timestamp_ms: int,
    timeout: float = 25.0, authorized_accounts: list[dict] | None = None,
    max_pages_per_quote_window: int = 256, max_total_pages: int = 4096,
    max_quote_age_ms: int = 1000,
    window_size_ms: int = MAX_TICK_WINDOW_MS,
):
    """Fetch bounded historical BID+ASK pages over one authenticated DEMO connection.

    The transport stays connected while the cursor walks backwards through
    inclusive cTrader pages. Any page-limit exhaustion fails the whole request
    instead of returning a silently truncated spread sample.
    """
    from math import isfinite

    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Historical tick timeout must be between 0 and 60 seconds.")
    if isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0:
        raise CTraderAuthError("A positive broker symbol ID is required.")
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise CTraderAuthError("Broker price precision must be between zero and ten digits.")
    if (isinstance(max_quote_age_ms, bool) or not isinstance(max_quote_age_ms, int)
            or not 0 <= max_quote_age_ms <= 60000):
        raise CTraderAuthError("Quote alignment age must be between zero and 60000 milliseconds.")
    if (isinstance(pip_size, bool) or not isinstance(pip_size, (int, float))
            or not isfinite(float(pip_size)) or pip_size <= 0):
        raise CTraderAuthError("A valid positive instrument pip size is required.")
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (from_timestamp_ms, to_timestamp_ms)):
        raise CTraderAuthError("Historical tick bounds must be UTC millisecond integers.")
    if (from_timestamp_ms < 0 or to_timestamp_ms <= from_timestamp_ms
            or to_timestamp_ms > MAX_TO_TIMESTAMP_MS):
        raise CTraderAuthError("Historical tick range must be valid and within the supported timestamp bounds.")
    if (isinstance(max_pages_per_quote_window, bool)
            or not isinstance(max_pages_per_quote_window, int)
            or not 1 <= max_pages_per_quote_window <= 256):
        raise CTraderAuthError("Per-window page limit must be between 1 and 32.")
    if (isinstance(max_total_pages, bool) or not isinstance(max_total_pages, int)
            or not 2 <= max_total_pages <= 4096):
        raise CTraderAuthError("Total page limit must be between 2 and 256.")
    if (isinstance(window_size_ms, bool) or not isinstance(window_size_ms, int)
            or not 1 <= window_size_ms <= MAX_TICK_WINDOW_MS):
        raise CTraderAuthError("Historical quote window size must be between 1 millisecond and seven days.")

    accounts = _resolve_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, account_id=account_id,
        timeout=timeout, authorized_accounts=authorized_accounts,
    )
    account_auth_request = build_demo_account_auth_request(accounts, account_id, access_token)
    windows = split_tick_windows(from_timestamp_ms, to_timestamp_ms, window_size_ms)

    collected = {"BID": {}, "ASK": {}}
    state = {
        "stage": "application_auth", "window_index": 0, "side_index": 0,
        "cursor": None, "page_count": 0, "total_pages": 0,
    }
    sides = ("BID", "ASK")
    reactor = _get_reactor()
    result = Future()
    overall_timeout = max(180.0, min(600.0, timeout * 8.0))

    def start_connection():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
            ProtoOAGetTickDataRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)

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

        def send_next_page():
            if result.done():
                return
            if state["window_index"] >= len(windows):
                bid_prices = collected["BID"]
                ask_prices = collected["ASK"]
                distribution = summarize_bid_ask_tick_maps(
                    bid_prices, ask_prices, pip_size=float(pip_size),
                    max_quote_age_ms=max_quote_age_ms,
                )
                bid_count, ask_count = len(bid_prices), len(ask_prices)
                bid_prices.clear()
                ask_prices.clear()
                finish(value={
                    "mode": "DEMO", "account_id": account_id,
                    "account_classification_confirmed": True,
                    "read_only": True, "orders_submitted": False,
                    "symbol_id": symbol_id, "digits": digits,
                    "from_timestamp_ms": from_timestamp_ms,
                    "to_timestamp_ms": to_timestamp_ms,
                    "page_count": state["total_pages"],
                    "bid_count": bid_count, "ask_count": ask_count,
                    "paired_quote_count": distribution["overall"]["sample_count"],
                    "spread_distribution": distribution,
                    "complete": True,
                })
                return
            window_start, window_end = windows[state["window_index"]]
            side = sides[state["side_index"]]
            if state["cursor"] is None:
                state["cursor"] = window_end
                state["page_count"] = 0
            if state["total_pages"] >= max_total_pages:
                finish(error=CTraderAuthError(
                    "Historical tick request reached its total page safety limit; no partial result returned."
                ))
                return
            try:
                request = build_tick_request(
                    account_id, symbol_id, side,
                    window_start, state["cursor"],
                )
            except (RuntimeError, TypeError, ValueError) as exc:
                finish(error=CTraderAuthError("Unable to construct a valid historical tick page request."))
                return
            state["stage"] = "tick_data"
            client.send(request).addErrback(on_error)

        def advance_window_or_side():
            state["cursor"] = None
            state["page_count"] = 0
            if state["side_index"] == 0:
                state["side_index"] = 1
            else:
                state["side_index"] = 0
                state["window_index"] += 1
            send_next_page()

        def on_error(failure):
            failure_type = type(getattr(failure, "value", failure)).__name__
            finish(error=CTraderAuthError(
                f"cTrader DEMO historical-tick transport failed at {state['stage']} ({failure_type})."
            ))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    response = Protobuf.extract(message)
                    code = str(getattr(response, "errorCode", "") or "UNKNOWN")[:80]
                    finish(error=CTraderAuthError(
                        f"cTrader rejected historical tick request at {state['stage']} ({code})."
                    ))
                    return
                if state["stage"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    state["stage"] = "account_auth"
                    client.send(account_auth_request).addErrback(on_error)
                    return
                if state["stage"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    send_next_page()
                    return
                if state["stage"] == "tick_data" and message.payloadType == ProtoOAGetTickDataRes().payloadType:
                    response = Protobuf.extract(message)
                    page = _decode_demo_tick_page_response(
                        response, account_id=account_id, digits=digits,
                    )
                    side = sides[state["side_index"]]
                    window_start, _window_end = windows[state["window_index"]]
                    for tick in page["ticks"]:
                        timestamp = tick["timestamp_ms"]
                        price = tick["price"]
                        if (isinstance(timestamp, bool) or not isinstance(timestamp, int)
                                or not window_start <= timestamp <= state["cursor"]
                                or isinstance(price, bool) or not isinstance(price, (int, float))
                                or price <= 0):
                            raise CTraderAuthError(
                                "Historical tick fell outside its requested time window or had an invalid price."
                            )
                        previous = collected[side].get(timestamp)
                        if previous is not None and previous != float(price):
                            raise CTraderAuthError(
                                "Overlapping historical tick pages disagreed at an inclusive boundary."
                            )
                        collected[side][timestamp] = float(price)
                    state["page_count"] += 1
                    state["total_pages"] += 1
                    # cTrader hasMore is authoritative for this exact request range:
                    # false means the response contains every matching tick in the
                    # requested window. Continue backwards only when the page was
                    # truncated; otherwise move to the next side/window immediately.
                    page_ticks = page["ticks"]
                    try:
                        next_cursor = next_tick_page_to_timestamp(
                            state["cursor"], page_ticks, has_more=page["has_more"],
                        )
                    except (TypeError, ValueError) as exc:
                        raise CTraderAuthError(
                            "cTrader returned an invalid historical tick pagination page."
                        ) from exc
                    if next_cursor is None or next_cursor <= window_start:
                        advance_window_or_side()
                        return
                    if state["page_count"] >= max_pages_per_quote_window:
                        finish(error=CTraderAuthError(
                            "Historical tick request exceeded its per-window page limit; no partial result returned."
                        ))
                        return
                    state["cursor"] = next_cursor
                    send_next_page()
            except CTraderAuthError as exc:
                finish(error=exc)
            except Exception:
                finish(error=CTraderAuthError(
                    "cTrader returned an unreadable DEMO historical-tick response."
                ))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(
            overall_timeout, finish, None,
            CTraderAuthError("cTrader DEMO historical quote-history request timed out."),
        )

    reactor.callFromThread(start_connection)
    try:
        return result.result(timeout=overall_timeout + 5.0)
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader DEMO historical quote-history request timed out.") from exc



def fetch_demo_historical_quote_history_resumable(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, symbol_id: int, digits: int, pip_size: float,
    from_timestamp_ms: int, to_timestamp_ms: int,
    timeout: float = 25.0, authorized_accounts: list[dict] | None = None,
    max_pages_per_quote_window: int = 256, max_total_pages: int = 4096,
    max_quote_age_ms: int = 1000,
    reference_price_min: float | None = None,
    reference_price_max: float | None = None,
    window_size_ms: int = MAX_TICK_WINDOW_MS,
    page_checkpoint=None, resume_state=None,
):
    """Fetch quote history one authenticated page at a time, checkpointing between connections.

    Unlike the single-connection collector, this function releases the cTrader
    connection lock after every BID/ASK page. A caller can therefore yield its
    market-data lease to the M1 scanner at each durable page boundary.
    """
    from math import isfinite

    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Historical tick timeout must be between 0 and 60 seconds.")
    if isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0:
        raise CTraderAuthError("A positive broker symbol ID is required.")
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise CTraderAuthError("Broker price precision must be between zero and ten digits.")
    if (isinstance(pip_size, bool) or not isinstance(pip_size, (int, float))
            or not isfinite(float(pip_size)) or pip_size <= 0):
        raise CTraderAuthError("A valid positive instrument pip size is required.")
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (from_timestamp_ms, to_timestamp_ms)):
        raise CTraderAuthError("Historical tick bounds must be UTC millisecond integers.")
    if (from_timestamp_ms < 0 or to_timestamp_ms <= from_timestamp_ms
            or to_timestamp_ms > MAX_TO_TIMESTAMP_MS):
        raise CTraderAuthError("Historical tick range must be valid and within the supported timestamp bounds.")
    if (reference_price_min is None) != (reference_price_max is None):
        raise CTraderAuthError("Both historical reference price bounds must be supplied together.")
    if reference_price_min is not None:
        if (isinstance(reference_price_min, bool) or not isinstance(reference_price_min, (int, float))
                or isinstance(reference_price_max, bool) or not isinstance(reference_price_max, (int, float))
                or not isfinite(float(reference_price_min)) or not isfinite(float(reference_price_max))
                or reference_price_min <= 0 or reference_price_max <= reference_price_min):
            raise CTraderAuthError("Historical reference price bounds are invalid.")
        # Use a deliberately broad envelope around the full candle-history range:
        # BID/ASK may sit just outside candle extremes, but impossible 0.00001
        # placeholders must never become executable spread observations.
        price_guard_low = float(reference_price_min) * 0.5
        price_guard_high = float(reference_price_max) * 1.5
    else:
        price_guard_low = price_guard_high = None
    if (isinstance(max_quote_age_ms, bool) or not isinstance(max_quote_age_ms, int)
            or not 0 <= max_quote_age_ms <= 60000):
        raise CTraderAuthError("Quote alignment age must be an integer between zero and 60000 milliseconds.")
    if (isinstance(max_pages_per_quote_window, bool)
            or not isinstance(max_pages_per_quote_window, int)
            or not 1 <= max_pages_per_quote_window <= 256):
        raise CTraderAuthError("Per-window page limit must be between 1 and 32.")
    if (isinstance(max_total_pages, bool) or not isinstance(max_total_pages, int)
            or not 2 <= max_total_pages <= 4096):
        raise CTraderAuthError("Total page limit must be between 2 and 256.")
    if (isinstance(window_size_ms, bool) or not isinstance(window_size_ms, int)
            or not 1 <= window_size_ms <= MAX_TICK_WINDOW_MS):
        raise CTraderAuthError("Historical quote window size must be between 1 millisecond and seven days.")

    accounts = _resolve_authorized_accounts(
        client_id=client_id, client_secret=client_secret, access_token=access_token,
        account_id=account_id, timeout=timeout, authorized_accounts=authorized_accounts,
    )
    windows = split_tick_windows(from_timestamp_ms, to_timestamp_ms, window_size_ms)
    identity = {
        "account_id": account_id, "symbol_id": symbol_id, "digits": digits,
        "from_timestamp_ms": from_timestamp_ms, "to_timestamp_ms": to_timestamp_ms,
        "window_size_ms": window_size_ms, "pip_size": float(pip_size),
        "max_quote_age_ms": max_quote_age_ms,
        "max_pages_per_quote_window": max_pages_per_quote_window,
        "max_total_pages": max_total_pages,
        "pagination_mode": "backward_until_empty_page_v1",
    }
    state = {
        **identity, "window_index": 0, "side_index": 0, "cursor": None,
        "page_count": 0, "total_pages": 0, "bid_ticks": [], "ask_ticks": [],
        "price_out_of_range_tick_count": 0,
        "tick_count_seen": 0, "tick_count_accepted": 0,
        "tick_count_rejected_price_guard": 0,
        "price_guard_rejected_min": None, "price_guard_rejected_max": None,
        "price_guard_rejected_samples": [],
        "price_guard_rejected_raw_samples": [],
    }
    if resume_state is not None:
        if not isinstance(resume_state, dict) or any(
            resume_state.get(k) != v for k, v in identity.items()
            if k not in ("max_pages_per_quote_window", "max_total_pages")
        ):
            raise CTraderAuthError("Saved historical quote checkpoint does not match this request.")
        state.update(resume_state)
        # Pagination safety budgets may be raised between deployments. They
        # are not part of the market-data identity; preserve the saved cursor
        # and observations while applying the current, larger safety budgets.
        state.update(identity)
        state["max_pages_per_quote_window"] = max_pages_per_quote_window
        state["max_total_pages"] = max_total_pages
        # Older durable checkpoints predate these diagnostic counters. Seed
        # counts from their already-retained ticks and cumulative rejects so
        # the first post-upgrade checkpoint remains an honest total.
        legacy_accepted = sum(
            len(state.get(key, [])) for key in ("bid_ticks", "ask_ticks")
        )
        legacy_rejected = int(state.get("price_out_of_range_tick_count", 0))
        if "tick_count_seen" not in resume_state:
            state["tick_count_seen"] = legacy_accepted + legacy_rejected
        if "tick_count_accepted" not in resume_state:
            state["tick_count_accepted"] = legacy_accepted
        if "tick_count_rejected_price_guard" not in resume_state:
            state["tick_count_rejected_price_guard"] = legacy_rejected
        if "price_guard_rejected_min" not in resume_state:
            state["price_guard_rejected_min"] = None
        if "price_guard_rejected_max" not in resume_state:
            state["price_guard_rejected_max"] = None
        if "price_guard_rejected_samples" not in resume_state:
            state["price_guard_rejected_samples"] = []
        if "price_guard_rejected_raw_samples" not in resume_state:
            state["price_guard_rejected_raw_samples"] = []
        for key in ("window_index", "side_index", "page_count", "total_pages", "price_out_of_range_tick_count", "tick_count_seen", "tick_count_accepted", "tick_count_rejected_price_guard"):
            value = state.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise CTraderAuthError("Saved historical quote checkpoint has invalid pagination state.")
        if (state["window_index"] > len(windows) or state["side_index"] not in (0, 1)
                or state["total_pages"] > max_total_pages
                or state["page_count"] > max_pages_per_quote_window):
            raise CTraderAuthError("Saved historical quote checkpoint exceeds pagination limits.")
        if state.get("cursor") is not None and (
            isinstance(state.get("cursor"), bool)
            or not isinstance(state.get("cursor"), int)
            or state["cursor"] <= 0
        ):
            raise CTraderAuthError("Saved historical quote checkpoint has an invalid page cursor.")
        for key in ("bid_ticks", "ask_ticks"):
            rows = state.get(key)
            if not isinstance(rows, list) or any(
                not isinstance(row, list) or len(row) != 2
                or isinstance(row[0], bool) or not isinstance(row[0], int)
                or row[0] <= 0 or isinstance(row[1], bool)
                or not isinstance(row[1], (int, float))
                or not isfinite(float(row[1])) or row[1] <= 0
                for row in rows
            ):
                raise CTraderAuthError("Saved historical quote checkpoint has invalid tick data.")
            if price_guard_low is not None:
                valid_rows = []
                for row in rows:
                    price = float(row[1])
                    if price < price_guard_low or price > price_guard_high:
                        state["price_out_of_range_tick_count"] += 1
                        state["tick_count_rejected_price_guard"] += 1
                        state["tick_count_accepted"] = max(
                            0, state["tick_count_accepted"] - 1
                        )
                        state["price_guard_rejected_min"] = (
                            price if state["price_guard_rejected_min"] is None
                            else min(state["price_guard_rejected_min"], price)
                        )
                        state["price_guard_rejected_max"] = (
                            price if state["price_guard_rejected_max"] is None
                            else max(state["price_guard_rejected_max"], price)
                        )
                        if len(state["price_guard_rejected_samples"]) < 8:
                            state["price_guard_rejected_samples"].append(price)
                        if len(state["price_guard_rejected_raw_samples"]) < 12:
                            state["price_guard_rejected_raw_samples"].append({
                                "account_id": account_id, "symbol_id": symbol_id,
                                "quote_type": key.split("_")[0].upper(),
                                "timestamp_ms": int(row[0]), "raw_tick": None,
                                "decoded_price": price, "source": "legacy_checkpoint",
                            })
                    else:
                        valid_rows.append(row)
                state[key] = valid_rows

    sides = ("BID", "ASK")
    while state["window_index"] < len(windows):
        window_start, window_end = windows[state["window_index"]]
        side = sides[state["side_index"]]
        if state["cursor"] is None:
            state["cursor"] = window_end
            state["page_count"] = 0
        if state["total_pages"] >= max_total_pages:
            raise CTraderAuthError("Historical tick request reached its total page safety limit; no partial result returned.")
        page = fetch_demo_historical_tick_page(
            client_id=client_id, client_secret=client_secret, access_token=access_token,
            account_id=account_id, symbol_id=symbol_id, quote_type=side,
            from_timestamp_ms=window_start, to_timestamp_ms=state["cursor"],
            digits=digits, timeout=timeout, authorized_accounts=accounts,
        )
        if (page.get("mode") != "DEMO" or page.get("account_id") != account_id
                or page.get("read_only") is not True or page.get("orders_submitted") is not False
                or page.get("quote_type") != side):
            raise CTraderAuthError("Historical tick page was not verified as read-only DEMO data.")
        ticks = page.get("ticks")
        if not isinstance(ticks, list):
            raise CTraderAuthError("Historical tick page omitted decoded ticks.")
        existing = {row[0]: row[1] for row in state[f"{side.lower()}_ticks"]}
        for tick in ticks:
            timestamp, price = tick.get("timestamp_ms"), tick.get("price")
            if (isinstance(timestamp, bool) or not isinstance(timestamp, int)
                    or not window_start <= timestamp <= state["cursor"]
                    or isinstance(price, bool) or not isinstance(price, (int, float))
                    or not isfinite(float(price)) or price <= 0):
                raise CTraderAuthError("Historical tick fell outside its requested time window or had an invalid price.")
            state["tick_count_seen"] += 1
            if price_guard_low is not None and (float(price) < price_guard_low or float(price) > price_guard_high):
                rejected_price = float(price)
                state["price_out_of_range_tick_count"] += 1
                state["tick_count_rejected_price_guard"] += 1
                state["price_guard_rejected_min"] = (
                    rejected_price if state["price_guard_rejected_min"] is None
                    else min(state["price_guard_rejected_min"], rejected_price)
                )
                state["price_guard_rejected_max"] = (
                    rejected_price if state["price_guard_rejected_max"] is None
                    else max(state["price_guard_rejected_max"], rejected_price)
                )
                if len(state["price_guard_rejected_samples"]) < 8:
                    state["price_guard_rejected_samples"].append(rejected_price)
                if len(state["price_guard_rejected_raw_samples"]) < 12:
                    state["price_guard_rejected_raw_samples"].append({
                        "account_id": account_id, "symbol_id": symbol_id,
                        "quote_type": side, "timestamp_ms": timestamp,
                        "raw_tick": tick.get("raw_tick"),
                        "decoded_price": rejected_price,
                        "window_index": state["window_index"],
                        "from_timestamp_ms": window_start,
                        "to_timestamp_ms": state["cursor"],
                    })
                continue
            state["tick_count_accepted"] += 1
            if timestamp in existing and existing[timestamp] != float(price):
                raise CTraderAuthError("Overlapping historical tick pages disagreed at an inclusive boundary.")
            existing[timestamp] = float(price)
        state[f"{side.lower()}_ticks"] = [[ts, price] for ts, price in sorted(existing.items())]
        state["page_count"] += 1
        state["total_pages"] += 1
        # hasMore=false means this BID/ASK request returned every matching
        # tick in the current bounded window. Only paginate when cTrader says
        # the response was truncated.
        try:
            next_cursor = next_tick_page_to_timestamp(
                state["cursor"], ticks, has_more=page["has_more"],
            )
        except (TypeError, ValueError) as exc:
            raise CTraderAuthError(
                "cTrader returned an invalid historical tick pagination page."
            ) from exc
        if next_cursor is None or next_cursor <= window_start:
            state["cursor"] = None
            state["page_count"] = 0
            if state["side_index"] == 0:
                state["side_index"] = 1
            else:
                state["side_index"] = 0
                state["window_index"] += 1
        else:
            if state["page_count"] >= max_pages_per_quote_window:
                raise CTraderAuthError("Historical tick request exceeded its per-window page limit; no partial result returned.")
            state["cursor"] = next_cursor
        if page_checkpoint is not None:
            page_checkpoint(dict(state))

    bid_prices = {int(ts): float(price) for ts, price in state["bid_ticks"]}
    ask_prices = {int(ts): float(price) for ts, price in state["ask_ticks"]}
    distribution = summarize_bid_ask_tick_maps(
        bid_prices, ask_prices, pip_size=float(pip_size),
        max_quote_age_ms=max_quote_age_ms,
    )
    return {
        "mode": "DEMO", "account_id": account_id,
        "account_classification_confirmed": True, "read_only": True,
        "orders_submitted": False, "symbol_id": symbol_id, "digits": digits,
        "from_timestamp_ms": from_timestamp_ms, "to_timestamp_ms": to_timestamp_ms,
        "page_count": state["total_pages"], "bid_count": len(bid_prices),
        "ask_count": len(ask_prices),
        "paired_quote_count": distribution["overall"]["sample_count"],
        "spread_distribution": distribution, "complete": True,
        "price_out_of_range_tick_count": state["price_out_of_range_tick_count"],
        "tick_count_seen": state["tick_count_seen"],
        "tick_count_accepted": state["tick_count_accepted"],
        "tick_count_rejected_price_guard": state["tick_count_rejected_price_guard"],
        "price_guard_rejected_min": state["price_guard_rejected_min"],
        "price_guard_rejected_max": state["price_guard_rejected_max"],
        "price_guard_rejected_samples": state["price_guard_rejected_samples"],
        "price_guard_rejected_raw_samples": state["price_guard_rejected_raw_samples"],
    }
