"""Read-only account snapshot from a verified cTrader DEMO account."""
from __future__ import annotations
from ctrader_connection_lock import serialize_ctrader_connection

from concurrent.futures import Future, TimeoutError as FutureTimeout
import logging

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import build_application_auth_request, build_demo_account_auth_request

logger = logging.getLogger(__name__)


def _money(value, digits):
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 12:
        raise CTraderAuthError("cTrader returned invalid account currency precision.")
    return int(value) / (10 ** digits)


# Exact broker asset labels only; unknown or ambiguous labels remain unverified.
_CURRENCY_NAME_TO_CODE = {
    "US DOLLAR": "USD",
    "EURO": "EUR",
    "BRITISH POUND": "GBP",
    "POUND STERLING": "GBP",
    "JAPANESE YEN": "JPY",
    "SWISS FRANC": "CHF",
    "CANADIAN DOLLAR": "CAD",
    "AUSTRALIAN DOLLAR": "AUD",
    "NEW ZEALAND DOLLAR": "NZD",
    "KENYAN SHILLING": "KES",
}


def _asset_currency_code(asset):
    candidates = set()
    for field in ("name", "displayName"):
        raw = str(getattr(asset, field, "") or "").strip().upper()
        if len(raw) == 3 and raw.isascii() and raw.isalpha():
            candidates.add(raw)
        elif raw in _CURRENCY_NAME_TO_CODE:
            candidates.add(_CURRENCY_NAME_TO_CODE[raw])
    return next(iter(candidates)) if len(candidates) == 1 else None


def summarise_account_state(trader, reconcile, pnl, assets=None):
    """Convert broker account, open-position and PnL responses into safe numbers."""
    try:
        account_id = int(trader.ctidTraderAccountId)
        if not trader.HasField("depositAssetId") or int(trader.depositAssetId) <= 0:
            raise CTraderAuthError("Account deposit currency is unavailable.")
        deposit_asset_id = int(trader.depositAssetId)
        # Resolve the account currency from cTrader's account-scoped asset list.
        # Never infer currency from the numeric asset ID.
        deposit_asset_code = None
        asset_count = len(assets) if isinstance(assets, (list, tuple)) else 0
        matches = []
        if isinstance(assets, (list, tuple)):
            matches = [
                item for item in assets
                if int(getattr(item, "assetId", 0) or 0) == deposit_asset_id
            ]
            if len(matches) == 1:
                deposit_asset_code = _asset_currency_code(matches[0])
        matched_asset_name = (
            str(getattr(matches[0], "name", "") or "").strip()[:80]
            if len(matches) == 1 else None
        )
        matched_asset_display_name = (
            (str(getattr(matches[0], "displayName", "") or "").strip()[:80] or None)
            if len(matches) == 1 else None
        )
        logger.info(
            "DEMO deposit currency lookup asset_count=%d matching_asset_count=%d "
            "asset_name=%r asset_display_name=%r resolved_code=%s",
            asset_count, len(matches), matched_asset_name,
            matched_asset_display_name, deposit_asset_code or "UNRESOLVED",
        )
        if int(reconcile.ctidTraderAccountId) != account_id or int(pnl.ctidTraderAccountId) != account_id:
            raise CTraderAuthError("cTrader account-state responses do not match.")
        if not trader.HasField("moneyDigits"):
            raise CTraderAuthError("Account currency precision is unavailable.")
        balance = _money(trader.balance, int(trader.moneyDigits))
        if not pnl.HasField("moneyDigits"):
            raise CTraderAuthError("Unrealized PnL precision is unavailable.")
        pnl_digits = int(pnl.moneyDigits)
        open_positions = []
        for position in reconcile.position:
            if int(position.positionStatus) != 1:
                continue
            trade = position.tradeData
            open_positions.append({
                "position_id": int(position.positionId),
                "symbol_id": int(trade.symbolId),
                "side": "BUY" if int(trade.tradeSide) == 1 else "SELL",
                "label": str(getattr(trade, "label", "") or "")[:80],
                "used_margin": (
                    _money(
                        position.usedMargin,
                        int(position.moneyDigits) if position.HasField("moneyDigits") else int(trader.moneyDigits),
                    ) if position.HasField("usedMargin") else None
                ),
                "volume_units": int(trade.volume) / 100,
                "volume_protocol_units": int(trade.volume),
                "entry_price": float(position.price) if position.HasField("price") else None,
                "stop_loss": float(position.stopLoss) if position.HasField("stopLoss") else None,
                "take_profit": float(position.takeProfit) if position.HasField("takeProfit") else None,
                "open_timestamp_ms": (
                    int(trade.openTimestamp)
                    if hasattr(trade, "HasField") and trade.HasField("openTimestamp")
                    else None
                ),
            })
        pending_orders = []
        for order in getattr(reconcile, "order", []):
            trade = getattr(order, "tradeData", None)
            pending_orders.append({
                "order_id": int(order.orderId) if hasattr(order, "orderId") else None,
                "symbol_id": int(trade.symbolId) if trade is not None and hasattr(trade, "symbolId") else None,
                "side": (
                    "BUY" if int(trade.tradeSide) == 1 else "SELL"
                ) if trade is not None and hasattr(trade, "tradeSide") else None,
                "volume_protocol_units": int(trade.volume) if trade is not None and hasattr(trade, "volume") else None,
                "order_type": int(order.orderType) if hasattr(order, "orderType") else None,
                "order_status": int(order.orderStatus) if hasattr(order, "orderStatus") else None,
                "limit_price": float(order.limitPrice) if hasattr(order, "limitPrice") else None,
                "stop_price": float(order.stopPrice) if hasattr(order, "stopPrice") else None,
                "expiration_timestamp_ms": int(order.expirationTimestamp) if hasattr(order, "expirationTimestamp") else None,
                "last_update_timestamp_ms": int(order.utcLastUpdateTimestamp) if hasattr(order, "utcLastUpdateTimestamp") else None,
                "label": str(order.label)[:80] if hasattr(order, "label") else None,
            })
        pnl_by_id = {}
        for item in pnl.positionUnrealizedPnL:
            position_id = int(item.positionId)
            if position_id in pnl_by_id:
                raise CTraderAuthError("Duplicate position PnL was returned.")
            pnl_by_id[position_id] = _money(item.netUnrealizedPnL, pnl_digits)
        expected_ids = {row["position_id"] for row in open_positions}
        if set(pnl_by_id) != expected_ids:
            raise CTraderAuthError("Open-position PnL snapshot is incomplete.")
        for row in open_positions:
            row["net_unrealized_pnl"] = round(pnl_by_id[row["position_id"]], 8)
        net_unrealized = sum(pnl_by_id.values())
        equity = balance + net_unrealized
        used_margin_verified = all(row.get("used_margin") is not None for row in open_positions)
        used_margin = sum(float(row["used_margin"]) for row in open_positions) if used_margin_verified else None
        free_margin = equity - used_margin if used_margin is not None else None
        if balance <= 0 or equity <= 0:
            raise CTraderAuthError("cTrader returned a non-positive account balance or equity.")
        return {
            "mode": "DEMO",
            "account_id": account_id,
            "deposit_asset_id": deposit_asset_id,
            "deposit_asset_code": deposit_asset_code,
            "deposit_asset_diagnostic": {
                "asset_count": asset_count,
                "matching_asset_count": len(matches),
                "matched_asset_name": matched_asset_name,
                "matched_asset_display_name": matched_asset_display_name,
                "resolved": deposit_asset_code is not None,
            },
            "money_digits": int(trader.moneyDigits),
            "manager_bonus": _money(trader.managerBonus, int(trader.moneyDigits)) if trader.HasField("managerBonus") else 0.0,
            "ib_bonus": _money(trader.ibBonus, int(trader.moneyDigits)) if trader.HasField("ibBonus") else 0.0,
            "non_withdrawable_bonus": _money(trader.nonWithdrawableBonus, int(trader.moneyDigits)) if trader.HasField("nonWithdrawableBonus") else 0.0,
            "is_limited_risk": bool(trader.isLimitedRisk) if trader.HasField("isLimitedRisk") else False,
            "limited_risk_margin_calculation_strategy": (
                int(trader.limitedRiskMarginCalculationStrategy)
                if trader.HasField("limitedRiskMarginCalculationStrategy") else None
            ),
            "swap_free": bool(trader.swapFree) if trader.HasField("swapFree") else False,
            "account_classification_confirmed": True,
            "read_only": True,
            "orders_submitted": False,
            "balance": round(balance, 8),
            "balance_version": int(trader.balanceVersion) if trader.HasField("balanceVersion") else None,
            "equity": round(equity, 8),
            "used_margin": round(used_margin, 8) if used_margin is not None else None,
            "used_margin_verified": used_margin_verified,
            "free_margin": round(free_margin, 8) if free_margin is not None else None,
            "access_rights": int(trader.accessRights) if trader.HasField("accessRights") else None,
            "trading_permission_confirmed": (
                trader.HasField("accessRights") and int(trader.accessRights) == 0
            ),
            "net_unrealized_pnl": round(net_unrealized, 8),
            "open_positions_count": len(open_positions),
            "open_positions": open_positions,
            "pending_orders_count": len(pending_orders),
            "pending_orders": pending_orders,
            "broker_reconciliation_complete": True,
            "daily_loss_pct": None,
            "daily_loss_status": "NOT_ESTABLISHED",
            "risk_ready": False,
        }
    except CTraderAuthError:
        raise
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise CTraderAuthError("cTrader returned an incomplete or malformed account snapshot.") from exc


@serialize_ctrader_connection
def fetch_demo_account_state(
    *, client_id: str, client_secret: str, access_token: str,
    account_id: int, timeout: float = 20.0,
    authorized_accounts: list[dict] | None = None,
):
    """Fetch DEMO balance, equity and open positions; never sends trading requests."""
    if not all((client_id, client_secret, access_token)):
        raise CTraderAuthError("cTrader application credentials and access token are required.")
    if timeout <= 0 or timeout > 60:
        raise CTraderAuthError("Account-state timeout must be between 0 and 60 seconds.")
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
            ProtoOAAccountAuthRes, ProtoOAApplicationAuthRes, ProtoOAErrorRes,
            ProtoOATraderReq, ProtoOATraderRes, ProtoOAReconcileReq,
            ProtoOAReconcileRes, ProtoOAGetPositionUnrealizedPnLReq,
            ProtoOAGetPositionUnrealizedPnLRes, ProtoOAAssetListReq,
            ProtoOAAssetListRes,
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
            finish(error=CTraderAuthError("cTrader DEMO account-state transport failed."))

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(on_error)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    error = Protobuf.extract(message)
                    error_code = str(getattr(error, "errorCode", "") or "UNKNOWN")[:80]
                    description = str(getattr(error, "description", "") or "")[:180]
                    rejected_account_id = (
                        int(error.ctidTraderAccountId)
                        if hasattr(error, "HasField") and error.HasField("ctidTraderAccountId")
                        else None
                    )
                    logger.error(
                        "cTrader DEMO account-state broker error at stage=%s code=%s account_id=%s description=%s",
                        stage["value"], error_code, rejected_account_id, description,
                    )
                    finish(error=CTraderAuthError("cTrader rejected the DEMO account-state request; inspect service logs for its error code."))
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
                    trader_req = ProtoOATraderReq()
                    trader_req.ctidTraderAccountId = account_id
                    reconcile_req = ProtoOAReconcileReq()
                    reconcile_req.ctidTraderAccountId = account_id
                    pnl_req = ProtoOAGetPositionUnrealizedPnLReq()
                    pnl_req.ctidTraderAccountId = account_id
                    assets_req = ProtoOAAssetListReq()
                    assets_req.ctidTraderAccountId = account_id
                    # Keep the asset catalogue request isolated from the three
                    # account snapshot requests. This makes an empty broker
                    # asset response distinguishable from a concurrent-response
                    # handling issue and preserves account-scoped correlation.
                    received["asset_request"] = False
                    stage["value"] = "snapshot"
                    for request in (trader_req, reconcile_req, pnl_req):
                        client.send(request).addErrback(on_error)
                    received["_asset_request_message"] = assets_req
                    return
                if stage["value"] in {"snapshot", "asset_catalogue"}:
                    expected = {
                        ProtoOATraderRes().payloadType: "trader",
                        ProtoOAReconcileRes().payloadType: "reconcile",
                        ProtoOAGetPositionUnrealizedPnLRes().payloadType: "pnl",
                        ProtoOAAssetListRes().payloadType: "assets",
                    }
                    key = expected.get(message.payloadType)
                    if key:
                        response = Protobuf.extract(message)
                        if int(response.ctidTraderAccountId) != account_id:
                            finish(error=CTraderAuthError("cTrader returned account data for a different account."))
                            return
                        received[key] = response.trader if key == "trader" else response
                        snapshot_keys = {"trader", "reconcile", "pnl"}
                        if snapshot_keys.issubset(received) and not received["asset_request"]:
                            received["asset_request"] = True
                            client.send(received["_asset_request_message"]).addErrback(on_error)
                            stage["value"] = "asset_catalogue"
                            return
                        if key == "assets":
                            assets = list(getattr(response, "asset", []))
                            logger.info(
                                "DEMO asset catalogue response account_id=%s asset_count=%d",
                                account_id, len(assets),
                            )
                            finish(value=summarise_account_state(
                                received["trader"], received["reconcile"],
                                received["pnl"], assets,
                            ))
            except CTraderAuthError as exc:
                finish(error=exc)
            except Exception as exc:
                logger.exception("DEMO account-state protobuf handling failed; exception_type=%s", type(exc).__name__)
                finish(error=CTraderAuthError("cTrader returned an unreadable DEMO account-state response."))

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, None, CTraderAuthError("cTrader DEMO account-state request timed out."))

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise CTraderAuthError("cTrader DEMO account-state request timed out.") from exc
