import pytest

from ctrader_request_dispatcher import (
    CTraderRequestDispatcher,
    CTraderSessionError,
)


class Deferred:
    def __init__(self):
        self.errback = None

    def addErrback(self, callback):
        self.errback = callback


class Message:
    def __init__(self, payload_type, client_msg_id=None):
        self.payloadType = payload_type
        self.clientMsgId = client_msg_id


class Response:
    def __init__(self, account_id):
        self.ctidTraderAccountId = account_id


def test_dispatcher_serializes_requests_and_routes_spot_events():
    sent, events = [], []
    dispatcher = CTraderRequestDispatcher(
        send=lambda request: sent.append(request) or Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
        on_spot_event=events.append,
    )
    first = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    second = dispatcher.submit("two", expected_payload_type=11, account_id=123)
    assert sent == ["one"]
    assert dispatcher.pending_count == 2

    assert dispatcher.handle_message(Message(77), lambda _: "tick")
    assert events == ["tick"]
    assert sent == ["one"]

    assert dispatcher.handle_message(Message(10), lambda _: Response(123))
    assert first.result().ctidTraderAccountId == 123
    assert sent == ["one", "two"]
    assert dispatcher.handle_message(Message(11), lambda _: Response(123))
    assert second.result().ctidTraderAccountId == 123
    assert dispatcher.pending_count == 0


def test_dispatcher_poisoned_on_wrong_account_response_to_prevent_late_response_misrouting():
    sent = []
    dispatcher = CTraderRequestDispatcher(
        send=lambda request: sent.append(request) or Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    first = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    second = dispatcher.submit("two", expected_payload_type=11, account_id=123)
    assert dispatcher.handle_message(Message(10), lambda _: Response(456))
    with pytest.raises(CTraderSessionError, match="account"):
        first.result()
    with pytest.raises(CTraderSessionError, match="account"):
        second.result()
    assert dispatcher.closed is True
    assert sent == ["one"]
    # The genuine response for request one must not be mistaken for request two.
    assert dispatcher.handle_message(Message(10), lambda _: Response(123)) is False


def test_dispatcher_handles_broker_error_and_transport_failure():
    deferreds = []
    dispatcher = CTraderRequestDispatcher(
        send=lambda request: deferreds.append(Deferred()) or deferreds[-1],
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    first = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    second = dispatcher.submit("two", expected_payload_type=11, account_id=123)
    dispatcher.handle_message(Message(99), lambda _: object())
    with pytest.raises(CTraderSessionError, match="rejected"):
        first.result()
    deferreds[-1].errback(RuntimeError("socket down"))
    with pytest.raises(CTraderSessionError, match="transport"):
        second.result()


def test_dispatcher_closes_pending_and_rejects_new_requests():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    pending = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    dispatcher.close()
    with pytest.raises(CTraderSessionError, match="closed"):
        pending.result()
    rejected = dispatcher.submit("two", expected_payload_type=11, account_id=123)
    with pytest.raises(CTraderSessionError, match="closed"):
        rejected.result()


def test_dispatcher_rejects_invalid_account():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    with pytest.raises(ValueError):
        dispatcher.submit("one", expected_payload_type=10, account_id=0)


def test_dispatcher_allows_handshake_response_without_account_id():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    future = dispatcher.submit(
        "application-auth",
        expected_payload_type=10,
        validate_response=lambda response: getattr(response, "accepted", False),
    )

    class AuthResponse:
        accepted = True

    assert dispatcher.handle_message(Message(10), lambda _: AuthResponse())
    assert future.result().accepted is True


def test_dispatcher_rejects_account_list_when_validator_fails():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    future = dispatcher.submit(
        "account-list",
        expected_payload_type=10,
        validate_response=lambda response: any(
            account.ctidTraderAccountId == 123 and account.isLive is False
            for account in response.accounts
        ),
    )

    class Account:
        ctidTraderAccountId = 456
        isLive = False

    class AccountList:
        accounts = [Account()]

    assert dispatcher.handle_message(Message(10), lambda _: AccountList())
    with pytest.raises(CTraderSessionError, match="validation"):
        future.result()


def test_dispatcher_rejects_invalid_optional_account_id():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    with pytest.raises(ValueError):
        dispatcher.submit("bad", expected_payload_type=10, account_id=0)


def test_dispatcher_timeout_poison_session_to_prevent_late_response_misrouting():
    now = [100.0]
    sent = []
    dispatcher = CTraderRequestDispatcher(
        send=lambda request: sent.append(request) or Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
        monotonic=lambda: now[0],
    )
    first = dispatcher.submit("one", expected_payload_type=10, account_id=123, timeout=2)
    queued = dispatcher.submit("two", expected_payload_type=11, account_id=123, timeout=5)
    now[0] = 103.0
    dispatcher.expire()
    with pytest.raises(CTraderSessionError, match="reconnect"):
        first.result()
    with pytest.raises(CTraderSessionError, match="reconnect"):
        queued.result()
    assert dispatcher.closed is True
    assert sent == ["one"]
    # A delayed response from request one is not allowed to complete request two.
    assert dispatcher.handle_message(Message(10), lambda _: Response(123)) is False


def test_dispatcher_poisoned_when_spot_consumer_raises():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
        on_spot_event=lambda _event: (_ for _ in ()).throw(RuntimeError("consumer failed")),
    )
    pending = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    assert dispatcher.handle_message(Message(77), lambda _: "tick") is True
    assert dispatcher.closed is True
    with pytest.raises(CTraderSessionError, match="consumer failed"):
        pending.result()


def test_dispatcher_requires_validator_to_return_exact_true():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    future = dispatcher.submit(
        "application-auth",
        expected_payload_type=10,
        validate_response=lambda _response: None,
    )
    assert dispatcher.handle_message(Message(10), lambda _: object()) is True
    with pytest.raises(CTraderSessionError, match="validation"):
        future.result()


def test_dispatcher_poisoned_when_response_cannot_be_decoded():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    future = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    assert dispatcher.handle_message(Message(10), lambda _message: (_ for _ in ()).throw(ValueError("bad protobuf"))) is True
    assert dispatcher.closed is True
    with pytest.raises(CTraderSessionError, match="could not be decoded"):
        future.result()


def test_dispatcher_rejects_broker_error_for_wrong_account():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    future = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    assert dispatcher.handle_message(Message(99), lambda _: Response(456)) is True
    assert dispatcher.closed is True
    with pytest.raises(CTraderSessionError, match="error account"):
        future.result()


def test_dispatcher_rejects_boolean_account_id_even_when_integer_value_matches():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    future = dispatcher.submit("one", expected_payload_type=10, account_id=1)
    assert dispatcher.handle_message(Message(10), lambda _: Response(True)) is True
    assert dispatcher.closed is True
    with pytest.raises(CTraderSessionError, match="account"):
        future.result()



def test_dispatcher_aborts_all_requests_when_send_raises_synchronously():
    sent = []

    def send(request):
        sent.append(request)
        raise OSError("socket write failed")

    dispatcher = CTraderRequestDispatcher(
        send=send,
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    first = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    second = dispatcher.submit("two", expected_payload_type=11, account_id=123)

    assert dispatcher.closed is True
    assert sent == ["one"]
    assert dispatcher.pending_count == 0
    with pytest.raises(CTraderSessionError, match="transport"):
        first.result()
    with pytest.raises(CTraderSessionError, match="closed"):
        second.result()


def test_dispatcher_close_fails_inflight_and_queued_requests():
    sent = []
    dispatcher = CTraderRequestDispatcher(
        send=lambda request: sent.append(request) or Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    first = dispatcher.submit("one", expected_payload_type=10, account_id=123)
    second = dispatcher.submit("two", expected_payload_type=11, account_id=123)

    dispatcher.close("application shutdown")

    assert dispatcher.closed is True
    assert dispatcher.pending_count == 0
    assert sent == ["one"]
    with pytest.raises(CTraderSessionError, match="shutdown"):
        first.result()
    with pytest.raises(CTraderSessionError, match="shutdown"):
        second.result()



def test_dispatcher_routes_request_specific_order_error_without_misrouting_fifo():
    sent = []
    dispatcher = CTraderRequestDispatcher(
        send=lambda request: sent.append(request) or Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    first = dispatcher.submit(
        "market-order",
        expected_payload_type=10,
        account_id=123,
        error_payload_types={55},
    )
    second = dispatcher.submit(
        "account-read",
        expected_payload_type=11,
        account_id=123,
    )

    class OrderError:
        ctidTraderAccountId = 123
        errorCode = "ORDER_REJECTED"
        description = "broker rejected the requested order"

    assert dispatcher.handle_message(Message(55), lambda _message: OrderError())
    with pytest.raises(CTraderSessionError, match="ORDER_REJECTED"):
        first.result()
    with pytest.raises(CTraderSessionError, match="reconciliation"):
        second.result()
    assert sent == ["market-order"]
    assert dispatcher.closed is True
    assert dispatcher.handle_message(Message(11), lambda _message: Response(123)) is False


def test_dispatcher_poisoned_when_request_specific_order_error_has_wrong_account():
    dispatcher = CTraderRequestDispatcher(
        send=lambda _request: Deferred(),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    pending = dispatcher.submit(
        "market-order",
        expected_payload_type=10,
        account_id=123,
        error_payload_types={55},
    )

    class WrongAccountOrderError:
        ctidTraderAccountId = 456
        errorCode = "ORDER_REJECTED"

    assert dispatcher.handle_message(Message(55), lambda _message: WrongAccountOrderError())
    with pytest.raises(CTraderSessionError, match="account"):
        pending.result()
    assert dispatcher.closed is True



def test_dispatcher_matches_sdk_client_message_ids_and_ignores_unrelated_response():
    sent = {}
    dispatcher = CTraderRequestDispatcher(
        send_with_id=lambda request, message_id: (
            sent.__setitem__(request, message_id) or Deferred()
        ),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    pending = dispatcher.submit(
        "trendbars", expected_payload_type=10, account_id=123
    )
    message_id = sent["trendbars"]
    assert message_id.startswith("fse-")

    assert dispatcher.handle_message(
        Message(10, client_msg_id="unrelated-message-id"),
        lambda _message: Response(123),
    ) is False
    assert pending.done() is False
    assert dispatcher.pending_count == 1

    assert dispatcher.handle_message(
        Message(10, client_msg_id=message_id),
        lambda _message: Response(123),
    ) is True
    assert pending.result().ctidTraderAccountId == 123


def test_dispatcher_requires_client_message_id_for_correlated_production_responses():
    sent = {}
    dispatcher = CTraderRequestDispatcher(
        send_with_id=lambda request, message_id: (
            sent.__setitem__(request, message_id) or Deferred()
        ),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    pending = dispatcher.submit("account", expected_payload_type=10, account_id=123)
    assert dispatcher.handle_message(
        Message(10),
        lambda _message: Response(123),
    ) is False
    assert pending.done() is False
    assert dispatcher.handle_message(
        Message(10, client_msg_id=sent["account"]),
        lambda _message: Response(123),
    ) is True
    assert pending.result().ctidTraderAccountId == 123



def test_dispatcher_treats_empty_protobuf_client_msg_id_as_uncorrelated_order_error():
    sent = {}
    dispatcher = CTraderRequestDispatcher(
        send_with_id=lambda request, message_id: (
            sent.__setitem__(request, message_id) or Deferred()
        ),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    pending = dispatcher.submit(
        "market-order",
        expected_payload_type=10,
        account_id=123,
        error_payload_types={55},
    )

    class OrderError:
        ctidTraderAccountId = 123
        errorCode = "ORDER_REJECTED"

    assert dispatcher.handle_message(
        Message(55, client_msg_id=""),
        lambda _message: OrderError(),
    ) is True
    with pytest.raises(CTraderSessionError, match="reconciliation"):
        pending.result()
    assert dispatcher.closed is True



def test_dispatcher_poisoned_when_correlated_response_has_wrong_payload_type():
    sent = {}
    dispatcher = CTraderRequestDispatcher(
        send_with_id=lambda request, message_id: (
            sent.__setitem__(request, message_id) or Deferred()
        ),
        error_payload_type=99,
        spot_event_payload_type=77,
    )
    pending = dispatcher.submit("account", expected_payload_type=10, account_id=123)
    assert dispatcher.handle_message(
        Message(11, client_msg_id=sent["account"]),
        lambda _message: Response(123),
    ) is True
    with pytest.raises(CTraderSessionError, match="payload type"):
        pending.result()
    assert dispatcher.closed is True
