"""Single-candle DEMO execution handoff with persistent idempotency.

This module is called only by the dedicated worker. It rebuilds fresh broker
state for every completed candle and delegates final checks/submission to the
existing protected DEMO execution module.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os

from candle_candidate_engine import build_demo_candle_candidate
from ctrader_account_state import fetch_demo_account_state
from ctrader_contract_data import fetch_demo_symbol_contract
from ctrader_conversion_quotes import fetch_demo_conversion_quotes
from ctrader_daily_loss import fetch_demo_daily_history, summarise_daily_loss
from ctrader_spot_prices import fetch_demo_spot_prices
from demo_execution import (
    execute_reserved_demo_market_order, _preflight, DemoExecutionError,
    DemoExecutionNotSentError,
)
from order_ledger import (
    order_fingerprint, reserve_order_intent, transition_order_intent,
    has_unresolved_order_intent_for_symbol,
)

logger = logging.getLogger("candle-demo-execution")


class CandleExecutionPipelineError(RuntimeError):
    """Raised when a single-candle DEMO execution cannot be safely prepared."""


def _common_credentials(token):
    return {
        "client_id": os.environ["CTRADER_CLIENT_ID"],
        "client_secret": os.environ["CTRADER_CLIENT_SECRET"],
        "access_token": token,
    }


def execute_completed_candle(*, decision, account_id, token_provider, db_connect):
    """Serialize account-level entry checks and submit at most one protected DEMO order."""
    if not isinstance(decision, dict) or decision.get("signal") not in {"BUY", "SELL"}:
        return {"status": "SKIPPED", "reason": "not_an_entry_signal", "orders_submitted": False}
    # Session-level PostgreSQL lock serializes M1 entries across overlapping
    # minute scans and Render request threads for this one broker account.
    with db_connect() as lock_conn:
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (int(account_id),))
        try:
            return _execute_locked_candle(
                decision=decision, account_id=account_id,
                token_provider=token_provider, db_connect=db_connect,
            )
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (int(account_id),))


def _execute_locked_candle(*, decision, account_id, token_provider, db_connect):
    """Build fresh broker state, reserve an intent, then submit once; ambiguity is never retried."""
    candle = decision.get("_completed_candle")
    atr = decision.get("_atr")
    symbol = str(decision.get("symbol") or "").upper()
    if not isinstance(candle, dict) or atr is None or not symbol:
        raise CandleExecutionPipelineError("Completed candle, ATR or symbol context is missing.")
    # An ambiguous order blocks retries for that pair only. Other pairs may
    # proceed through the normal account-wide position/pending-order risk gates.
    with db_connect() as conn:
        if has_unresolved_order_intent_for_symbol(
            conn, account_id=account_id, symbol=symbol,
        ):
            return {
                "status": "BLOCKED_UNRESOLVED_SYMBOL_INTENT",
                "symbol": symbol, "orders_submitted": False,
                "reason": "A prior broker submission for this symbol still requires reconciliation.",
            }

    token = token_provider()
    common = _common_credentials(token)
    before = fetch_demo_account_state(**common, account_id=account_id)
    if before.get("mode") != "DEMO" or before.get("account_id") != account_id:
        raise CandleExecutionPipelineError("Selected account is not verified DEMO.")
    if before.get("balance_version") is None:
        raise CandleExecutionPipelineError("Broker balance version is missing.")

    now = datetime.now(timezone.utc)
    utc_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    from_ms, to_ms = int(utc_start.timestamp() * 1000), int(now.timestamp() * 1000)
    daily_history = fetch_demo_daily_history(
        **common, account_id=account_id,
        from_timestamp=from_ms, to_timestamp=to_ms,
    )
    after = fetch_demo_account_state(**common, account_id=account_id)
    if (
        after.get("balance_version") != before.get("balance_version")
        or after.get("balance") != before.get("balance")
        or after.get("mode") != "DEMO"
        or after.get("account_id") != account_id
    ):
        raise CandleExecutionPipelineError("Account changed during daily-risk reconciliation; candidate discarded.")
    daily = summarise_daily_loss(
        account_id=account_id,
        deals_response=daily_history["deals"],
        cashflow_response=daily_history["cashflows"],
        current_balance=after["balance"],
        current_equity=after["equity"],
        net_unrealized_pnl=after["net_unrealized_pnl"],
        money_digits=after["money_digits"],
        bonus_balances={
            "manager_bonus": after["manager_bonus"],
            "ib_bonus": after["ib_bonus"],
            "non_withdrawable_bonus": after["non_withdrawable_bonus"],
        },
        from_timestamp=from_ms, to_timestamp=to_ms,
    )
    verified_account = {
        **after, **daily,
        "token_trade_permission_confirmed": daily_history.get("trade_permission_confirmed"),
        "token_permission_scope": daily_history.get("permission_scope"),
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
    }

    contract = fetch_demo_symbol_contract(
        **common, account_id=account_id, symbol=symbol,
    )
    spot = fetch_demo_spot_prices(
        **common, account_id=account_id, symbols=(symbol,),
    )
    conversion = fetch_demo_conversion_quotes(
        **common, account_id=account_id,
        source_asset_id=contract["contract"]["quote_asset_id"],
        deposit_asset_id=verified_account["deposit_asset_id"],
    )
    candidate = build_demo_candle_candidate(
        symbol=symbol, candle=candle, atr=atr,
        quote_snapshot=spot, contract_response=contract,
        conversion_snapshot=conversion, account_state=verified_account,
        now_timestamp=datetime.now(timezone.utc).timestamp(),
    )
    if not candidate.get("candidate"):
        return {"status": "NO_CANDIDATE", "signal": "WAIT", "orders_submitted": False}

    relative_stop = int(round(abs(candidate["entry_price"] - candidate["stop_loss"]) * 100000))
    relative_target = int(round(abs(candidate["take_profit"] - candidate["entry_price"]) * 100000))
    if relative_stop <= 0 or relative_target <= 0:
        raise CandleExecutionPipelineError("Broker-relative protection distances are invalid.")
    fingerprint = order_fingerprint(
        account_id=account_id, symbol_id=int(candidate["symbol_id"]),
        side=candidate["side"], volume=int(candidate["volume_protocol_units"]),
        relative_stop_loss=relative_stop,
        relative_take_profit=relative_target,
        client_order_id=candidate["client_order_id"],
    )

    with db_connect() as conn:
        reserved = reserve_order_intent(
            conn, account_id=account_id, signal_key=candidate["signal_key"],
            client_order_id=candidate["client_order_id"],
            request_fingerprint=fingerprint,
        )
    if not reserved["created"]:
        return {
            "status": "DUPLICATE_OR_ALREADY_PROCESSED",
            "intent_state": reserved["state"],
            "orders_submitted": (
                None if reserved["state"] in {"SENT", "UNKNOWN"}
                else reserved["state"] in {"FILLED_UNVERIFIED", "PROTECTED"}
            ),
        }

    try:
        _preflight(
            candidate=candidate, account_state=verified_account, account_id=account_id,
        )
    except DemoExecutionError as exc:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="ABORTED",
                details={"preflight_rejected": str(exc)[:240], "orders_submitted": False},
            )
        return {"status": "PREFLIGHT_REJECTED", "orders_submitted": False, "reason": str(exc)}

    with db_connect() as conn:
        transition_order_intent(
            conn, account_id=account_id,
            client_order_id=candidate["client_order_id"],
            target_state="SENT",
            details={"strategy_version": candidate["strategy_version"],
                     "symbol": symbol, "candle_timestamp": candidate["candle_timestamp"]},
        )
    try:
        result = execute_reserved_demo_market_order(
            **common, account_id=account_id, candidate=candidate,
            account_state=verified_account, intent_state="SENT",
        )
    except DemoExecutionNotSentError as exc:
        # The broker request was never transmitted. Mark this as a proven
        # pre-send abort so a later fresh quote/candidate may safely retry.
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="ABORTED",
                details={"reason": str(exc)[:240], "orders_submitted": False,
                         "submission_state": "NOT_SENT", "retry_allowed": True},
            )
        logger.info("CANDLE_EXECUTION symbol=%s status=NOT_SENT reason=%s",
                    symbol, str(exc)[:160])
        return {"status": "NOT_SENT", "symbol": symbol, "orders_submitted": False,
                "retry_allowed": True, "reason": str(exc)[:240]}
    except Exception as exc:
        # Once the actual broker send may have happened, ambiguity is preserved.
        # have accepted the request before the transport failed. Never retry.
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="UNKNOWN",
                details={"reason": str(exc)[:240], "retry_allowed": False,
                         "submission_state": "UNKNOWN"},
            )
        raise

    status = result.get("status")
    if status == "FILLED_AND_PROTECTED" and result.get("protection_verified") is True:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="FILLED_UNVERIFIED", details=result,
            )
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="PROTECTED", details=result,
            )
    elif status == "REJECTED":
        target = "REJECTED"
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state=target, details=result,
            )
    elif status == "NOT_SENT" and result.get("orders_submitted") is False:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="ABORTED", details=result,
            )
    else:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="UNKNOWN", details={**result, "retry_allowed": False},
            )
    logger.info(
        "CANDLE_EXECUTION symbol=%s side=%s status=%s submitted=%s",
        symbol, candidate["side"], status, result.get("orders_submitted"),
    )
    return result
