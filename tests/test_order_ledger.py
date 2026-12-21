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
