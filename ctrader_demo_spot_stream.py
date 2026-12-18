"""Persistent, read-only cTrader DEMO spot stream feeding the M1 shadow pipeline.

The caller supplies an access-token provider and a previously verified DEMO
account list. This module never submits orders and has no execution dependency.
"""
from __future__ import annotations

import logging
import time

from ctrader_accounts import _configure_response_timeout, _get_reactor
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_session import (
    build_application_auth_request,
    build_demo_account_auth_request,
    build_symbols_list_request,
    build_symbols_by_id_request,
    build_subscribe_spots_request,
)
from ctrader_spot_prices import _has_field, _normalise_symbol_name, _price_from_relative
from ctrader_stream_supervisor import CTraderStreamSupervisor
from config import EXECUTION_SYMBOLS

logger = logging.getLogger(__name__)


class CTraderDemoSpotStream:
    """Keep a cTrader DEMO spot subscription alive and shadow-evaluate M1 closes.

    token_provider is called for every new connection, allowing the host service
    to refresh and persist rotated OAuth credentials before reconnecting.
    """

    def __init__(self, *, client_id, client_secret, account_id, accounts,
                 token_provider, pipeline, symbols=None, on_decision=None,
                 reactor=None, clock=None, retry_base_seconds=2,
                 retry_max_seconds=60):
        if not all((client_id, client_secret, account_id, token_provider, pipeline)):
            raise CTraderAuthError("DEMO stream credentials, account, token provider and pipeline are required.")
        self.client_id = client_id
        self.client_secret = client_secret
        self.account_id = int(account_id)
        self.accounts = list(accounts or [])
        select_demo_account(self.accounts, self.account_id)
        self.symbols = tuple(symbols or EXECUTION_SYMBOLS)
        if not self.symbols or len(set(self.symbols)) != len(self.symbols):
            raise CTraderAuthError("Stream symbols must be a non-empty unique list.")
        if any(symbol not in EXECUTION_SYMBOLS for symbol in self.symbols):
            raise CTraderAuthError("Only configured major FX pairs may enter the DEMO shadow stream.")
        self.token_provider = token_provider
        self.pipeline = pipeline
        self.on_decision = on_decision
        self.reactor = reactor or _get_reactor()
        self.clock = clock or time.time
        self.supervisor = CTraderStreamSupervisor(
            pipeline, base_retry_seconds=retry_base_seconds,
            max_retry_seconds=retry_max_seconds,
        )
        self.client = None
        self._generation = None
        self._metadata = {}
        self._symbol_ids = {}
        self._stopped = False
        self._heartbeat_call = None

    def start(self):
        """Start asynchronously; returns the first connection generation."""
        if self._stopped:
            raise CTraderAuthError("A stopped stream instance cannot be restarted.")
        generation = self.supervisor.start()
        if generation is not None:
            self.reactor.callFromThread(self._connect, generation)
        return generation

    def stop(self):
        """Stop the current socket and invalidate callbacks from its generation."""
        self._stopped = True
        self.supervisor.stop()
        self.reactor.callFromThread(self._stop_client)

    def status(self):
        return {**self.supervisor.snapshot(), "symbols": list(self.symbols),
                "mode": "DEMO", "read_only": True}

    def _stop_client(self):
        if self._heartbeat_call is not None and self._heartbeat_call.active():
            self._heartbeat_call.cancel()
        self._heartbeat_call = None
        client, self.client = self.client, None
        if client is not None:
            try:
                client.stopService()
            except Exception:
                logger.exception("Error stopping cTrader DEMO spot stream")

    def _connect(self, generation):
        if self._stopped or generation != self.supervisor.generation:
            return
        try:
            from ctrader_open_api import Client, Protobuf, TcpProtocol
            from ctrader_open_api.endpoints import EndPoints
            from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoHeartbeatEvent
            from ctrader_open_api.messages.OpenApiMessages_pb2 import (
                ProtoOAApplicationAuthRes, ProtoOAAccountAuthRes,
                ProtoOASymbolsListRes, ProtoOASymbolByIdRes,
                ProtoOASubscribeSpotsRes, ProtoOASpotEvent, ProtoOAErrorRes,
            )
            token = self.token_provider()
            if not token:
                raise CTraderAuthError("DEMO access token provider returned no token.")
            account_request = build_demo_account_auth_request(
                self.accounts, self.account_id, token
            )
            client = Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
            self.client = client
            _configure_response_timeout(client, 30)
            stage = {"name": "application_auth"}

            def fail(reason):
                logger.warning("cTrader DEMO stream generation %s failed at %s: %s",
                               generation, stage["name"], reason)
                delay = self.supervisor.disconnected(generation, reason)
                self._stop_client()
                if delay is not None and not self._stopped:
                    self.reactor.callLater(delay, self._retry, generation)

            def send(request, label):
                stage["name"] = label
                deferred = client.send(request)
                deferred.addErrback(lambda failure: fail(failure))
                return deferred

            def schedule_heartbeat():
                if self._stopped or generation != self.supervisor.generation:
                    return
                if stage["name"] != "streaming":
                    return
                heartbeat = client.send(ProtoHeartbeatEvent())
                heartbeat.addErrback(lambda failure: fail("heartbeat failed"))
                self._heartbeat_call = self.reactor.callLater(8, schedule_heartbeat)

            def on_connected(_client):
                if not self.supervisor.connected(generation):
                    return
                send(build_application_auth_request(self.client_id, self.client_secret),
                     "application_auth")

            def on_disconnected(_client, reason=None):
                if generation != self.supervisor.generation or self._stopped:
                    return
                fail(reason or "socket disconnected")

            def on_message(_client, message):
                if self._stopped or generation != self.supervisor.generation:
                    return
                try:
                    payload = message.payloadType
                    if payload == ProtoOAErrorRes().payloadType:
                        error = Protobuf.extract(message)
                        fail("broker error " + str(getattr(error, "errorCode", "unknown")))
                        return
                    if stage["name"] == "application_auth" and payload == ProtoOAApplicationAuthRes().payloadType:
                        self.supervisor.authenticated(generation)
                        send(account_request, "account_auth")
                        return
                    if stage["name"] == "account_auth" and payload == ProtoOAAccountAuthRes().payloadType:
                        account_response = Protobuf.extract(message)
                        if int(getattr(account_response, "ctidTraderAccountId", 0)) != self.account_id:
                            fail("account authentication response ID mismatch")
                            return
                        send(build_symbols_list_request(self.account_id), "symbols")
                        return
                    if stage["name"] == "symbols" and payload == ProtoOASymbolsListRes().payloadType:
                        response = Protobuf.extract(message)
                        wanted = set(self.symbols)
                        for item in response.symbol:
                            name = str(getattr(item, "symbolName", "") or "")
                            symbol_id = int(getattr(item, "symbolId", 0) or 0)
                            pair = _normalise_symbol_name(name)
                            if pair in wanted and symbol_id > 0:
                                self._symbol_ids[pair] = symbol_id
                        if set(self._symbol_ids) != wanted:
                            fail("broker symbol catalogue is missing configured major pairs")
                            return
                        ids = [self._symbol_ids[pair] for pair in self.symbols]
                        send(build_symbols_by_id_request(self.account_id, ids), "metadata")
                        return
                    if stage["name"] == "metadata" and payload == ProtoOASymbolByIdRes().payloadType:
                        response = Protobuf.extract(message)
                        requested = set(self._symbol_ids.values())
                        for item in response.symbol:
                            symbol_id = int(getattr(item, "symbolId", 0) or 0)
                            digits = int(getattr(item, "digits", -1))
                            if symbol_id in requested and 0 <= digits <= 10:
                                self._metadata[symbol_id] = digits
                        if set(self._metadata) != requested:
                            fail("broker symbol precision metadata incomplete")
                            return
                        self.supervisor.authenticated(generation) if self.supervisor.state == "CONNECTING" else None
                        stage["name"] = "subscribe_ack"
                        send(build_subscribe_spots_request(
                            self.account_id, [self._symbol_ids[p] for p in self.symbols]
                        ), "subscribe_ack")
                        return
                    if stage["name"] == "subscribe_ack" and payload == ProtoOASubscribeSpotsRes().payloadType:
                        response = Protobuf.extract(message)
                        if int(getattr(response, "ctidTraderAccountId", 0)) != self.account_id:
                            fail("subscription acknowledgement account mismatch")
                            return
                        if not self.supervisor.subscribed(generation):
                            fail("subscription acknowledgement arrived in invalid state")
                            return
                        stage["name"] = "streaming"
                        self._heartbeat_call = self.reactor.callLater(8, schedule_heartbeat)
                        logger.info("cTrader DEMO M1 shadow stream active for %s", self.symbols)
                        return
                    if payload == ProtoOASpotEvent().payloadType and stage["name"] == "streaming":
                        event = Protobuf.extract(message)
                        if int(getattr(event, "ctidTraderAccountId", 0)) != self.account_id:
                            return
                        symbol_id = int(getattr(event, "symbolId", 0) or 0)
                        pair = next((p for p, sid in self._symbol_ids.items() if sid == symbol_id), None)
                        if pair is None or symbol_id not in self._metadata:
                            return
                        if not _has_field(event, "timestamp"):
                            return
                        stamp_ms = int(event.timestamp)
                        if stamp_ms <= 0:
                            return
                        digits = self._metadata[symbol_id]
                        bid = _price_from_relative(event.bid, digits) if _has_field(event, "bid") else None
                        ask = _price_from_relative(event.ask, digits) if _has_field(event, "ask") else None
                        pip_size = 0.01 if pair.endswith("JPY") else 0.0001
                        decision = self.pipeline.process_tick(
                            pair, timestamp_ms=stamp_ms, bid=bid, ask=ask,
                            pip_size=pip_size, now_timestamp=float(self.clock()),
                        )
                        if decision is not None and self.on_decision is not None:
                            self.on_decision(decision)
                except Exception as exc:
                    logger.exception("Unexpected cTrader DEMO stream message")
                    fail(type(exc).__name__)

            client.setConnectedCallback(on_connected)
            client.setDisconnectedCallback(on_disconnected)
            client.setMessageReceivedCallback(on_message)
            client.startService()
        except Exception as exc:
            fail = self.supervisor.disconnected(generation, type(exc).__name__)
            if fail is not None and not self._stopped:
                self.reactor.callLater(fail, self._retry, generation)

    def _retry(self, previous_generation):
        if self._stopped or self.supervisor.state != "BACKOFF":
            return
        generation = self.supervisor.retry()
        if generation is not None:
            self._metadata.clear()
            self._symbol_ids.clear()
            self._connect(generation)
