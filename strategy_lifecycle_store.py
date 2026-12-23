"""Persistent, auditable strategy lifecycle proposals and explicit approvals.

This store is separate from order execution. A recorded research decision is
only a proposal; it cannot change DEMO eligibility until an explicit approval
is recorded through apply_approved_lifecycle_transition().
"""
from __future__ import annotations

import json
from uuid import UUID


def ensure_strategy_lifecycle_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_lifecycle_inventory (
            strategy_name TEXT NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY','SELL','BOTH')),
            market_regime TEXT NOT NULL,
            lifecycle_state TEXT NOT NULL
                CHECK (lifecycle_state IN ('RESEARCH_LAB','ACTIVE_DEMO','SPECIAL_CASE_LAB')),
            demo_eligible BOOLEAN NOT NULL DEFAULT FALSE,
            policy_version TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (strategy_name, symbol, side, market_regime),
            CHECK (demo_eligible = FALSE OR lifecycle_state = 'ACTIVE_DEMO')
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_lifecycle_events (
            id BIGSERIAL PRIMARY KEY,
            decision_id UUID NOT NULL,
            event_type TEXT NOT NULL CHECK (event_type IN ('DECISION','APPROVAL_APPLIED')),
            strategy_name TEXT NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('BUY','SELL','BOTH')),
            market_regime TEXT NOT NULL,
            from_state TEXT NOT NULL
                CHECK (from_state IN ('RESEARCH_LAB','ACTIVE_DEMO','SPECIAL_CASE_LAB')),
            proposed_state TEXT NOT NULL
                CHECK (proposed_state IN ('RESEARCH_LAB','ACTIVE_DEMO','SPECIAL_CASE_LAB')),
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            policy_version TEXT NOT NULL,
            evidence JSONB NOT NULL,
            approved_by TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    conn.execute("""
        CREATE OR REPLACE FUNCTION reject_strategy_lifecycle_event_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'strategy lifecycle events are append-only';
        END;
        $$
    """)
    conn.execute("""
        DROP TRIGGER IF EXISTS strategy_lifecycle_events_immutable
        ON strategy_lifecycle_events
    """)
    conn.execute("""
        CREATE TRIGGER strategy_lifecycle_events_immutable
        BEFORE UPDATE OR DELETE ON strategy_lifecycle_events
        FOR EACH ROW EXECUTE FUNCTION reject_strategy_lifecycle_event_mutation()
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS strategy_lifecycle_events_scope_idx
        ON strategy_lifecycle_events
            (strategy_name, symbol, side, market_regime, created_at DESC)
    """)


def record_lifecycle_decision(
    conn, *, strategy_name, symbol, side, market_regime, result, evidence,
    current_state, policy_version,
):
    """Append a proposal; never changes the inventory or execution eligibility."""
    from strategy_lifecycle import STATES

    if current_state not in STATES:
        raise ValueError("unknown current lifecycle state")
    if not isinstance(result, dict) or result.get("current_state") != current_state:
        raise ValueError("decision result does not match current lifecycle state")
    if result.get("research_only") is not True or result.get("execution_enabled") is not False:
        raise ValueError("lifecycle decision must remain research-only")
    if result.get("orders_submitted") is not False:
        raise ValueError("lifecycle decision cannot submit orders")
    proposed = result.get("proposed_state")
    if proposed not in STATES:
        raise ValueError("unknown proposed lifecycle state")
    if result.get("policy_version") != policy_version:
        raise ValueError("policy version mismatch")
    if not isinstance(evidence, dict):
        raise ValueError("evidence must be a mapping")

    decision_id = __import__("uuid").uuid4()
    conn.execute("""
        INSERT INTO strategy_lifecycle_inventory
            (strategy_name, symbol, side, market_regime, lifecycle_state,
             demo_eligible, policy_version)
        VALUES (%s,%s,%s,%s,%s,FALSE,%s)
        ON CONFLICT (strategy_name,symbol,side,market_regime) DO NOTHING
    """, (strategy_name, symbol.upper(), side, market_regime,
          current_state, policy_version))
    row = conn.execute("""
        SELECT lifecycle_state FROM strategy_lifecycle_inventory
        WHERE strategy_name=%s AND symbol=%s AND side=%s AND market_regime=%s
        FOR UPDATE
    """, (strategy_name, symbol.upper(), side, market_regime)).fetchone()
    if not row or row[0] != current_state:
        raise ValueError("inventory state changed; refresh evidence before recording decision")
    conn.execute("""
        INSERT INTO strategy_lifecycle_events
            (decision_id,event_type,strategy_name,symbol,side,market_regime,
             from_state,proposed_state,decision,reason,policy_version,evidence)
        VALUES (%s,'DECISION',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
    """, (decision_id, strategy_name, symbol.upper(), side, market_regime,
          current_state, proposed, str(result.get("decision", "HOLD")),
          str(result.get("reason", "UNSPECIFIED")), policy_version,
          json.dumps(evidence, allow_nan=False)))
    return str(decision_id)


def apply_approved_lifecycle_transition(
    conn, *, decision_id, approved_by, explicit_approval=False,
):
    """Apply one proposal only when the caller explicitly approves it."""
    if explicit_approval is not True:
        raise PermissionError("explicit approval is required")
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise ValueError("approved_by is required")
    decision_uuid = UUID(str(decision_id))
    row = conn.execute("""
        SELECT strategy_name,symbol,side,market_regime,from_state,proposed_state,
               policy_version,decision
        FROM strategy_lifecycle_events
        WHERE decision_id=%s AND event_type='DECISION'
        ORDER BY id DESC LIMIT 1
        FOR UPDATE
    """, (decision_uuid,)).fetchone()
    if not row:
        raise ValueError("lifecycle decision not found")
    name, symbol, side, regime, from_state, proposed, policy, decision = row
    if proposed == from_state or decision not in {
        "PROMOTION_ELIGIBLE", "DEMOTION_ELIGIBLE", "REQUALIFICATION_ELIGIBLE"
    }:
        raise ValueError("decision is not eligible for an inventory transition")
    current = conn.execute("""
        SELECT lifecycle_state FROM strategy_lifecycle_inventory
        WHERE strategy_name=%s AND symbol=%s AND side=%s AND market_regime=%s
        FOR UPDATE
    """, (name, symbol, side, regime)).fetchone()
    if not current or current[0] != from_state:
        raise ValueError("inventory state changed; approval rejected")
    conn.execute("""
        UPDATE strategy_lifecycle_inventory
        SET lifecycle_state=%s, demo_eligible=%s, policy_version=%s, updated_at=NOW()
        WHERE strategy_name=%s AND symbol=%s AND side=%s AND market_regime=%s
    """, (proposed, proposed == "ACTIVE_DEMO", policy, name, symbol, side, regime))
    conn.execute("""
        INSERT INTO strategy_lifecycle_events
            (decision_id,event_type,strategy_name,symbol,side,market_regime,
             from_state,proposed_state,decision,reason,policy_version,evidence,approved_by)
        SELECT decision_id,'APPROVAL_APPLIED',strategy_name,symbol,side,market_regime,
               from_state,proposed_state,'APPROVED','EXPLICIT_OPERATOR_APPROVAL',
               policy_version,evidence,%s
        FROM strategy_lifecycle_events
        WHERE decision_id=%s AND event_type='DECISION'
        ORDER BY id DESC LIMIT 1
    """, (approved_by.strip(), decision_uuid))
    return {"decision_id": str(decision_uuid), "state": proposed,
            "demo_eligible": proposed == "ACTIVE_DEMO"}


def list_strategy_lifecycle_inventory(conn):
    rows = conn.execute("""
        SELECT strategy_name,symbol,side,market_regime,lifecycle_state,
               demo_eligible,policy_version,updated_at
        FROM strategy_lifecycle_inventory
        ORDER BY lifecycle_state,strategy_name,symbol,side,market_regime
    """).fetchall()
    return [{
        "strategy": r[0], "symbol": r[1], "side": r[2], "market_regime": r[3],
        "state": r[4], "demo_eligible": bool(r[5]), "policy_version": r[6],
        "updated_at": r[7].isoformat() if hasattr(r[7], "isoformat") else str(r[7]),
    } for r in rows]


def list_strategy_lifecycle_events(conn, *, limit=100):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    rows = conn.execute("""
        SELECT decision_id,event_type,strategy_name,symbol,side,market_regime,
               from_state,proposed_state,decision,reason,policy_version,
               approved_by,created_at
        FROM strategy_lifecycle_events
        ORDER BY id DESC LIMIT %s
    """, (limit,)).fetchall()
    return [{
        "decision_id": str(r[0]), "event_type": r[1], "strategy": r[2],
        "symbol": r[3], "side": r[4], "market_regime": r[5],
        "from_state": r[6], "proposed_state": r[7], "decision": r[8],
        "reason": r[9], "policy_version": r[10], "approved_by": r[11],
        "created_at": r[12].isoformat() if hasattr(r[12], "isoformat") else str(r[12]),
    } for r in rows]
