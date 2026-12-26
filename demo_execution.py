"""DEMO-only protected market execution with fail-closed reconciliation."""
from __future__ import annotations

import os
from concurrent.futures import Future, TimeoutError as FutureTimeout
from datetime import datetime, timezone

from ctrader_accounts import _configure_response_timeout, _get_reactor, discover_authorized_accounts
from ctrader_account_state import fetch_demo_account_state
from ctrader_daily_loss import fetch_demo_daily_history, summarise_daily_loss, nairobi_daily_history_window
from ctrader_spot_prices import fetch_demo_spot_prices
from ctrader_conversion_quotes import fetch_demo_conversion_quotes
from ctrader_auth import CTraderAuthError, select_demo_account
from execution_slippage import measure_fill_slippage
from ctrader_execution_verify import (
    verify_demo_execution_event, verify_demo_reconciled_position,
    ExecutionVerificationError,
)
from ctrader_session import (
    build_application_auth_request, build_demo_account_auth_request,
    build_demo_market_order_request, build_demo_close_position_request,
    build_demo_amend_position_sltp_request,
    build_demo_reconcile_request, build_demo_cancel_order_request,
)
from config import DEFAULT_RISK_LIMITS, LIVE_TRADING_ENABLED, MODE


class DemoExecutionError(RuntimeError):
    """Raised when autonomous DEMO execution prerequisites are not met."""


class DemoExecutionNotSentError(DemoExecutionError):
    """A pre-send validation failed; no broker order request was transmitted."""

def _protection_repair_prices(*, entry_price, side, relative_stop_loss, relative_take_profit, digits):
    """Calculate broker-price SL/TP from cTrader relative price units."""
    from math import isfinite
    values = (float(entry_price), int(relative_stop_loss), int(relative_take_profit), int(digits))
    entry, stop_units, target_units, precision = values
    if not isfinite(entry) or entry <= 0 or stop_units <= 0 or target_units <= 0 or not 2 <= precision <= 10:
        raise DemoExecutionError("Protection repair inputs are invalid.")
    stop_distance, target_distance = stop_units / 100000.0, target_units / 100000.0
    direction = str(side).upper()
    if direction == "BUY":
        stop, target = round(entry - stop_distance, precision), round(entry + target_distance, precision)
        valid = stop < entry < target
    elif direction == "SELL":
        stop, target = round(entry + stop_distance, precision), round(entry - target_distance, precision)
        valid = target < entry < stop
    else:
        raise DemoExecutionError("Protection repair side is invalid.")
    if not valid or stop <= 0 or target <= 0:
        raise DemoExecutionError("Calculated protection repair prices are invalid.")
    return stop, target

def _max_entry_deviation_pips(candidate, pip_size):
    """Allow modest quote drift in proportion to the protected stop distance."""
    try:
        pip = float(pip_size)
        stop_distance = abs(float(candidate["entry_price"]) - float(candidate["stop_loss"]))
        if pip <= 0 or stop_distance <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise DemoExecutionError("Candidate stop distance is invalid for repricing.") from exc
    return max(1.0, (stop_distance / pip) * 0.25)


def _preflight(*, candidate, account_state, account_id):
    if MODE != "DEMO" or LIVE_TRADING_ENABLED:
        raise DemoExecutionError("Live mode is disabled; only DEMO execution is allowed.")
    if os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true":
        raise DemoExecutionError("Runtime live-trading flag must remain false.")
    if os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() != "true":
        raise DemoExecutionError("Autonomous DEMO execution is disabled by its safety switch.")
    if not isinstance(candidate, dict) or candidate.get("mode") != "DEMO":
        raise DemoExecutionError("A DEMO candidate is required.")
    if not candidate.get("candidate") or candidate.get("orders_submitted") is not False:
        raise DemoExecutionError("Candidate is not eligible for first-time execution.")
    if candidate.get("volume_protocol_units", 0) <= 0:
        raise DemoExecutionError("Candidate volume is invalid.")
    if candidate.get("estimated_stop_loss", float("inf")) > candidate.get("risk_budget", 0):
        raise DemoExecutionError("Candidate stop-loss estimate exceeds its risk budget.")
    if candidate.get("risk_pct", 100) > DEFAULT_RISK_LIMITS.max_risk_per_trade_pct:
        raise DemoExecutionError("Candidate risk exceeds the configured per-trade limit.")
    if candidate.get("quote_age_seconds", float("inf")) > DEFAULT_RISK_LIMITS.max_quote_age_seconds:
        raise DemoExecutionError("Candidate quote is stale.")
    if not isinstance(account_state, dict) or account_state.get("mode") != "DEMO":
        raise DemoExecutionError("A verified DEMO account state is required.")
    if account_state.get("account_id") != account_id:
        raise DemoExecutionError("Candidate and account IDs do not match.")
    if account_state.get("balance_version") is None:
        raise DemoExecutionError("Broker balance version is required for consistent daily risk.")
    if not account_state.get("account_classification_confirmed"):
        raise DemoExecutionError("DEMO account classification is unconfirmed.")
    if not account_state.get("trading_permission_confirmed"):
        raise DemoExecutionError("Broker account trade permission is unconfirmed.")
    if not account_state.get("token_trade_permission_confirmed"):
        raise DemoExecutionError("cTrader token trade scope is unconfirmed.")
    if account_state.get("is_limited_risk") or account_state.get("swap_free"):
        raise DemoExecutionError("Limited-risk or swap-free accounts require unsupported protection/rollover handling.")
    if account_state.get("daily_loss_status") != "VERIFIED" or not account_state.get("risk_ready"):
        raise DemoExecutionError("Daily-loss history is not verified.")
    if float(account_state.get("daily_loss_pct", 100)) >= DEFAULT_RISK_LIMITS.max_daily_loss_pct:
        raise DemoExecutionError("Daily loss limit has been reached.")
    total_exposure = int(account_state.get("open_positions_count", 999)) + int(account_state.get("pending_orders_count", 999))
    if total_exposure >= DEFAULT_RISK_LIMITS.max_open_positions:
        raise DemoExecutionError("Maximum open positions or pending orders reached.")
    symbol_id = int(candidate.get("symbol_id", 0))
    if symbol_id <= 0:
        raise DemoExecutionError("Candidate broker symbol ID is missing.")
    digits = candidate.get("digits")
    if isinstance(digits, bool) or not isinstance(digits, int) or not 2 <= digits <= 10:
        raise DemoExecutionError("Candidate broker price precision is missing.")
    pip_position = candidate.get("pip_position")
    if isinstance(pip_position, bool) or not isinstance(pip_position, int) or not 1 <= pip_position <= digits:
        raise DemoExecutionError("Candidate broker pip precision is invalid.")
    if any(int(row.get("symbol_id", 0)) == symbol_id for row in account_state.get("open_positions", [])):
        raise DemoExecutionError("An open position already exists for this symbol.")
    as_of = account_state.get("as_of_utc")
    if not as_of:
        raise DemoExecutionError("Daily-loss snapshot timestamp is missing.")
    try:
        snapshot_time = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        if snapshot_time.tzinfo is None:
            raise ValueError
        age = (datetime.now(timezone.utc) - snapshot_time.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        raise DemoExecutionError("Daily-loss snapshot timestamp is invalid.")
    if age < -5 or age > 60:
        raise DemoExecutionError("Daily-loss snapshot is stale; regenerate the candidate.")
    for key in ("signal_key", "client_order_id", "side", "entry_price", "stop_loss", "take_profit"):
        if candidate.get(key) in (None, ""):
            raise DemoExecutionError(f"Candidate field {key} is missing.")


def _resolve_execution_accounts(*, client_id, client_secret, access_token,
                                account_id, account_state, authorized_accounts,
                                daily_history_snapshot, timeout):
    """Reuse an already verified DEMO account list, or perform legacy discovery."""
    if authorized_accounts is None:
        authorised = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=timeout,
        )
        if not authorised.get("trade_permission_confirmed"):
            raise DemoExecutionError("cTrader access token is not granted trade scope.")
        accounts = authorised.get("accounts", [])
    else:
        if not account_state.get("token_trade_permission_confirmed"):
            raise DemoExecutionError("Verified M1 context lacks cTrader token trade scope.")
        if (not isinstance(daily_history_snapshot, dict)
                or not daily_history_snapshot.get("trade_permission_confirmed")):
            raise DemoExecutionError("Reused daily-history snapshot does not confirm token trade scope.")
        accounts = authorized_accounts
    select_demo_account(accounts, account_id)
    return accounts


def execute_reserved_demo_market_order(*, client_id, client_secret, access_token,
                                        account_id, candidate, account_state,
                                        intent_state, authorized_accounts=None,
                                        daily_history_snapshot=None, timeout=20.0):
    """Submit one already-reserved DEMO order; ambiguous sends are never retried.

    The caller must persist the intent as SENT before invoking this function.
    This function never uses the LIVE endpoint and never changes the live flag.
    """
    execution_quote_evidence = None
    try:
        _preflight(candidate=candidate, account_state=account_state, account_id=account_id)
        if intent_state != "SENT":
            raise DemoExecutionError("Persistent order intent must be marked SENT before network submission.")
        if not all((client_id, client_secret, access_token)):
            raise DemoExecutionError("cTrader application credentials and access token are required.")
        if timeout <= 0 or timeout > 60:
            raise DemoExecutionError("Execution timeout must be between 0 and 60 seconds.")
    except DemoExecutionError as exc:
        raise DemoExecutionNotSentError(str(exc)) from exc

    try:
        # The M1 path reuses its just-verified account list and trade-scope
        # evidence; other callers retain the independent discovery flow.
        accounts = _resolve_execution_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
            account_state=account_state, authorized_accounts=authorized_accounts,
            daily_history_snapshot=daily_history_snapshot, timeout=timeout,
        )
        account_auth = build_demo_account_auth_request(accounts, account_id, access_token)
        # Both the legacy and reused-snapshot paths use the same Nairobi
        # calendar-day window when recalculating the final loss percentage.
        now = datetime.now(timezone.utc)
        from_ms, to_ms = nairobi_daily_history_window(now)

        if daily_history_snapshot is None:
            # Legacy callers retain the full independent final risk reconciliation.
            fresh_account_before = fetch_demo_account_state(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id, timeout=timeout,
                authorized_accounts=authorized_accounts,
            )
            if fresh_account_before.get("balance_version") is None:
                raise DemoExecutionError("Broker balance version is unavailable for final risk reconciliation.")
            daily_history = fetch_demo_daily_history(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                from_timestamp=from_ms, to_timestamp=to_ms, timeout=timeout,
                authorized_accounts=authorized_accounts,
            )
            if not daily_history.get("trade_permission_confirmed"):
                raise DemoExecutionError("Fresh cTrader token trade permission is unconfirmed.")
            fresh_account = fetch_demo_account_state(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id, timeout=timeout,
                authorized_accounts=authorized_accounts,
            )
            if (
                fresh_account.get("balance_version") != fresh_account_before.get("balance_version")
                or fresh_account.get("balance") != fresh_account_before.get("balance")
            ):
                raise DemoExecutionError("Account balance changed during final daily-risk reconciliation.")
        else:
            if not isinstance(daily_history_snapshot, dict) or not daily_history_snapshot.get("trade_permission_confirmed"):
                raise DemoExecutionError("Reused daily-history snapshot does not confirm token trade scope.")
            if account_state.get("balance_version") is None:
                raise DemoExecutionError("Reused DEMO account snapshot lacks a balance version.")
            daily_history = daily_history_snapshot
            # One fresh broker snapshot is still mandatory immediately before
            # sending. It must match the verified balance version used to size
            # the candidate; otherwise the candidate is discarded.
            fresh_account = fetch_demo_account_state(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id, timeout=timeout,
                authorized_accounts=authorized_accounts,
            )
            if (
                fresh_account.get("balance_version") != account_state.get("balance_version")
                or fresh_account.get("balance") != account_state.get("balance")
            ):
                raise DemoExecutionError("Account balance changed since the verified M1 risk snapshot.")
        if not fresh_account.get("account_classification_confirmed") or not fresh_account.get("trading_permission_confirmed"):
            raise DemoExecutionError("Broker DEMO classification or FULL_ACCESS permission is no longer confirmed.")
        if fresh_account.get("account_id") != account_id or fresh_account.get("mode") != "DEMO":
            raise DemoExecutionError("Fresh broker account snapshot does not match the selected DEMO account.")
        if fresh_account.get("is_limited_risk") or fresh_account.get("swap_free"):
            raise DemoExecutionError("Fresh broker account has unsupported limited-risk or swap-free settings.")
        try:
            old_equity = float(candidate["account_equity"])
            fresh_equity = float(fresh_account["equity"])
            if abs(fresh_equity - old_equity) > max(0.01, old_equity * 0.001):
                raise DemoExecutionError("Account equity changed; regenerate the position size before execution.")
        except (KeyError, TypeError, ValueError):
            raise DemoExecutionError("Candidate equity basis is unavailable.")
        fresh_total_exposure = int(fresh_account.get("open_positions_count", 999)) + int(fresh_account.get("pending_orders_count", 999))
        if fresh_total_exposure >= DEFAULT_RISK_LIMITS.max_open_positions:
            raise DemoExecutionError("Maximum open positions or pending orders reached before execution.")
        expected_margin = candidate.get("expected_margin")
        if expected_margin is not None:
            fresh_free_margin = fresh_account.get("free_margin")
            reserve_fraction = float(candidate.get("margin_reserve_fraction", 0.50))
            if (not fresh_account.get("used_margin_verified")
                    or fresh_free_margin is None
                    or float(fresh_free_margin) <= 0
                    or float(expected_margin) > float(fresh_free_margin) * (1.0 - reserve_fraction)):
                raise DemoExecutionError("Fresh broker free margin no longer supports the selected volume; regenerate the candidate.")
        if any(row.get("symbol_id") == int(candidate["symbol_id"])
               for row in fresh_account.get("open_positions", [])):
            raise DemoExecutionError("A position for this symbol appeared before execution.")
        fresh_daily = summarise_daily_loss(
            account_id=account_id,
            deals_response=daily_history["deals"],
            cashflow_response=daily_history["cashflows"],
            current_balance=fresh_account["balance"],
            current_equity=fresh_account["equity"],
            net_unrealized_pnl=fresh_account["net_unrealized_pnl"],
            money_digits=fresh_account["money_digits"],
            bonus_balances={
                "manager_bonus": fresh_account["manager_bonus"],
                "ib_bonus": fresh_account["ib_bonus"],
                "non_withdrawable_bonus": fresh_account["non_withdrawable_bonus"],
            },
            from_timestamp=from_ms, to_timestamp=to_ms,
        )
        if fresh_daily["daily_loss_status"] != "VERIFIED" or fresh_daily["daily_loss_pct"] >= DEFAULT_RISK_LIMITS.max_daily_loss_pct:
            raise DemoExecutionError("Fresh daily-loss verification blocks DEMO execution.")
        # Recheck both executable price sides and the account-currency conversion immediately before send.
        spot_snapshot = fetch_demo_spot_prices(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
            symbols=(candidate["symbol"],), timeout=timeout,
            authorized_accounts=authorized_accounts,
        )
        if spot_snapshot.get("mode") != "DEMO" or spot_snapshot.get("account_id") != account_id:
            raise DemoExecutionError("Fresh market quote snapshot is not from the selected DEMO account.")
        symbol_key = "".join(ch for ch in str(candidate["symbol"]).upper() if ch.isalpha())
        price_rows = [
            item for item in spot_snapshot.get("prices", [])
            if "".join(ch for ch in str(item.get("symbol", "")).upper() if ch.isalpha()) == symbol_key
            and item.get("status") == "available"
        ]
        if len(price_rows) != 1:
            raise DemoExecutionError("Fresh executable bid/ask is unavailable.")
        price_row = price_rows[0]
        quote_now = datetime.now(timezone.utc).timestamp()
        try:
            bid, ask = float(price_row["bid"]), float(price_row["ask"])
            bid_timestamp = float(price_row["bid_timestamp"])
            ask_timestamp = float(price_row["ask_timestamp"])
            bid_age = quote_now - bid_timestamp / 1000.0
            ask_age = quote_now - ask_timestamp / 1000.0
            pip_position = int(candidate["pip_position"])
            pip_size = 10 ** (-pip_position)
            spread_pips = (ask - bid) / pip_size
            current_entry = ask if candidate["side"] == "BUY" else bid
            deviation_pips = abs(current_entry - float(candidate["entry_price"])) / pip_size
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
            raise DemoExecutionError("Fresh executable quote fields are incomplete.") from exc
        if any(not 0 <= age <= DEFAULT_RISK_LIMITS.max_quote_age_seconds for age in (bid_age, ask_age)):
            raise DemoExecutionError("Fresh executable bid or ask is stale.")
        if spread_pips > DEFAULT_RISK_LIMITS.max_spread_pips:
            raise DemoExecutionError("Fresh executable spread exceeds the configured limit.")
        # Market orders attach SL/TP as relative distances, so modest quote drift
        # does not increase the configured per-trade cash risk. Replace the old
        # fixed one-pip cutoff with a limit tied to the protected stop distance.
        max_deviation_pips = _max_entry_deviation_pips(candidate, pip_size)
        if deviation_pips > max_deviation_pips:
            raise DemoExecutionError(
                "Price moved beyond the risk-relative repricing limit; regenerate the candidate."
            )
        if int(candidate["quote_asset_id"]) != int(candidate["deposit_asset_id"]):
            fresh_conversion = fetch_demo_conversion_quotes(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                source_asset_id=int(candidate["quote_asset_id"]),
                deposit_asset_id=int(candidate["deposit_asset_id"]),
                timeout=timeout, authorized_accounts=authorized_accounts,
            )
            old_rate = float(candidate["conversion_rate"])
            new_rate = float(fresh_conversion["conversion_rate"])
            if fresh_conversion.get("mode") != "DEMO" or fresh_conversion.get("account_id") != account_id:
                raise DemoExecutionError("Fresh account-currency conversion is not verified.")
            if old_rate <= 0 or abs(new_rate / old_rate - 1.0) > 0.001:
                raise DemoExecutionError("Account-currency conversion moved; regenerate position sizing.")
        send_time = datetime.now(timezone.utc).timestamp()
        if any(
            not 0 <= send_time - stamp / 1000.0 <= DEFAULT_RISK_LIMITS.max_quote_age_seconds
            for stamp in (bid_timestamp, ask_timestamp)
        ):
            raise DemoExecutionError("Executable bid/ask expired before order submission.")
        execution_quote_evidence = {
            "symbol": str(candidate["symbol"]).upper(),
            "symbol_id": int(candidate["symbol_id"]),
            "side": candidate["side"],
            "bid": bid,
            "ask": ask,
            "bid_timestamp_ms": int(bid_timestamp),
            "ask_timestamp_ms": int(ask_timestamp),
            "quote_observed_at_utc": datetime.fromtimestamp(quote_now, timezone.utc).isoformat(),
            "order_send_preflight_at_utc": datetime.fromtimestamp(send_time, timezone.utc).isoformat(),
            "bid_age_seconds_at_send": max(0.0, send_time - bid_timestamp / 1000.0),
            "ask_age_seconds_at_send": max(0.0, send_time - ask_timestamp / 1000.0),
            "spread_pips": spread_pips,
            "pip_size": pip_size,
            "reference_executable_price": current_entry,
            "signal_entry_price": float(candidate["entry_price"]),
            "reference_price_basis": "ASK_FOR_BUY_BID_FOR_SELL",
            "slippage_status": "AWAITING_BROKER_FILL_PRICE",
        }
        fresh_total_exposure = int(fresh_account.get("open_positions_count", 999)) + int(fresh_account.get("pending_orders_count", 999))
        if fresh_total_exposure >= DEFAULT_RISK_LIMITS.max_open_positions:
            raise DemoExecutionError("Maximum open positions or pending orders reached before execution.")
        if any(row.get("symbol_id") == int(candidate["symbol_id"])
               for row in fresh_account.get("open_positions", [])):
            raise DemoExecutionError("A position for this symbol appeared before execution.")
    
        request = build_demo_market_order_request(
            account_id=account_id,
            symbol_id=int(candidate["symbol_id"]),
            side=candidate["side"],
            volume=int(candidate["volume_protocol_units"]),
            entry_price=candidate["entry_price"],
            stop_loss=candidate["stop_loss"],
            take_profit=candidate["take_profit"],
            client_order_id=candidate["client_order_id"],
        )
    
    except Exception as exc:
        raise DemoExecutionNotSentError(str(exc)[:240]) from exc

    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes, ProtoOAAccountAuthRes, ProtoOAErrorRes,
            ProtoOAExecutionEvent, ProtoOAOrderErrorEvent, ProtoOAReconcileRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        sent = {"value": False}
        close_position = {"id": None}
        repair_position = {"id": None}
        known_order = {"id": None}

        def finish(value):
            if result.done():
                return
            try:
                client.stopService()
            except Exception:
                pass
            if isinstance(value, dict) and execution_quote_evidence is not None:
                value = {**value, "execution_quote_evidence": execution_quote_evidence}
                if value.get("status") == "FILLED_AND_PROTECTED":
                    actual_fill = value.get("deal_execution_price")
                    if actual_fill is not None:
                        try:
                            value["fill_slippage"] = {
                                **measure_fill_slippage(
                                    quote_evidence=execution_quote_evidence,
                                    actual_fill_price=float(actual_fill),
                                ),
                                "broker_deal_execution_timestamp": value.get("deal_execution_timestamp"),
                            }
                            value["execution_quote_evidence"] = {
                                **execution_quote_evidence, "slippage_status": "MEASURED",
                            }
                        except (TypeError, ValueError):
                            value["fill_slippage"] = {
                                "status": "UNAVAILABLE",
                                "reason": "broker_fill_or_reference_quote_invalid",
                            }
                    else:
                        value["fill_slippage"] = {
                            "status": "UNAVAILABLE",
                            "reason": "broker_execution_price_missing",
                        }
            result.set_result(value)

        def fail_transport(_failure):
            if stage["value"] in {"cancel_partial", "reconcile_after_partial_cancel"}:
                finish({
                    "status": "PARTIAL_CANCEL_UNCONFIRMED",
                    "orders_submitted": True,
                    "requires_manual_intervention": True,
                    "retry_allowed": False,
                })
            elif stage["value"] == "emergency_close":
                finish({
                    "status": "EMERGENCY_CLOSE_UNCONFIRMED",
                    "orders_submitted": True,
                    "position_id": close_position["id"],
                    "requires_manual_intervention": True,
                    "retry_allowed": False,
                })
            elif sent["value"]:
                finish({
                    "status": "UNKNOWN",
                    "orders_submitted": True,
                    "requires_reconciliation": True,
                    "retry_allowed": False,
                })
            else:
                finish({
                    "status": "NOT_SENT",
                    "orders_submitted": False,
                    "retry_allowed": False,
                })

        def emergency_close(position):
            try:
                if int(position.positionStatus) != 1:
                    finish({
                        "status": "FILLED_POSITION_NOT_OPEN",
                        "orders_submitted": True,
                        "position_id": int(position.positionId),
                        "requires_reconciliation": True,
                        "retry_allowed": False,
                    })
                    return
                position_id = int(position.positionId)
                volume = int(position.tradeData.volume)
                if position_id <= 0 or volume <= 0:
                    raise ValueError
                close_position["id"] = position_id
                stage["value"] = "emergency_close"
                client.send(build_demo_close_position_request(
                    account_id=account_id, position_id=position_id, volume=volume,
                )).addErrback(fail_transport)
            except Exception:
                finish({
                    "status": "EMERGENCY_CLOSE_UNCONFIRMED",
                    "orders_submitted": True,
                    "position_id": close_position["id"],
                    "requires_manual_intervention": True,
                    "retry_allowed": False,
                })

        def cancel_partial_remainder():
            if known_order["id"] is None:
                finish({
                    "status": "PARTIAL_CANCEL_UNCONFIRMED",
                    "orders_submitted": True,
                    "requires_manual_intervention": True,
                    "retry_allowed": False,
                })
                return
            stage["value"] = "cancel_partial"
            client.send(build_demo_cancel_order_request(
                account_id=account_id, order_id=known_order["id"],
            )).addErrback(fail_transport)

        def reconcile_after_partial_cancel():
            stage["value"] = "reconcile_after_partial_cancel"
            client.send(build_demo_reconcile_request(account_id)).addErrback(fail_transport)

        def attempt_protection_repair(position):
            """Attempt one absolute broker SL/TP amendment before risk-closing the fill."""
            try:
                if int(position.positionStatus) != 1 or not position.HasField("price"):
                    emergency_close(position)
                    return
                position_id = int(position.positionId)
                entry = float(position.price)
                stop, target = _protection_repair_prices(
                    entry_price=entry, side=candidate["side"],
                    relative_stop_loss=request.relativeStopLoss,
                    relative_take_profit=request.relativeTakeProfit,
                    digits=candidate["digits"],
                )
                if position.HasField("stopLoss") and float(position.stopLoss) > 0:
                    stop = float(position.stopLoss)
                if position.HasField("takeProfit") and float(position.takeProfit) > 0:
                    target = float(position.takeProfit)
                if position_id <= 0:
                    raise DemoExecutionError("Protection repair position ID is invalid.")
                repair_position["id"] = position_id
                repair_position["object"] = position
                stage["value"] = "amend_protection"
                logger.error("DEMO_PROTECTION_REPAIR_ATTEMPT symbol=%s position_id=%s", candidate.get("symbol"), position_id)
                client.send(build_demo_amend_position_sltp_request(
                    account_id=account_id, position_id=position_id,
                    stop_loss=stop, take_profit=target,
                )).addErrback(fail_transport)
            except Exception as exc:
                logger.error("DEMO_PROTECTION_REPAIR_PREPARATION_FAILED symbol=%s error_type=%s", candidate.get("symbol"), type(exc).__name__)
                emergency_close(position)

        def reconcile_after_protection_repair():
            stage["value"] = "reconcile_after_protection_repair"
            client.send(build_demo_reconcile_request(account_id)).addErrback(fail_transport)
        def reconcile_for_close():
            stage["value"] = "reconcile_after_fill"
            client.send(build_demo_reconcile_request(account_id)).addErrback(fail_transport)

        def reconcile_after_close():
            stage["value"] = "reconcile_after_close"
            client.send(build_demo_reconcile_request(account_id)).addErrback(fail_transport)

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(fail_transport)

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    if stage["value"] == "amend_protection":
                        emergency_close(repair_position["object"])
                    elif stage["value"] in {"cancel_partial", "reconcile_after_partial_cancel"}:
                        finish({
                            "status": "PARTIAL_CANCEL_UNCONFIRMED",
                            "orders_submitted": True,
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                    elif stage["value"] == "emergency_close":
                        finish({
                            "status": "EMERGENCY_CLOSE_UNCONFIRMED",
                            "orders_submitted": True,
                            "position_id": close_position["id"],
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                    elif sent["value"]:
                        finish({
                            "status": "UNKNOWN",
                            "orders_submitted": True,
                            "requires_reconciliation": True,
                            "retry_allowed": False,
                        })
                    else:
                        finish({"status": "NOT_SENT", "orders_submitted": False, "retry_allowed": False})
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth).addErrback(fail_transport)
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    response = Protobuf.extract(message)
                    if int(response.ctidTraderAccountId) != account_id:
                        finish({"status": "NOT_SENT", "orders_submitted": False, "reason": "Account auth mismatch."})
                        return
                    sent["value"] = True
                    stage["value"] = "awaiting_execution"
                    client.send(request).addErrback(fail_transport)
                    return
                if message.payloadType == ProtoOAOrderErrorEvent().payloadType:
                    error = Protobuf.extract(message)
                    if int(error.ctidTraderAccountId) != account_id:
                        return
                    if stage["value"] not in {"emergency_close", "amend_protection"} and known_order["id"] is not None and error.HasField("orderId") and int(error.orderId) != known_order["id"]:
                        return
                    if stage["value"] == "amend_protection":
                        emergency_close(repair_position["object"])
                    elif stage["value"] in {"cancel_partial", "reconcile_after_partial_cancel"}:
                        finish({
                            "status": "PARTIAL_CANCEL_UNCONFIRMED",
                            "orders_submitted": True,
                            "requires_manual_intervention": True,
                            "broker_error": str(getattr(error, "errorCode", "unknown")),
                            "retry_allowed": False,
                        })
                    elif stage["value"] == "emergency_close":
                        finish({
                            "status": "EMERGENCY_CLOSE_UNCONFIRMED",
                            "orders_submitted": True,
                            "position_id": close_position["id"],
                            "requires_manual_intervention": True,
                            "broker_error": str(getattr(error, "errorCode", "unknown")),
                            "retry_allowed": False,
                        })
                    else:
                        finish({
                            "status": "REJECTED",
                            "orders_submitted": True,
                            "broker_error": str(getattr(error, "errorCode", "unknown")),
                            "retry_allowed": False,
                        })
                    return
                if message.payloadType == ProtoOAReconcileRes().payloadType and stage["value"] == "reconcile_after_partial_cancel":
                    snapshot = Protobuf.extract(message)
                    if int(snapshot.ctidTraderAccountId) != account_id:
                        finish({
                            "status": "PARTIAL_CANCEL_UNCONFIRMED",
                            "orders_submitted": True,
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                        return
                    expected_side = 1 if candidate["side"] == "BUY" else 2
                    matches = [
                        p for p in snapshot.position
                        if int(p.positionStatus) == 1
                        and int(p.tradeData.symbolId) == int(candidate["symbol_id"])
                        and int(p.tradeData.tradeSide) == expected_side
                        and 0 < int(p.tradeData.volume) <= int(candidate["volume_protocol_units"])
                        and getattr(p.tradeData, "label", "") == "ForexSignalEngine-DEMO"
                    ]
                    if len(matches) == 1:
                        emergency_close(matches[0])
                    elif not matches:
                        finish({
                            "status": "PARTIAL_CANCELLED_NO_POSITION",
                            "orders_submitted": True,
                            "protection_verified": False,
                            "retry_allowed": False,
                        })
                    else:
                        finish({
                            "status": "PARTIAL_CANCEL_UNCONFIRMED",
                            "orders_submitted": True,
                            "matching_positions": len(matches),
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                    return
                if message.payloadType == ProtoOAReconcileRes().payloadType and stage["value"] == "reconcile_after_protection_repair":
                    snapshot = Protobuf.extract(message)
                    if int(snapshot.ctidTraderAccountId) != account_id:
                        finish({"status": "PROTECTION_REPAIR_UNCONFIRMED", "orders_submitted": True, "position_id": repair_position["id"], "requires_manual_intervention": True, "retry_allowed": False})
                        return
                    matches = [p for p in snapshot.position if int(p.positionId) == repair_position["id"] and int(p.positionStatus) == 1]
                    if len(matches) == 1:
                        try:
                            verified = verify_demo_reconciled_position(
                                matches[0], symbol_id=int(candidate["symbol_id"]),
                                side=candidate["side"], requested_volume=int(candidate["volume_protocol_units"]),
                                relative_stop_loss=int(request.relativeStopLoss),
                                relative_take_profit=int(request.relativeTakeProfit),
                                price_tolerance=(0.5 * (10 ** -int(candidate["digits"]))) + 1e-8,
                            )
                            verified["protection_repaired"] = True
                            finish(verified)
                        except ExecutionVerificationError as exc:
                            logger.error("DEMO_PROTECTION_REPAIR_VERIFY_FAILED symbol=%s position_id=%s reason=%s", candidate.get("symbol"), repair_position["id"], str(exc)[:160])
                            emergency_close(matches[0])
                    else:
                        finish({"status": "PROTECTION_REPAIR_POSITION_NOT_FOUND", "orders_submitted": True, "position_id": repair_position["id"], "matching_positions": len(matches), "requires_manual_intervention": True, "retry_allowed": False})
                    return
                if message.payloadType == ProtoOAReconcileRes().payloadType and stage["value"] == "reconcile_after_close":
                    snapshot = Protobuf.extract(message)
                    if int(snapshot.ctidTraderAccountId) != account_id:
                        finish({
                            "status": "EMERGENCY_CLOSE_UNCONFIRMED",
                            "orders_submitted": True,
                            "position_id": close_position["id"],
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                        return
                    still_open = [
                        p for p in snapshot.position
                        if int(p.positionId) == close_position["id"] and int(p.positionStatus) == 1
                    ]
                    if not still_open:
                        finish({
                            "status": "EMERGENCY_CLOSED",
                            "orders_submitted": True,
                            "position_id": close_position["id"],
                            "protection_verified": False,
                            "retry_allowed": False,
                        })
                    else:
                        finish({
                            "status": "EMERGENCY_CLOSE_UNCONFIRMED",
                            "orders_submitted": True,
                            "position_id": close_position["id"],
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                    return
                if message.payloadType == ProtoOAReconcileRes().payloadType and stage["value"] == "reconcile_after_fill":
                    snapshot = Protobuf.extract(message)
                    if int(snapshot.ctidTraderAccountId) != account_id:
                        finish({
                            "status": "UNVERIFIED_POSITION",
                            "orders_submitted": True,
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                        return
                    expected_side = 1 if candidate["side"] == "BUY" else 2
                    matches = [
                        p for p in snapshot.position
                        if int(p.positionStatus) == 1
                        and int(p.tradeData.symbolId) == int(candidate["symbol_id"])
                        and int(p.tradeData.tradeSide) == expected_side
                        and int(p.tradeData.volume) == int(candidate["volume_protocol_units"])
                        and getattr(p.tradeData, "label", "") == "ForexSignalEngine-DEMO"
                    ]
                    if len(matches) == 1:
                        try:
                            verified = verify_demo_reconciled_position(
                                matches[0],
                                symbol_id=int(candidate["symbol_id"]),
                                side=candidate["side"],
                                requested_volume=int(candidate["volume_protocol_units"]),
                                relative_stop_loss=int(request.relativeStopLoss),
                                relative_take_profit=int(request.relativeTakeProfit),
                                price_tolerance=(0.5 * (10 ** -int(candidate["digits"])) ) + 1e-8,
                            )
                            finish(verified)
                        except ExecutionVerificationError as exc:
                            logger.warning(
                                "DEMO reconciled position failed protection verification for %s: %s",
                                candidate.get("symbol"), str(exc)[:200],
                            )
                            attempt_protection_repair(matches[0])
                    else:
                        finish({
                            "status": "UNVERIFIED_POSITION",
                            "orders_submitted": True,
                            "matching_positions": len(matches),
                            "requires_manual_intervention": True,
                            "retry_allowed": False,
                        })
                    return
                if message.payloadType == ProtoOAExecutionEvent().payloadType:
                    event = Protobuf.extract(message)
                    if int(event.ctidTraderAccountId) != account_id:
                        return
                    execution_type = int(event.executionType)
                    if stage["value"] == "cancel_partial":
                        if not event.HasField("order"):
                            return
                        cancel_order = event.order
                        if (
                            not cancel_order.HasField("clientOrderId")
                            or cancel_order.clientOrderId != candidate["client_order_id"]
                        ):
                            return
                        if execution_type == 5:
                            reconcile_after_partial_cancel()
                        elif execution_type == 3:
                            try:
                                verified = verify_demo_execution_event(
                                    event,
                                    account_id=account_id,
                                    client_order_id=candidate["client_order_id"],
                                    symbol_id=int(candidate["symbol_id"]),
                                    side=candidate["side"],
                                    requested_volume=int(candidate["volume_protocol_units"]),
                                    relative_stop_loss=int(request.relativeStopLoss),
                                    relative_take_profit=int(request.relativeTakeProfit),
                                    price_tolerance=(0.5 * (10 ** -int(candidate["digits"]))) + 1e-8,
                                )
                                finish(verified)
                            except ExecutionVerificationError as exc:
                                logger.warning("DEMO fill verification failed for %s: %s", candidate.get("symbol"), str(exc)[:200])
                                if event.HasField("position"):
                                    emergency_close(event.position)
                                else:
                                    reconcile_for_close()
                        elif execution_type in (7, 8):
                            finish({
                                "status": "PARTIAL_CANCEL_UNCONFIRMED",
                                "orders_submitted": True,
                                "requires_manual_intervention": True,
                                "retry_allowed": False,
                            })
                        return
                    if stage["value"] == "amend_protection":
                        if event.HasField("position") and int(event.position.positionId) == repair_position["id"]:
                            reconcile_after_protection_repair()
                        return
                    if stage["value"] == "emergency_close":
                        if event.HasField("position") and int(event.position.positionId) == close_position["id"]:
                            if int(event.position.positionStatus) == 2:
                                finish({
                                    "status": "EMERGENCY_CLOSED",
                                    "orders_submitted": True,
                                    "position_id": close_position["id"],
                                    "protection_verified": False,
                                    "retry_allowed": False,
                                })
                            elif execution_type in (3, 11):
                                reconcile_after_close()
                        elif execution_type in (3, 11):
                            reconcile_after_close()
                        return
                    if stage["value"] not in {"awaiting_execution", "accepted_waiting_fill"}:
                        return
                    if not event.HasField("order"):
                        if execution_type in (3, 11):
                            reconcile_for_close()
                        return
                    order = event.order
                    if not order.HasField("clientOrderId") or order.clientOrderId != candidate["client_order_id"]:
                        if execution_type in (3, 11):
                            reconcile_for_close()
                        return
                    if order.HasField("orderId"):
                        known_order["id"] = int(order.orderId)
                    if execution_type == 2:
                        stage["value"] = "accepted_waiting_fill"
                        return
                    if execution_type == 7:
                        finish({"status": "REJECTED", "orders_submitted": True, "retry_allowed": False})
                        return
                    if execution_type == 11:
                        cancel_partial_remainder()
                        return
                    if execution_type == 3:
                        try:
                            verified = verify_demo_execution_event(
                                event,
                                account_id=account_id,
                                client_order_id=candidate["client_order_id"],
                                symbol_id=int(candidate["symbol_id"]),
                                side=candidate["side"],
                                requested_volume=int(candidate["volume_protocol_units"]),
                                relative_stop_loss=int(request.relativeStopLoss),
                                relative_take_profit=int(request.relativeTakeProfit),
                                price_tolerance=(0.5 * (10 ** -int(candidate["digits"]))) + 1e-8,
                            )
                            finish(verified)
                        except ExecutionVerificationError as exc:
                            logger.warning("DEMO fill verification failed for %s: %s", candidate.get("symbol"), str(exc)[:200])
                            if event.HasField("position"):
                                attempt_protection_repair(event.position)
                            else:
                                reconcile_for_close()
            except Exception:
                if sent["value"]:
                    finish({
                        "status": "UNKNOWN",
                        "orders_submitted": True,
                        "requires_reconciliation": True,
                        "retry_allowed": False,
                    })
                else:
                    finish({"status": "NOT_SENT", "orders_submitted": False, "retry_allowed": False})

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, {
            "status": "EMERGENCY_CLOSE_UNCONFIRMED" if stage["value"] == "emergency_close" else (
                "UNKNOWN" if sent["value"] else "NOT_SENT"
            ),
            "orders_submitted": sent["value"],
            "requires_reconciliation": sent["value"],
            "requires_manual_intervention": stage["value"] == "emergency_close",
            "retry_allowed": False,
        })

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise DemoExecutionError(
            "Execution result is unknown. Do not retry; reconcile broker orders and positions first."
        ) from exc


def close_demo_position_for_profit(*, client_id, client_secret, access_token,
                                   account_id, target_position_id, target_volume,
                                   keep_position_id=None, expected_stop_loss=None,
                                   expected_take_profit=None, timeout=20.0):
    """Close one selected DEMO position and verify the other position's protection."""
    if MODE != "DEMO" or LIVE_TRADING_ENABLED or os.getenv("LIVE_TRADING_ENABLED", "false").lower() == "true":
        raise DemoExecutionError("Profit exits are DEMO-only; live trading must remain disabled.")
    if os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() != "true":
        raise DemoExecutionError("Autonomous DEMO execution is disabled.")
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (account_id, target_position_id, target_volume)):
        raise DemoExecutionError("Profit-exit position identifiers or volume are invalid.")
    if keep_position_id is not None and (
        isinstance(keep_position_id, bool) or not isinstance(keep_position_id, int)
        or keep_position_id <= 0 or target_position_id == keep_position_id
    ):
        raise DemoExecutionError("Retained position identifier is invalid.")
    authorised = discover_authorized_accounts(
        client_id=client_id, client_secret=client_secret,
        access_token=access_token, timeout=timeout,
    )
    select_demo_account(authorised.get("accounts", []), account_id)
    account_auth = build_demo_account_auth_request(
        authorised.get("accounts", []), account_id, access_token,
    )
    request = build_demo_close_position_request(
        account_id=account_id, position_id=target_position_id, volume=target_volume,
    )
    reactor = _get_reactor()
    result = Future()

    def start():
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthRes, ProtoOAAccountAuthRes, ProtoOAErrorRes,
            ProtoOAExecutionEvent, ProtoOAReconcileRes,
        )
        client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        _configure_response_timeout(client, timeout)
        stage = {"value": "application_auth"}
        sent = {"value": False}

        def finish(payload):
            if result.done():
                return
            try:
                client.stopService()
            except Exception:
                pass
            result.set_result(payload)

        def reconcile():
            stage["value"] = "reconcile"
            client.send(build_demo_reconcile_request(account_id)).addErrback(
                lambda _failure: finish({"status": "UNKNOWN", "orders_submitted": sent["value"],
                                         "requires_manual_intervention": True, "retry_allowed": False})
            )

        def on_connected(_client):
            client.send(build_application_auth_request(client_id, client_secret)).addErrback(
                lambda _failure: finish({"status": "NOT_SENT", "orders_submitted": False, "retry_allowed": False})
            )

        def on_message(_client, message):
            try:
                if message.payloadType == ProtoOAErrorRes().payloadType:
                    finish({"status": "UNKNOWN" if sent["value"] else "NOT_SENT",
                            "orders_submitted": sent["value"],
                            "requires_manual_intervention": sent["value"], "retry_allowed": False})
                    return
                if stage["value"] == "application_auth" and message.payloadType == ProtoOAApplicationAuthRes().payloadType:
                    stage["value"] = "account_auth"
                    client.send(account_auth).addErrback(
                        lambda _failure: finish({"status": "NOT_SENT", "orders_submitted": False, "retry_allowed": False})
                    )
                    return
                if stage["value"] == "account_auth" and message.payloadType == ProtoOAAccountAuthRes().payloadType:
                    auth = Protobuf.extract(message)
                    if int(auth.ctidTraderAccountId) != account_id:
                        finish({"status": "NOT_SENT", "orders_submitted": False, "retry_allowed": False})
                        return
                    sent["value"] = True
                    stage["value"] = "closing"
                    client.send(request).addErrback(
                        lambda _failure: finish({"status": "UNKNOWN", "orders_submitted": True,
                                                 "requires_manual_intervention": True, "retry_allowed": False})
                    )
                    return
                if message.payloadType == ProtoOAExecutionEvent().payloadType and stage["value"] == "closing":
                    event = Protobuf.extract(message)
                    if (int(event.ctidTraderAccountId) == account_id
                            and event.HasField("position")
                            and int(event.position.positionId) == target_position_id):
                        reconcile()
                    return
                if message.payloadType == ProtoOAReconcileRes().payloadType and stage["value"] == "reconcile":
                    state = Protobuf.extract(message)
                    if int(state.ctidTraderAccountId) != account_id:
                        finish({"status": "UNKNOWN", "orders_submitted": True,
                                "requires_manual_intervention": True, "retry_allowed": False})
                        return
                    open_rows = [p for p in state.position if int(p.positionStatus) == 1]
                    target_open = any(int(p.positionId) == target_position_id for p in open_rows)
                    keep_rows = [p for p in open_rows if keep_position_id is not None and int(p.positionId) == keep_position_id]
                    if not target_open and keep_position_id is None:
                        # Other account positions may be manual or owned by another
                        # system. Confirm only that this engine's target is closed.
                        finish({"status": "RISK_EXIT_CONFIRMED", "orders_submitted": True,
                                "closed_position_id": target_position_id,
                                "remaining_open_positions": len(open_rows), "retry_allowed": False})
                        return
                    if not target_open and keep_position_id is not None and len(keep_rows) == 1:
                        retained = keep_rows[0]
                        sl = float(retained.stopLoss) if retained.HasField("stopLoss") else None
                        tp = float(retained.takeProfit) if retained.HasField("takeProfit") else None
                        if sl == expected_stop_loss and tp == expected_take_profit:
                            finish({"status": "PROFIT_EXIT_CONFIRMED", "orders_submitted": True,
                                    "closed_position_id": target_position_id,
                                    "retained_position_id": keep_position_id,
                                    "retained_stop_loss": sl, "retained_take_profit": tp,
                                    "retry_allowed": False})
                            return
                    finish({"status": "UNKNOWN", "orders_submitted": True,
                            "requires_manual_intervention": True, "retry_allowed": False})
            except Exception:
                finish({"status": "UNKNOWN" if sent["value"] else "NOT_SENT",
                        "orders_submitted": sent["value"],
                        "requires_manual_intervention": sent["value"], "retry_allowed": False})

        client.setConnectedCallback(on_connected)
        client.setMessageReceivedCallback(on_message)
        client.startService()
        reactor.callLater(max(timeout, 45.0), finish, {
            "status": "UNKNOWN" if sent["value"] else "NOT_SENT",
            "orders_submitted": sent["value"],
            "requires_manual_intervention": sent["value"], "retry_allowed": False,
        })

    reactor.callFromThread(start)
    try:
        return result.result(timeout=max(timeout + 5, 50))
    except FutureTimeout as exc:
        raise DemoExecutionError("Profit-exit result is unknown; reconcile positions manually before retrying.") from exc
