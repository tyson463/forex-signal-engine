"""Fail-closed UTC daily drawdown reconstruction from cTrader DEMO history."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
import logging

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_application_auth_request, build_demo_account_auth_request,
    build_daily_deals_request, build_daily_cashflow_request,
)

logger = logging.getLogger(__name__)

KENYA_TIMEZONE = ZoneInfo("Africa/Nairobi")


def nairobi_daily_history_window(now=None):
    """Return the Nairobi calendar-day history window in UTC milliseconds."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local_now = current.astimezone(KENYA_TIMEZONE)
    local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    utc_start = local_start.astimezone(timezone.utc)
    return int(utc_start.timestamp() * 1000), int(current.timestamp() * 1000)


def _daily_history_parse_error(stage, payload_type, exc):
    """Expose safe parser diagnostics without logging broker payload contents."""
    stage_name = stage if stage in {"application_auth", "account_auth", "history"} else "unknown"
    payload_id = payload_type if isinstance(payload_type, int) and not isinstance(payload_type, bool) else "unknown"
    error_type = type(exc).__name__
    return CTraderAuthError(
        "cTrader returned malformed DEMO daily-history data "
        f"(stage={stage_name}, payload_type={payload_id}, error_type={error_type})."
    )


def _money(value, digits, label):
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 12:
        raise CTraderAuthError(f"Invalid money precision for {label}.")
    try:
        amount = Decimal(int(value)) / (Decimal(10) ** digits)
    except (TypeError, ValueError, InvalidOperation, OverflowError) as exc:
        raise CTraderAuthError(f"Invalid monetary value for {label}.") from exc
    if not amount.is_finite():
        raise CTraderAuthError(f"Non-finite monetary value for {label}.")
    return amount


def summarise_daily_loss(*, account_id, deals_response, cashflow_response,
                         current_balance, current_equity, net_unrealized_pnl,
                         money_digits, bonus_balances, from_timestamp, to_timestamp):
    """Reconstruct Nairobi-calendar-day trading PnL; unsupported balance movements fail closed."""
    if int(deals_response.ctidTraderAccountId) != account_id or int(cashflow_response.ctidTraderAccountId) != account_id:
        raise CTraderAuthError("Daily history belongs to a different cTrader account.")
    if isinstance(money_digits, bool) or not isinstance(money_digits, int) or not 0 <= money_digits <= 12:
        raise CTraderAuthError("Current account currency precision is unavailable.")
    if not isinstance(bonus_balances, dict) or any(
        key not in bonus_balances for key in ("manager_bonus", "ib_bonus", "non_withdrawable_bonus")
    ):
        raise CTraderAuthError("Broker bonus balances are unavailable; daily risk cannot be verified.")
    try:
        if any(Decimal(str(bonus_balances[key])) != 0 for key in (
            "manager_bonus", "ib_bonus", "non_withdrawable_bonus"
        )):
            raise CTraderAuthError("Active broker bonus balances prevent reliable daily-loss reconstruction.")
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise CTraderAuthError("Broker bonus balances are invalid.") from exc
    if isinstance(from_timestamp, bool) or isinstance(to_timestamp, bool) or from_timestamp <= 0 or to_timestamp <= from_timestamp:
        raise CTraderAuthError("Daily history time window is invalid.")
    if bool(getattr(deals_response, "hasMore", False)):
        raise CTraderAuthError("Daily deal history is truncated; daily loss cannot be verified.")
    realized = Decimal("0")
    seen_deals = set()
    for deal in deals_response.deal:
        deal_id = int(deal.dealId)
        if deal_id in seen_deals:
            raise CTraderAuthError("Duplicate deal in daily trading history.")
        seen_deals.add(deal_id)
        if int(deal.dealStatus) not in (2, 3):  # FILLED or PARTIALLY_FILLED executions
            continue
        stamp = int(deal.executionTimestamp)
        if stamp < from_timestamp or stamp > to_timestamp:
            raise CTraderAuthError("Broker returned a deal outside the requested UTC day.")
        detail = deal.closePositionDetail if deal.HasField("closePositionDetail") else None
        if detail is not None:
            digits = int(detail.moneyDigits) if detail.HasField("moneyDigits") else None
            if digits is None:
                raise CTraderAuthError("Closed-deal money precision is unavailable.")
            realized += _money(detail.grossProfit, digits, "gross profit")
            realized += _money(detail.swap, digits, "swap")
            if detail.HasField("pnlConversionFee"):
                realized -= _money(detail.pnlConversionFee, digits, "PnL conversion fee")
            if detail.HasField("commission") and not deal.HasField("commission"):
                if _money(detail.commission, digits, "close commission") != 0:
                    raise CTraderAuthError("Per-deal commission is missing while close commission is non-zero.")
        if deal.HasField("commission"):
            if not deal.HasField("moneyDigits"):
                raise CTraderAuthError("Deal commission precision is unavailable.")
            realized += _money(deal.commission, int(deal.moneyDigits), "deal commission")

    cashflow_net = Decimal("0")
    seen_cashflows = set()
    for item in cashflow_response.depositWithdraw:
        item_id = int(item.balanceHistoryId)
        if item_id in seen_cashflows:
            raise CTraderAuthError("Duplicate cashflow in daily account history.")
        seen_cashflows.add(item_id)
        stamp = int(item.changeBalanceTimestamp)
        if stamp < from_timestamp or stamp > to_timestamp:
            raise CTraderAuthError("Broker returned a cashflow outside the requested UTC day.")
        operation = int(item.operationType)
        if operation not in (0, 1):  # only ordinary deposit/withdrawal safely neutralised
            raise CTraderAuthError("Unsupported non-deposit balance movement prevents daily-loss verification.")
        if not item.HasField("moneyDigits"):
            raise CTraderAuthError("Cashflow money precision is unavailable.")
        delta = abs(_money(item.delta, int(item.moneyDigits), "cashflow"))
        cashflow_net += delta if operation == 0 else -delta

    balance = Decimal(str(current_balance))
    equity = Decimal(str(current_equity))
    unrealized = Decimal(str(net_unrealized_pnl))
    if not all(x.is_finite() for x in (balance, equity, unrealized)) or balance <= 0 or equity <= 0:
        raise CTraderAuthError("Current account snapshot is invalid for daily-loss reconstruction.")
    if abs((balance + unrealized) - equity) > Decimal("0.02"):
        raise CTraderAuthError("Current equity and unrealized PnL do not reconcile.")

    start_balance = balance - realized - cashflow_net
    if not start_balance.is_finite() or start_balance <= 0:
        raise CTraderAuthError("UTC day-start balance could not be reconstructed safely.")
    daily_pnl = realized + unrealized
    loss_pct = max(Decimal("0"), -daily_pnl / start_balance * Decimal("100"))
    return {
        "daily_loss_pct": float(loss_pct),
        "daily_pnl": float(daily_pnl),
        "day_start_balance": float(start_balance),
        "realized_pnl": float(realized),
        "unrealized_pnl": float(unrealized),
        "cashflow_adjustment": float(cashflow_net),
        "daily_loss_status": "VERIFIED",
        "risk_ready": True,
        "day_start_utc": datetime.fromtimestamp(from_timestamp / 1000, timezone.utc).isoformat(),
        "day_start_local": datetime.fromtimestamp(from_timestamp / 1000, timezone.utc).astimezone(KENYA_TIMEZONE).isoformat(),
        "as_of_utc": datetime.fromtimestamp(to_timestamp / 1000, timezone.utc).isoformat(),
        "history_complete": True,
    }


def _resolve_daily_history_authorization(*, client_id, client_secret, access_token,
                                         account_id, timeout, authorized_accounts=None):
    """Keep fresh permission metadata even when reusing a verified account list."""
    authorised = discover_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, timeout=timeout,
    )
    accounts = authorized_accounts if authorized_accounts is not None else authorised.get("accounts", [])
    select_demo_account(accounts, account_id)
    return accounts, authorised


@serialize_ctrader_connection
def fetch_demo_daily_history(*, client_id, client_secret, access_token, account_id,
                             from_timestamp, to_timestamp, timeout=20.0, authorized_accounts=None):
    """Fetch Nairobi-calendar-day deals and cashflows from cTrader DEMO; never sends trade requests."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Daily history timeout must be between 0 and 60 seconds.")
    accounts, authorised = _resolve_daily_history_authorization(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, account_id=account_id,
        timeout=timeout, authorized_accounts=authorized_accounts,
    )
    account_auth = build_demo_account_auth_request(accounts, account_id, access_token)
    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes, ProtoOAAccountAuthRes, ProtoOAErrorRes,
            ProtoOADealListRes, ProtoOACashFlowHistoryListRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)

        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        received = {}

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
            finish(error=CTraderAuthError("cTrader DEMO daily-history transport failed."))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish(error=CTraderAuthError("cTrader rejected the DEMO daily-history request."))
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
                    stage["value"] = "history"
                    requests = (
                        build_daily_deals_request(account_id, from_timestamp, to_timestamp),
                        build_daily_cashflow_request(account_id, from_timestamp, to_timestamp),
                    )
                    for request in requests:
                        client.send(request).addErrback(on_error)
                    return
                if stage["value"] == "history":
                    expected = {
                        ProtoOADealListRes().payloadType: "deals",
                        ProtoOACashFlowHistoryListRes().payloadType: "cashflows",
                    }
                    key = expected.get(message.payloadType)
                    if key:
                        response = Protobuf.extract(message)
                        if int(response.ctidTraderAccountId) != account_id:
                            finish(error=CTraderAuthError("Daily history belongs to a different DEMO account."))
                            return
                        received[key] = response
                        if len(received) == 2:
                            received["permission_scope"] = authorised.get("permission_scope")
                            received["trade_permission_confirmed"] = bool(
                                authorised.get("trade_permission_confirmed")
                            )
                            finish(value=received)
            except CTraderAuthError as exc:
                finish(error=exc)
            except Exception as exc:
                payload_type = getattr(message, "payloadType", None)
                stage_name = stage.get("value", "unknown")
                payload_id = payload_type if isinstance(payload_type, int) and not isinstance(payload_type, bool) else "unknown"
                logger.warning(
                    "CTRADER_DAILY_HISTORY_PARSE_FAILURE stage=%s payload_type=%s error_type=%s",
                    stage_name, payload_id, type(exc).__name__,
                )
                finish(error=_daily_history_parse_error(stage_name, payload_type, exc))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("cTrader DEMO daily-history request timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader DEMO daily-history request timed out.") from exc
