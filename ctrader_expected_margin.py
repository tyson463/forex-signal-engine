"""Read-only cTrader expected-margin estimates for guarded DEMO sizing."""
from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeout
from decimal import Decimal, ROUND_FLOOR
from math import isfinite

from ctrader_connection_lock import serialize_ctrader_connection
from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import build_application_auth_request, build_demo_account_auth_request


def candidate_margin_volumes(candidate_volume: int, min_volume: int, volume_step: int) -> list[int]:
    """Build descending, broker-step-aligned test sizes from the risk-sized volume."""
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in (candidate_volume, min_volume, volume_step)):
        raise ValueError("Candidate and broker volume limits must be positive integers.")
    if candidate_volume < min_volume or (candidate_volume - min_volume) % volume_step:
        raise ValueError("Candidate volume is outside broker minimum/step constraints.")
    values = {candidate_volume, min_volume}
    for factor in (Decimal("0.9"), Decimal("0.8"), Decimal("0.7"),
                   Decimal("0.6"), Decimal("0.5"), Decimal("0.4"),
                   Decimal("0.3"), Decimal("0.2"), Decimal("0.1")):
        raw_steps = ((Decimal(candidate_volume) * factor - Decimal(min_volume)) / Decimal(volume_step)).to_integral_value(
            rounding=ROUND_FLOOR
        )
        volume = min_volume + int(raw_steps) * volume_step
        if min_volume <= volume <= candidate_volume:
            values.add(volume)
    return sorted(values, reverse=True)


def select_margin_compatible_volume(*, margins, side: str, free_margin: float,
                                    reserve_fraction: float = 0.25):
    """Select the largest tested volume whose broker margin leaves a reserve."""
    direction = str(side).upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("Trade side must be BUY or SELL.")
    free = float(free_margin)
    reserve = float(reserve_fraction)
    if not isfinite(free) or free <= 0 or not 0 <= reserve < 1:
        raise ValueError("Free margin or reserve fraction is invalid.")
    limit = Decimal(str(free)) * (Decimal("1") - Decimal(str(reserve)))
    field = "buy_margin" if direction == "BUY" else "sell_margin"
    valid = []
    for row in margins:
        try:
            volume = int(row["volume"])
            required = Decimal(str(row[field]))
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError("Broker expected-margin response is incomplete.") from exc
        if volume <= 0 or not required.is_finite() or required < 0:
            raise ValueError("Broker expected-margin response contains invalid values.")
        if required <= limit:
            valid.append((volume, required))
    if not valid:
        return None
    volume, required = max(valid, key=lambda item: item[0])
    return {
        "volume": volume,
        "required_margin": float(required),
        "free_margin": free,
        "margin_limit": float(limit),
        "reserve_fraction": reserve,
    }


@serialize_ctrader_connection
def fetch_demo_expected_margin(*, client_id, client_secret, access_token,
                               account_id, symbol_id, volumes, fallback_money_digits=None,
                               timeout=20.0, authorized_accounts=None):
    """Ask cTrader for broker-calculated margin at several DEMO volumes; never trades."""
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in (account_id, symbol_id)):
        raise CTraderAuthError("Expected-margin account and symbol IDs must be positive.")
    if not isinstance(volumes, (list, tuple)) or not 1 <= len(volumes) <= 12:
        raise CTraderAuthError("A bounded list of candidate volumes is required.")
    requested = list(dict.fromkeys(volumes))
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in requested):
        raise CTraderAuthError("Expected-margin volumes must be positive integers.")
    if not all((client_id, client_secret, access_token)) or timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Valid cTrader credentials and timeout are required.")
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
            ProtoOAExpectedMarginReq, ProtoOAExpectedMarginRes,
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

        def fail(_failure):
            finish(error=CTraderAuthError("Read-only DEMO expected-margin request failed."))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(fail)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish(error=CTraderAuthError("cTrader rejected the DEMO expected-margin request."))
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
                    request = ProtoOAExpectedMarginReq()
                    request.ctidTraderAccountId = account_id
                    request.symbolId = symbol_id
                    request.volume.extend(requested)
                    stage["value"] = "expected_margin"
                    client.send(request).addErrback(fail)
                    return
                if stage["value"] == "expected_margin" and message.payloadType == ProtoOAExpectedMarginRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(response.ctidTraderAccountId) != account_id:
                        finish(error=CTraderAuthError("cTrader expected-margin response did not match the DEMO account."))
                        return
                    digits = (
                        int(response.moneyDigits) if response.HasField("moneyDigits")
                        else fallback_money_digits
                    )
                    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 12:
                        finish(error=CTraderAuthError("cTrader expected-margin currency precision is unavailable."))
                        return
                    if not 0 <= digits <= 12:
                        finish(error=CTraderAuthError("cTrader returned invalid expected-margin precision."))
                        return
                    scale = Decimal(10) ** digits
                    rows = []
                    seen = set()
                    for item in response.margin:
                        volume = int(item.volume)
                        if volume in seen or volume not in requested:
                            raise ValueError("Unexpected or duplicate volume in expected-margin response.")
                        seen.add(volume)
                        buy = Decimal(int(item.buyMargin)) / scale
                        sell = Decimal(int(item.sellMargin)) / scale
                        if not buy.is_finite() or not sell.is_finite() or buy < 0 or sell < 0:
                            raise ValueError("Invalid broker expected-margin values.")
                        rows.append({
                            "volume": volume,
                            "buy_margin": float(buy),
                            "sell_margin": float(sell),
                        })
                    if set(seen) != set(requested):
                        raise ValueError("Broker expected-margin response omitted a requested volume.")
                    finish(value={
                        "mode": "DEMO", "account_id": account_id,
                        "symbol_id": symbol_id, "read_only": True,
                        "orders_submitted": False, "money_digits": digits,
                        "margins": rows,
                    })
            except Exception:
                finish(error=CTraderAuthError("cTrader returned malformed DEMO expected-margin data."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None,
                          CTraderAuthError("DEMO expected-margin request timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("DEMO expected-margin request timed out.") from exc
