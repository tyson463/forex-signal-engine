"""Single-flight cTrader dispatcher with SDK client-message correlation.

Spot events are delivered immediately. Ordinary requests are serialized and
matched by clientMsgId plus expected payload type, preventing same-type or late
responses from being assigned to the wrong request. This module never creates
a client or submits orders.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import Future
import itertools
import threading
import time


class CTraderSessionError(RuntimeError):
    """A persistent cTrader session could not safely complete a request."""


class CTraderRequestDispatcher:
    """Multiplex spot events and correlate single-flight requests safely.

    Account-scoped responses verify the authenticated DEMO account. Handshake
    and account-list responses can additionally supply a schema validator.
    """

    def __init__(self, *, send=None, send_with_id=None, error_payload_type,
                 spot_event_payload_type, on_spot_event=None,
                 message_id_prefix="fse", monotonic=time.monotonic):
        if not callable(send) and not callable(send_with_id):
            raise ValueError("send or send_with_id callback is required")
        self._send = send
        self._send_with_id = send_with_id
        self._require_client_msg_id = callable(send_with_id)
        self._message_id_prefix = str(message_id_prefix)
        self._message_ids = itertools.count(1)
        self._error_type = error_payload_type
        self._spot_type = spot_event_payload_type
        self._on_spot_event = on_spot_event
        self._monotonic = monotonic
        self._lock = threading.RLock()
        self._queue = deque()
        self._pending = None
        self._closed = False

    @property
    def pending_count(self):
        with self._lock:
            return len(self._queue) + (1 if self._pending else 0)

    @property
    def closed(self):
        with self._lock:
            return self._closed

    def submit(self, request, *, expected_payload_type, account_id=None,
               validate_response=None, error_payload_types=(), timeout=15.0):
        if account_id is not None and (
            isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0
        ):
            raise ValueError("account_id must be a positive authenticated DEMO account ID")
        if expected_payload_type is None or timeout <= 0 or timeout > 120:
            raise ValueError("valid response type and timeout are required")
        if validate_response is not None and not callable(validate_response):
            raise ValueError("validate_response must be callable")
        if not isinstance(error_payload_types, (tuple, list, set, frozenset)):
            raise ValueError("error_payload_types must be a collection of payload type IDs")
        if any(isinstance(value, bool) or not isinstance(value, int) for value in error_payload_types):
            raise ValueError("error_payload_types must contain integer payload type IDs")
        future = Future()
        item = {
            "request": request,
            "client_msg_id": f"{self._message_id_prefix}-{next(self._message_ids)}",
            "expected": expected_payload_type,
            "account_id": account_id,
            "validate_response": validate_response,
            "error_payload_types": frozenset(error_payload_types),
            "deadline": self._monotonic() + float(timeout),
            "future": future,
        }
        with self._lock:
            if self._closed:
                future.set_exception(CTraderSessionError("cTrader session is closed"))
                return future
            self._queue.append(item)
            self._pump_locked()
        return future

    def _pump_locked(self):
        if self._closed or self._pending is not None or not self._queue:
            return
        item = self._queue.popleft()
        self._pending = item
        try:
            if self._send_with_id is not None:
                deferred = self._send_with_id(
                    item["request"], item["client_msg_id"]
                )
            else:
                deferred = self._send(item["request"])
            add_errback = getattr(deferred, "addErrback", None)
            if callable(add_errback):
                add_errback(lambda failure: self._send_failed(item, failure))
        except Exception as exc:
            self._abort_locked(
                "cTrader request transport failed: " + type(exc).__name__
            )

    def _send_failed(self, item, _failure):
        with self._lock:
            if self._pending is item:
                self._abort_locked("cTrader request transport failed")

    @staticmethod
    def _account_id(response):
        value = getattr(response, "ctidTraderAccountId", None)
        # Reject booleans and non-positive/malformed identifiers explicitly.
        # bool is an int subclass in Python, but never a valid broker account ID.
        if isinstance(value, bool):
            return None
        try:
            account_id = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return account_id if account_id > 0 else None

    def handle_message(self, message, extract):
        """Route a protobuf message; return True when this dispatcher consumed it."""
        payload_type = getattr(message, "payloadType", None)
        if payload_type == self._spot_type:
            if self._on_spot_event is not None:
                try:
                    self._on_spot_event(extract(message))
                except Exception:
                    # A failed tick consumer must not escape through Twisted's
                    # protocol callback and destabilize the shared connection.
                    # Poison the session so the caller reconnects rather than
                    # silently continuing with a potentially incomplete feed.
                    with self._lock:
                        self._abort_locked("cTrader spot-event consumer failed; session must reconnect")
            return True
        with self._lock:
            item = self._pending
            if item is None:
                return False
            message_id = getattr(message, "clientMsgId", None)
            if self._require_client_msg_id:
                if not message_id:
                    if payload_type == self._error_type or payload_type in item["error_payload_types"]:
                        self._abort_locked(
                            "uncorrelated cTrader error event; execution outcome requires reconciliation"
                        )
                        return True
                    return False
                if str(message_id) != item["client_msg_id"]:
                    return False
            if payload_type == self._error_type or payload_type in item["error_payload_types"]:
                try:
                    broker_error = extract(message)
                except Exception:
                    self._abort_locked("cTrader broker error response could not be decoded")
                    return True
                expected_account = item["account_id"]
                error_account = self._account_id(broker_error)
                if expected_account is not None and error_account is not None and error_account != expected_account:
                    self._abort_locked("cTrader broker error account did not match the authenticated DEMO account")
                    return True
                code = str(getattr(broker_error, "errorCode", "") or "UNKNOWN")[:80]
                description = str(getattr(broker_error, "description", "") or "")[:120]
                detail = f"cTrader rejected the pending DEMO request (code={code})"
                if description:
                    detail += f": {description}"
                if payload_type in item["error_payload_types"]:
                    # OrderErrorEvent is an account event, not a request-correlated
                    # response. Its orderId may be absent for a rejected new order.
                    # Never advance FIFO or permit a retry based on this event alone.
                    self._abort_locked(
                        detail + "; execution outcome requires broker reconciliation"
                    )
                else:
                    self._finish_locked(item, error=CTraderSessionError(detail))
                return True
            if payload_type != item["expected"]:
                if self._require_client_msg_id and message_id:
                    self._abort_locked(
                        "cTrader response payload type did not match the correlated request"
                    )
                    return True
                return False
            try:
                response = extract(message)
            except Exception:
                self._abort_locked("cTrader response could not be decoded")
                return True
            expected_account = item["account_id"]
            if expected_account is not None and self._account_id(response) != expected_account:
                # A same-type response for another account cannot safely be
                # treated as this request's completion. Its real response may
                # still arrive later, so advancing FIFO here could misroute it.
                self._abort_locked(
                    "cTrader response account did not match the authenticated DEMO account; session must reconnect"
                )
                return True
            validator = item["validate_response"]
            if validator is not None:
                try:
                    valid = validator(response)
                except Exception:
                    valid = False
                if valid is not True:
                    self._finish_locked(item, error=CTraderSessionError(
                        "cTrader response failed session validation"
                    ))
                    return True
            self._finish_locked(item, value=response)
            return True

    def expire(self):
        """Fail expired requests and advance the FIFO queue; call periodically."""
        now = self._monotonic()
        with self._lock:
            if self._pending is not None and now >= self._pending["deadline"]:
                # Responses have no dispatcher request ID. A late response
                # must not be mistaken for the next FIFO request.
                self._abort_locked("cTrader request timed out; session must reconnect")
                return
            while self._queue and now >= self._queue[0]["deadline"]:
                item = self._queue.popleft()
                if not item["future"].done():
                    item["future"].set_exception(CTraderSessionError(
                        "cTrader queued request timed out"
                    ))
            self._pump_locked()

    def close(self, reason="cTrader session closed"):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            items = list(self._queue)
            self._queue.clear()
            if self._pending is not None:
                items.append(self._pending)
                self._pending = None
            for item in items:
                if not item["future"].done():
                    item["future"].set_exception(CTraderSessionError(reason))

    def _abort_locked(self, reason):
        """Poison the dispatcher when transport ordering can no longer be trusted."""
        self._closed = True
        items = list(self._queue)
        self._queue.clear()
        if self._pending is not None:
            items.insert(0, self._pending)
            self._pending = None
        error = CTraderSessionError(reason)
        for item in items:
            future = item["future"]
            if not future.done():
                future.set_exception(error)

    def _finish_locked(self, item, *, value=None, error=None):
        if self._pending is not item:
            return
        self._pending = None
        future = item["future"]
        if not future.done():
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(value)
        self._pump_locked()
