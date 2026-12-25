"""Persistent idempotency ledger for DEMO order execution."""
from __future__ import annotations

import hashlib
import json


class OrderLedgerError(ValueError):
    """Raised when an order intent is duplicated or its state is unsafe."""


_ALLOWED = {
    "PREPARED": {"SENT", "ABORTED"},
    "SENT": {"ACCEPTED", "FILLED_UNVERIFIED", "REJECTED", "PARTIAL", "UNKNOWN", "ABORTED"},
    "ACCEPTED": {"FILLED_UNVERIFIED", "REJECTED", "PARTIAL", "UNKNOWN"},
    "FILLED_UNVERIFIED": {"PROTECTED", "CLOSED", "UNKNOWN"},
    "PARTIAL": {"PROTECTED", "CLOSED", "UNKNOWN"},
    "PROTECTED": {"CLOSED", "UNKNOWN"},
    # UNKNOWN can move only to a broker-evidenced state. It can never be resent.
    "UNKNOWN": {"ACCEPTED", "FILLED_UNVERIFIED", "PARTIAL", "REJECTED", "CLOSED"},
    "REJECTED": set(),
    "ABORTED": set(),
    "CLOSED": set(),
}


def make_signal_key(*, account_id, symbol, side, strategy_version, h4_timestamp, h1_timestamp, m15_timestamp):
    values = (account_id, symbol, side, strategy_version, h4_timestamp, h1_timestamp, m15_timestamp)
    if any(value is None or str(value).strip() == "" for value in values):
        raise OrderLedgerError("A complete signal identity is required for idempotency.")
    return "|".join(str(value) for value in values)


def make_client_order_id(*, account_id, signal_key):
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise OrderLedgerError("A positive DEMO account ID is required.")
    if not isinstance(signal_key, str) or not signal_key:
        raise OrderLedgerError("A signal key is required.")
    digest = hashlib.sha256(f"{account_id}:{signal_key}".encode("utf-8")).hexdigest()
    return "FSE-" + digest[:44]


def order_fingerprint(*, account_id, symbol_id, side, volume, relative_stop_loss,
                      relative_take_profit, client_order_id):
    payload = {
        "account_id": account_id, "symbol_id": symbol_id, "side": side,
        "volume": volume, "relative_stop_loss": relative_stop_loss,
        "relative_take_profit": relative_take_profit,
        "client_order_id": client_order_id,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def transition_allowed(current, target):
    return target in _ALLOWED.get(current, set())


def can_rearm_aborted_intent(state, details):
    """Only a confirmed pre-send abort may be retried."""
    return state == "ABORTED" and isinstance(details, dict) and details.get("orders_submitted") is False


def has_unresolved_order_intent_for_symbol(conn, *, account_id, symbol):
    """Keep an ambiguous broker submission isolated to its own symbol."""
    row = conn.execute("""
        SELECT EXISTS (
            SELECT 1 FROM demo_order_intents
            WHERE account_id = %s
              AND state IN ('SENT', 'ACCEPTED', 'FILLED_UNVERIFIED', 'PARTIAL', 'UNKNOWN')
              AND (
                  UPPER(COALESCE(result_json->>'symbol', '')) = UPPER(%s)
                  OR UPPER(split_part(signal_key, '|', 2)) = UPPER(%s)
              )
        )
    """, (account_id, symbol, symbol)).fetchone()
    return bool(row[0]) if row else False


def can_send_order(state):
    """A network send is permitted only before the first send attempt."""
    return state == "PREPARED"


def ensure_order_ledger(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS demo_order_decision_events (
            event_id BIGSERIAL PRIMARY KEY,
            account_id BIGINT NOT NULL,
            intent_id BIGINT,
            client_order_id VARCHAR(50),
            event_type TEXT NOT NULL,
            dedupe_key TEXT,
            previous_state TEXT,
            target_state TEXT,
            reason_code TEXT,
            rejection_stage TEXT,
            event_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            event_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    conn.execute("""
        ALTER TABLE demo_order_decision_events
        ADD COLUMN IF NOT EXISTS dedupe_key TEXT
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS demo_order_decision_events_dedupe_idx
        ON demo_order_decision_events (dedupe_key)
        WHERE dedupe_key IS NOT NULL
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS demo_order_decision_events_account_time_idx
        ON demo_order_decision_events (account_id, event_at DESC)
    """)
    conn.execute("""
        CREATE OR REPLACE FUNCTION reject_demo_order_decision_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $event_guard$
        BEGIN
            RAISE EXCEPTION 'demo_order_decision_events is append-only';
        END;
        $event_guard$
    """)
    conn.execute("""
        DO $event_trigger$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_trigger
                WHERE tgname = 'demo_order_decision_events_no_mutation'
                  AND NOT tgisinternal
            ) THEN
                CREATE TRIGGER demo_order_decision_events_no_mutation
                BEFORE UPDATE OR DELETE ON demo_order_decision_events
                FOR EACH ROW EXECUTE FUNCTION reject_demo_order_decision_event_mutation();
            END IF;
        END;
        $event_trigger$
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS demo_order_intents (
            id BIGSERIAL PRIMARY KEY,
            account_id BIGINT NOT NULL,
            signal_key TEXT NOT NULL,
            client_order_id VARCHAR(50) NOT NULL,
            request_fingerprint CHAR(64) NOT NULL,
            state TEXT NOT NULL CHECK (state IN (
                'PREPARED','SENT','ACCEPTED','FILLED_UNVERIFIED',
                'PROTECTED','PARTIAL','REJECTED','UNKNOWN','ABORTED','CLOSED'
            )),
            order_id BIGINT,
            position_id BIGINT,
            result_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (account_id, signal_key),
            UNIQUE (account_id, client_order_id)
        )
    """)


def reserve_order_intent(conn, *, account_id, signal_key, client_order_id, request_fingerprint):
    """Persist PREPARED before network I/O; never silently reuse a changed signal."""
    ensure_order_ledger(conn)
    inserted = conn.execute("""
        INSERT INTO demo_order_intents
            (account_id, signal_key, client_order_id, request_fingerprint, state)
        VALUES (%s, %s, %s, %s, 'PREPARED')
        ON CONFLICT (account_id, signal_key) DO NOTHING
        RETURNING state, request_fingerprint, client_order_id
    """, (account_id, signal_key, client_order_id, request_fingerprint)).fetchone()
    if inserted:
        return {"created": True, "state": "PREPARED", "client_order_id": client_order_id}
    existing = conn.execute("""
        SELECT state, request_fingerprint, client_order_id, result_json
        FROM demo_order_intents
        WHERE account_id = %s AND signal_key = %s
        FOR UPDATE
    """, (account_id, signal_key)).fetchone()
    if not existing:
        raise OrderLedgerError("Order intent reservation could not be reconciled.")
    state, fingerprint, existing_client_id, result_json = existing
    if fingerprint != request_fingerprint or existing_client_id != client_order_id:
        raise OrderLedgerError("Signal key already exists with a different order request.")
    # Never re-arm SENT/UNKNOWN. Retry only when the previous attempt explicitly
    # recorded orders_submitted=false, proving no broker request was sent.
    if can_rearm_aborted_intent(state, result_json):
        conn.execute("""
            UPDATE demo_order_intents
            SET state = 'PREPARED',
                result_json = result_json || jsonb_build_object(
                    'safe_retry_count', COALESCE((result_json->>'safe_retry_count')::int, 0) + 1,
                    'last_safe_retry_at', NOW()
                ),
                updated_at = NOW()
            WHERE account_id = %s AND signal_key = %s AND state = 'ABORTED'
              AND result_json->>'orders_submitted' = 'false'
        """, (account_id, signal_key))
        return {"created": True, "state": "PREPARED", "client_order_id": existing_client_id, "rearmed": True}
    return {"created": False, "state": state, "client_order_id": existing_client_id}


def _with_rejection_diagnostics(target_state, details):
    """Attach stable, searchable reason/stage fields to every rejected or aborted intent."""
    payload = dict(details or {})
    if target_state not in {"REJECTED", "ABORTED"}:
        return payload

    reason = (
        payload.get("reason")
        or payload.get("preflight_rejected")
        or payload.get("protection_failure_reason")
        or payload.get("error")
    )
    text = str(reason or "").strip().lower()
    if not payload.get("reason_code"):
        if not text:
            code = "REASON_MISSING"
        elif "stale" in text or ("fresh executable" in text and "quote" in text):
            code = "STALE_EXECUTABLE_QUOTE"
        elif "conversion" in text and "quote" in text and "timeout" in text:
            code = "CONVERSION_QUOTE_TIMEOUT"
        elif "re-pric" in text or "repric" in text or "price moved" in text:
            code = "PRICE_REPRICING_LIMIT"
        elif "margin" in text:
            code = "MARGIN_VALIDATION_FAILED"
        elif "stop_loss" in text or "take_profit" in text or "protection" in text:
            code = "PROTECTION_VALIDATION_FAILED"
        elif target_state == "REJECTED":
            code = "BROKER_OR_EXECUTION_REJECTED"
        else:
            code = "ABORTED_REASON_UNCLASSIFIED"
        payload["reason_code"] = code

    if not payload.get("rejection_stage"):
        code = payload["reason_code"]
        if code == "STALE_EXECUTABLE_QUOTE":
            stage = "quote_validation"
        elif code == "CONVERSION_QUOTE_TIMEOUT":
            stage = "conversion_quote"
        elif code == "PRICE_REPRICING_LIMIT":
            stage = "price_revalidation"
        elif code == "MARGIN_VALIDATION_FAILED":
            stage = "margin_validation"
        elif code == "PROTECTION_VALIDATION_FAILED":
            stage = "broker_protection"
        elif target_state == "REJECTED":
            stage = "broker_or_execution_response"
        elif payload.get("orders_submitted") is False:
            stage = "pre_submission"
        else:
            stage = "submission_or_reconciliation"
        payload["rejection_stage"] = stage

    if reason and not payload.get("reason"):
        payload["reason"] = str(reason)[:240]
    return payload


def record_preintent_decision_event(
    conn, *, account_id, symbol, status, reason, reason_code,
    rejection_stage, dedupe_key, details=None,
):
    """Persist a blocked decision made before a broker order intent exists."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise OrderLedgerError("A verified positive DEMO account id is required.")
    if not all(isinstance(value, str) and value.strip() for value in (
        symbol, status, reason_code, rejection_stage, dedupe_key,
    )):
        raise OrderLedgerError("Pre-intent event identity and reason fields are required.")
    # Schema is provisioned once by application startup; do not run DDL on
    # every rejected market scan.
    payload = dict(details or {})
    payload.update({
        "symbol": symbol.upper(), "status": status,
        "reason": str(reason)[:500], "orders_submitted": False,
        "live_trading_enabled": False,
    })
    conn.execute("""
        INSERT INTO demo_order_decision_events (
            account_id, event_type, dedupe_key, reason_code,
            rejection_stage, event_json
        )
        VALUES (%s, 'PRE_INTENT_REJECTION', %s, %s, %s, %s::jsonb)
        ON CONFLICT (dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
    """, (
        account_id, dedupe_key, reason_code, rejection_stage,
        json.dumps(payload, allow_nan=False),
    ))
    return {"event_recorded": True, "event_type": "PRE_INTENT_REJECTION"}


def transition_order_intent(conn, *, account_id, client_order_id, target_state, details=None):
    """Apply a legal state transition under row lock; SENT/UNKNOWN are never resent."""
    row = conn.execute("""
        SELECT state FROM demo_order_intents
        WHERE account_id = %s AND client_order_id = %s
        FOR UPDATE
    """, (account_id, client_order_id)).fetchone()
    if not row:
        raise OrderLedgerError("Order intent does not exist.")
    current = row[0]
    if not transition_allowed(current, target_state):
        raise OrderLedgerError(f"Unsafe order state transition: {current} -> {target_state}.")
    persisted_details = _with_rejection_diagnostics(target_state, details)
    payload = json.dumps(persisted_details, sort_keys=True)
    updated = conn.execute("""
        UPDATE demo_order_intents
        SET state = %s,
            order_id = COALESCE(%s, order_id),
            position_id = COALESCE(%s, position_id),
            result_json = result_json || %s::jsonb,
            updated_at = NOW()
        WHERE account_id = %s AND client_order_id = %s
        RETURNING id
    """, (
        target_state,
        persisted_details.get("order_id"),
        persisted_details.get("position_id"),
        payload, account_id, client_order_id,
    )).fetchone()
    intent_id = updated[0] if updated else None
    conn.execute("""
        INSERT INTO demo_order_decision_events (
            account_id, intent_id, client_order_id, event_type,
            previous_state, target_state, reason_code, rejection_stage, event_json
        )
        VALUES (%s, %s, %s, 'INTENT_STATE_TRANSITION', %s, %s, %s, %s, %s::jsonb)
    """, (
        account_id, intent_id, client_order_id, current, target_state,
        persisted_details.get("reason_code"),
        persisted_details.get("rejection_stage"),
        payload,
    ))
    return {"previous_state": current, "state": target_state, "event_recorded": True}



def merge_order_intent_reconciliation(conn, *, account_id, client_order_id, details):
    """Persist broker evidence even when an UNKNOWN intent remains unresolved.

    The ledger state may correctly stay UNKNOWN while a protective close awaits
    deal-history proof. Broker order/position IDs must still be copied to their
    indexed columns so later reconciliation can correlate the same trade.
    """
    payload = json.dumps(details or {}, sort_keys=True)
    conn.execute("""
        UPDATE demo_order_intents
        SET order_id = COALESCE(%s, order_id),
            position_id = COALESCE(%s, position_id),
            result_json = result_json || %s::jsonb,
            updated_at = NOW()
        WHERE account_id = %s AND client_order_id = %s
    """, (
        (details or {}).get("order_id"),
        (details or {}).get("position_id"),
        payload, account_id, client_order_id,
    ))


def count_unresolved_order_intents(conn):
    """Count sends whose broker outcome still needs reconciliation.

    These states may represent an in-flight, partially filled, or ambiguous
    order. New entries must remain research-only until the broker outcome is
    reconciled; protected, rejected, aborted and closed intents are terminal.
    """
    row = conn.execute("""
        SELECT COUNT(*)
        FROM demo_order_intents
        WHERE state IN ('SENT', 'ACCEPTED', 'FILLED_UNVERIFIED', 'PARTIAL', 'UNKNOWN')
    """).fetchone()
    return int(row[0] or 0) if row else 0
