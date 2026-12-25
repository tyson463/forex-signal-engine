import pytest

from order_ledger import (
    OrderLedgerError, can_send_order, make_client_order_id,
    make_signal_key, order_fingerprint, transition_allowed,
    count_unresolved_order_intents, can_rearm_aborted_intent,
    has_unresolved_order_intent_for_symbol,
)


def test_signal_key_and_client_order_id_are_deterministic():
    key = make_signal_key(
        account_id=99, symbol="EURUSD", side="BUY",
        strategy_version="mtf-0.1",
        h4_timestamp=100, h1_timestamp=200, m15_timestamp=300,
    )
    first = make_client_order_id(account_id=99, signal_key=key)
    second = make_client_order_id(account_id=99, signal_key=key)
    assert first == second
    assert len(first) <= 50
    assert first.startswith("FSE-")


def test_order_fingerprint_changes_when_risk_or_volume_changes():
    base = dict(
        account_id=99, symbol_id=1, side="BUY", volume=1000,
        relative_stop_loss=500, relative_take_profit=1000,
        client_order_id="FSE-test",
    )
    original = order_fingerprint(**base)
    assert original == order_fingerprint(**base)
    assert original != order_fingerprint(**{**base, "volume": 2000})


def test_order_state_machine_never_retries_after_send_or_unknown():
    assert can_send_order("PREPARED")
    assert not can_send_order("SENT")
    assert not can_send_order("ACCEPTED")
    assert not can_send_order("UNKNOWN")
    assert transition_allowed("PREPARED", "SENT")
    assert transition_allowed("SENT", "ACCEPTED")
    assert transition_allowed("SENT", "ABORTED")
    assert transition_allowed("ACCEPTED", "FILLED_UNVERIFIED")
    assert transition_allowed("FILLED_UNVERIFIED", "PROTECTED")
    assert not transition_allowed("UNKNOWN", "SENT")
    assert transition_allowed("UNKNOWN", "FILLED_UNVERIFIED")
    assert transition_allowed("UNKNOWN", "REJECTED")
    assert transition_allowed("FILLED_UNVERIFIED", "CLOSED")
    assert transition_allowed("PARTIAL", "PROTECTED")
    assert not transition_allowed("PROTECTED", "SENT")
    assert not transition_allowed("REJECTED", "SENT")


def test_only_confirmed_not_sent_aborts_can_be_rearmed():
    assert can_rearm_aborted_intent("ABORTED", {"orders_submitted": False})
    assert not can_rearm_aborted_intent("ABORTED", {"orders_submitted": True})
    assert not can_rearm_aborted_intent("ABORTED", {})
    assert not can_rearm_aborted_intent("UNKNOWN", {"orders_submitted": False})


def test_unresolved_intent_is_scoped_to_its_symbol():
    class Cursor:
        def fetchone(self):
            return (True,)
    class Connection:
        def execute(self, sql, params):
            assert "split_part(signal_key, '|', 2)" in sql
            assert params == (99, "EURUSD", "EURUSD")
            return Cursor()
    assert has_unresolved_order_intent_for_symbol(Connection(), account_id=99, symbol="EURUSD")


def test_signal_identity_rejects_missing_values():
    with pytest.raises(OrderLedgerError):
        make_signal_key(
            account_id=99, symbol="EURUSD", side="BUY",
            strategy_version="mtf-0.1",
            h4_timestamp=100, h1_timestamp=None, m15_timestamp=300,
        )
    with pytest.raises(OrderLedgerError):
        make_client_order_id(account_id=0, signal_key="key")



def test_unresolved_order_intents_are_counted_as_entry_blockers():
    class Cursor:
        def fetchone(self):
            return (1,)

    class Connection:
        def execute(self, sql):
            assert "state IN ('SENT', 'ACCEPTED', 'FILLED_UNVERIFIED', 'PARTIAL', 'UNKNOWN')" in sql
            return Cursor()

    assert count_unresolved_order_intents(Connection()) == 1


def test_no_unresolved_order_intents_returns_zero():
    class Cursor:
        def fetchone(self):
            return (0,)

    class Connection:
        def execute(self, sql):
            return Cursor()

    assert count_unresolved_order_intents(Connection()) == 0



def test_unknown_reconciliation_persists_broker_ids_without_changing_state():
    from order_ledger import merge_order_intent_reconciliation

    class Cursor:
        rowcount = 1

    class Connection:
        def execute(self, query, params):
            self.query = query
            self.params = params
            return Cursor()

    conn = Connection()
    merge_order_intent_reconciliation(
        conn, account_id=99, client_order_id="FSE-test",
        details={"order_id": 1234, "position_id": 5678,
                 "orders_submitted": True, "protection_verified": False},
    )
    assert "order_id = COALESCE(%s, order_id)" in conn.query
    assert "position_id = COALESCE(%s, position_id)" in conn.query
    assert conn.params[0:2] == (1234, 5678)
    assert conn.params[3:] == (99, "FSE-test")
    assert '"orders_submitted": true' in conn.params[2]



class TransitionCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class TransitionConnection:
    def __init__(self, state="PREPARED"):
        self.state = state
        self.update_params = None
        self.event_params = None

    def execute(self, sql, params):
        normalized = sql.lstrip().upper()
        if normalized.startswith("SELECT STATE"):
            return TransitionCursor((self.state,))
        if normalized.startswith("UPDATE DEMO_ORDER_INTENTS"):
            self.update_params = params
            return TransitionCursor((456,))
        if normalized.startswith("INSERT INTO DEMO_ORDER_DECISION_EVENTS"):
            self.event_params = params
            return TransitionCursor(None)
        raise AssertionError(f"Unexpected SQL in transition test: {sql[:80]}")


def test_aborted_intent_persists_stable_stale_quote_reason_and_stage():
    import json
    from order_ledger import transition_order_intent

    conn = TransitionConnection()
    transition_order_intent(
        conn, account_id=7, client_order_id="FSE-test",
        target_state="ABORTED",
        details={
            "reason": "Fresh executable bid or ask is stale.",
            "orders_submitted": False,
        },
    )
    payload = json.loads(conn.update_params[3])
    assert payload["reason_code"] == "STALE_EXECUTABLE_QUOTE"
    assert payload["rejection_stage"] == "quote_validation"
    assert payload["reason"] == "Fresh executable bid or ask is stale."
    assert conn.event_params[0:7] == (
        7, 456, "FSE-test", "PREPARED", "ABORTED",
        "STALE_EXECUTABLE_QUOTE", "quote_validation",
    )
    assert '"orders_submitted": false' in conn.event_params[7]


def test_rejected_intent_with_missing_reason_is_explicitly_unclassified():
    import json
    from order_ledger import transition_order_intent

    conn = TransitionConnection(state="SENT")
    transition_order_intent(
        conn, account_id=7, client_order_id="FSE-test",
        target_state="REJECTED", details={"orders_submitted": True},
    )
    payload = json.loads(conn.update_params[3])
    assert payload["reason_code"] == "REASON_MISSING"
    assert payload["rejection_stage"] == "broker_or_execution_response"


def test_explicit_rejection_code_and_stage_are_preserved():
    import json
    from order_ledger import transition_order_intent

    conn = TransitionConnection()
    transition_order_intent(
        conn, account_id=7, client_order_id="FSE-test",
        target_state="ABORTED",
        details={
            "reason": "custom diagnostic",
            "reason_code": "CUSTOM_GATE",
            "rejection_stage": "custom_stage",
            "orders_submitted": False,
        },
    )
    payload = json.loads(conn.update_params[3])
    assert payload["reason_code"] == "CUSTOM_GATE"
    assert payload["rejection_stage"] == "custom_stage"


def test_successful_close_does_not_receive_rejection_diagnostics():
    import json
    from order_ledger import transition_order_intent

    conn = TransitionConnection(state="PROTECTED")
    transition_order_intent(
        conn, account_id=7, client_order_id="FSE-test",
        target_state="CLOSED", details={"realized_pnl_account_currency": 2.0},
    )
    payload = json.loads(conn.update_params[3])
    assert "reason_code" not in payload
    assert "rejection_stage" not in payload


def test_preintent_event_is_idempotent_and_never_marks_execution(monkeypatch):
    import json
    import order_ledger

    calls = []
    class Connection:
        def execute(self, sql, params):
            calls.append((sql, params))
            return TransitionCursor(None)

    monkeypatch.setattr(order_ledger, "ensure_order_ledger", lambda conn: None)
    result = order_ledger.record_preintent_decision_event(
        Connection(), account_id=77, symbol="eurusd",
        status="BLOCKED_INSUFFICIENT_MARGIN",
        reason="Insufficient free margin.",
        reason_code="INSUFFICIENT_FREE_MARGIN",
        rejection_stage="broker_margin_preflight",
        dedupe_key="same-decision",
        details={"strategy_version": "alpha-v1", "side": "BUY"},
    )
    assert result["event_recorded"] is True
    sql, params = calls[0]
    assert "ON CONFLICT (dedupe_key)" in sql
    assert params[0:5] == (
        77, "same-decision", "INSUFFICIENT_FREE_MARGIN",
        "broker_margin_preflight",
        json.dumps({
            "strategy_version": "alpha-v1", "side": "BUY",
            "symbol": "EURUSD", "status": "BLOCKED_INSUFFICIENT_MARGIN",
            "reason": "Insufficient free margin.",
            "orders_submitted": False, "live_trading_enabled": False,
        }),
    )


def test_order_event_schema_uses_valid_dollar_quoted_append_only_guard():
    from order_ledger import ensure_order_ledger

    class Connection:
        def __init__(self):
            self.statements = []
        def execute(self, sql):
            self.statements.append(sql)
            return TransitionCursor(None)

    conn = Connection()
    ensure_order_ledger(conn)
    joined = "\\n".join(conn.statements)
    assert "AS $event_guard$" in joined
    assert "$event_guard$" in joined
    assert "DO $event_trigger$" in joined
    assert "$event_trigger$" in joined
    assert "BEFORE UPDATE OR DELETE" in joined
    assert "demo_order_decision_events_dedupe_idx" in joined
