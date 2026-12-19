"""Persistent, read-only cTrader DEMO M1 market-data session.

The official SDK ClientService owns TCP reconnects. This class re-authenticates
and re-subscribes on every connection generation, while the dispatcher routes
request responses and unsolicited spot events on the same socket. No orders are
created or submitted here.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import logging
from datetime import datetime, timezone
import threading
import time

from config import WATCH_SYMBOLS
from ctrader_accounts import _account_summary, _get_reactor
from ctrader_auth import CTraderAuthError, select_demo_account
from ctrader_connection_lock import (
    acquire_persistent_stream_lease,
    release_persistent_stream_lease,
)
from ctrader_intrabar_adapter import CTraderIntrabarAdapter
from ctrader_request_dispatcher import CTraderRequestDispatcher, CTraderSessionError
from ctrader_session import (
    build_account_list_request,
    build_application_auth_request,
    build_demo_account_auth_request,
    build_demo_position_unrealized_pnl_request,
    build_demo_reconcile_request,
    build_demo_trader_request,
    build_asset_list_request,
    build_conversion_symbols_request,
    build_daily_deals_request,
    build_daily_cashflow_request,
    build_subscribe_spots_request,
    build_symbols_by_id_request,
    build_symbols_list_request,
)
from m1_intrabar_stream import M1IntrabarStream
from ctrader_trendbars import build_trendbars_request, decode_trendbars
from ctrader_contracts import parse_symbol_contract

logger = logging.getLogger(__name__)


def _live_trading_is_disabled():
    import os
    value = os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower()
    return value in {"", "false", "0", "no", "off"}


def _normalise_symbol(value):
    return "".join(char for char in str(value).upper() if char.isalpha())


def _default_pip_size(symbol):
    return 0.01 if symbol.endswith("JPY") else 0.0001


class CTraderPersistentM1Session:
    """One exclusive, reconnecting DEMO stream feeding the research M1 engine."""

    def __init__(
        self, *, client_id, client_secret, access_token,
        on_candidate=None, access_token_provider=None, intent_verifier=None,
        selected_account_id=None, symbols=None,
        pip_sizes=None, client_factory=None, protobuf=None,
        request_types=None, reactor=None,
    ):
        if not all((client_id, client_secret)) or (access_token_provider is None and not access_token):
            raise CTraderAuthError("cTrader application credentials and access token are required.")
        if selected_account_id is not None and (
            isinstance(selected_account_id, bool)
            or not isinstance(selected_account_id, int)
            or selected_account_id <= 0
        ):
            raise CTraderAuthError("Selected DEMO account ID must be a positive integer.")
        selected = tuple(symbols or tuple(s for s in WATCH_SYMBOLS if s != "XAUUSD"))
        if not selected or len(set(selected)) != len(selected):
            raise ValueError("The persistent M1 symbol list must be non-empty and unique.")
        if any(symbol not in WATCH_SYMBOLS or symbol == "XAUUSD" for symbol in selected):
            raise ValueError("Only configured FX watchlist symbols may enter the M1 stream.")
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = access_token
        if access_token_provider is not None and not callable(access_token_provider):
            raise ValueError("access_token_provider must be callable")
        if intent_verifier is not None and not callable(intent_verifier):
            raise ValueError("intent_verifier must be callable")
        self.on_candidate = on_candidate
        self.access_token_provider = access_token_provider
        self.intent_verifier = intent_verifier
        self.selected_account_id = selected_account_id
        self.symbols = selected
        self.pip_sizes = dict(pip_sizes or {s: _default_pip_size(s) for s in selected})
        if set(self.pip_sizes) != set(selected):
            raise ValueError("Every selected symbol must have exactly one pip size.")
        self._client_factory = client_factory
        self._protobuf = protobuf
        self._request_types = request_types
        self._reactor = reactor
        self._client = None
        self._dispatcher = None
        self._adapter = None
        self._account_id = None
        self._permission_scope = None
        self._symbol_ids = {}
        self._light_symbols = {}
        self._full_symbols = {}
        self._available_symbol_count = 0
        self._metadata = {}
        self._stage = "stopped"
        self._state_lock = threading.RLock()
        self._lease = False
        self._stopping = False
        self._restart_pending = False
        self._generation = 0
        self._last_tick_at = None
        self._tick_count = 0
        self._candidate_count = 0
        self._candle_count = 0
        self._last_error = None
        self._candidate_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="m1-candidate-store"
        )
        self._token_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="ctrader-token-refresh"
        )

    def start(self):
        """Acquire exclusive cTrader ownership and start the SDK ClientService."""
        with self._state_lock:
            if self._stage not in {"stopped", "failed"}:
                return False
            if not acquire_persistent_stream_lease(timeout=0.0):
                self._last_error = "cTrader connection is busy with another workflow"
                return False
            self._lease = True
            self._stopping = False
            self._stage = "connecting"
        try:
            self._reactor = self._reactor or _get_reactor()
            self._reactor.callFromThread(self._create_and_start_client)
            return True
        except Exception as exc:
            self._fail(type(exc).__name__)
            return False

    def _load_sdk(self):
        if self._protobuf is not None and self._request_types is not None:
            return self._protobuf, self._request_types
        from ctrader_open_api import Client, Protobuf, TcpProtocol
        from ctrader_open_api.endpoints import EndPoints
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAAccountAuthRes,
            ProtoOAApplicationAuthRes,
            ProtoOAErrorRes,
            ProtoOAGetAccountListByAccessTokenRes,
            ProtoOASpotEvent,
            ProtoOASubscribeSpotsRes,
            ProtoOASymbolByIdRes,
            ProtoOASymbolsListRes,
            ProtoOAGetTrendbarsRes,
            ProtoOATraderRes,
            ProtoOAReconcileRes,
            ProtoOAGetPositionUnrealizedPnLRes,
            ProtoOAAssetListRes,
            ProtoOASymbolsForConversionRes,
            ProtoOADealListRes,
            ProtoOACashFlowHistoryListRes,
            ProtoOADealListRes,
            ProtoOACashFlowHistoryListRes,
        )
        self._client_factory = self._client_factory or (
            lambda: Client(EndPoints.PROTOBUF_DEMO_HOST, EndPoints.PROTOBUF_PORT, TcpProtocol)
        )
        types = {
            "application_auth": ProtoOAApplicationAuthRes,
            "account_list": ProtoOAGetAccountListByAccessTokenRes,
            "account_auth": ProtoOAAccountAuthRes,
            "symbols": ProtoOASymbolsListRes,
            "metadata": ProtoOASymbolByIdRes,
            "subscribe": ProtoOASubscribeSpotsRes,
            "trendbars": ProtoOAGetTrendbarsRes,
            "trader": ProtoOATraderRes,
            "reconcile": ProtoOAReconcileRes,
            "pnl": ProtoOAGetPositionUnrealizedPnLRes,
            "assets": ProtoOAAssetListRes,
            "conversion_chain": ProtoOASymbolsForConversionRes,
            "deals": ProtoOADealListRes,
            "cashflows": ProtoOACashFlowHistoryListRes,
            "deals": ProtoOADealListRes,
            "cashflows": ProtoOACashFlowHistoryListRes,
            "error": ProtoOAErrorRes,
            "order_error": ProtoOAOrderErrorEvent,
            "execution": ProtoOAExecutionEvent,
            "new_order": ProtoOANewOrderReq,
            "close_position": ProtoOAClosePositionReq,
            "cancel_order": ProtoOACancelOrderReq,
            "spot": ProtoOASpotEvent,
        }
        self._protobuf = Protobuf
        self._request_types = types
        return self._protobuf, self._request_types

    def _create_and_start_client(self):
        if self._stopping:
            return
        try:
            self._load_sdk()
            if self._client_factory is None:
                raise CTraderAuthError("cTrader client factory is unavailable.")
            self._client = self._client_factory()
            self._client.setConnectedCallback(self._on_connected)
            self._client.setDisconnectedCallback(self._on_disconnected)
            self._client.setMessageReceivedCallback(self._on_message)
            self._client.startService()
            logger.info("Persistent cTrader DEMO M1 client service started.")
        except Exception as exc:
            self._fail(type(exc).__name__)

    def _on_connected(self, client):
        if self._stopping:
            return
        self._generation += 1
        generation = self._generation
        self._stage = "refreshing_credentials"
        self._dispatcher = CTraderRequestDispatcher(
            send_with_id=lambda request, client_msg_id: client.send(
                request,
                clientMsgId=client_msg_id,
                responseTimeoutInSeconds=20,
            ),
            error_payload_type=self._request_types["error"]().payloadType,
            spot_event_payload_type=self._request_types["spot"]().payloadType,
            message_id_prefix=f"fse-{self._generation}",
            on_spot_event=self._handle_spot_event,
        )
        if self.access_token_provider is None:
            self._begin_application_auth(self.access_token, generation)
        else:
            future = self._token_executor.submit(self.access_token_provider)

            def refreshed(result):
                try:
                    token = result.result()
                    if not isinstance(token, str) or not token.strip():
                        raise CTraderAuthError("OAuth token provider returned an empty access token.")
                except Exception as exc:
                    self._reactor.callFromThread(
                        self._fail_generation, type(exc).__name__, generation
                    )
                    return
                self._reactor.callFromThread(
                    self._begin_application_auth, token, generation
                )

            future.add_done_callback(refreshed)
        logger.info("Persistent cTrader DEMO connection established; preparing application authentication.")

    def _begin_application_auth(self, access_token, generation):
        if (
            self._stopping
            or generation != self._generation
            or self._client is None
            or not getattr(self._client, "isConnected", False)
        ):
            return
        self.access_token = access_token
        self._stage = "application_auth"
        self._submit(
            build_application_auth_request(self.client_id, self.client_secret),
            "application_auth",
            continuation=self._on_application_auth,
            validator=lambda _response: True,
        )

    def _on_application_auth(self, _response):
        self._stage = "account_list"
        self._submit(
            build_account_list_request(self.access_token),
            "account_list",
            continuation=self._on_account_list,
            validator=lambda response: hasattr(response, "ctidTraderAccount"),
        )

    def _on_account_list(self, response):
        accounts = [_account_summary(item) for item in response.ctidTraderAccount]
        try:
            self._permission_scope = (
                int(response.permissionScope)
                if response.HasField("permissionScope") else None
            )
        except (AttributeError, ValueError, TypeError):
            self._permission_scope = None
        if self.selected_account_id is None:
            demo_ids = [
                item["ctidTraderAccountId"] for item in accounts
                if item.get("isLive") is False and item.get("classification_confirmed") is True
            ]
            if len(demo_ids) != 1:
                raise CTraderAuthError("Exactly one explicitly classified DEMO account is required.")
            self._account_id = demo_ids[0]
        else:
            self._account_id = select_demo_account(accounts, self.selected_account_id)
        select_demo_account(accounts, self._account_id)
        self._stage = "account_auth"
        self._submit(
            build_demo_account_auth_request(accounts, self._account_id, self.access_token),
            "account_auth",
            continuation=self._on_account_auth,
            account_id=self._account_id,
        )

    def _on_account_auth(self, _response):
        self._stage = "symbols"
        self._submit(
            build_symbols_list_request(self._account_id),
            "symbols",
            continuation=self._on_symbols,
            account_id=self._account_id,
        )

    def _on_symbols(self, response):
        self._available_symbol_count = len(response.symbol)
        wanted = set(self.symbols)
        found = {}
        light_symbols = {}
        for item in response.symbol:
            name = str(getattr(item, "symbolName", "") or "")
            symbol_id = getattr(item, "symbolId", None)
            key = _normalise_symbol(name)
            if key in wanted and symbol_id:
                found[key] = {"symbol_id": int(symbol_id), "symbol_name": name}
                light_symbols[key] = item
        missing = sorted(wanted - set(found))
        if missing:
            raise CTraderAuthError("Broker is missing configured M1 symbols: " + ",".join(missing))
        self._symbol_ids = found
        self._light_symbols = light_symbols
        self._stage = "metadata"
        ids = [found[symbol]["symbol_id"] for symbol in self.symbols]
        self._submit(
            build_symbols_by_id_request(self._account_id, ids),
            "metadata",
            continuation=self._on_metadata,
            account_id=self._account_id,
        )

    def _on_metadata(self, response):
        wanted_ids = {item["symbol_id"] for item in self._symbol_ids.values()}
        metadata = {}
        full_symbols = {}
        for item in response.symbol:
            symbol_id = int(getattr(item, "symbolId", 0) or 0)
            digits = getattr(item, "digits", None)
            if symbol_id in wanted_ids and isinstance(digits, int) and not isinstance(digits, bool) and 0 <= digits <= 10:
                metadata[symbol_id] = {"digits": digits}
                full_symbols[symbol_id] = item
        if set(metadata) != wanted_ids:
            raise CTraderAuthError("Broker returned incomplete price precision metadata for M1 symbols.")
        self._metadata = metadata
        self._full_symbols = full_symbols
        adapter_symbols = {
            symbol: {
                "symbol_id": self._symbol_ids[symbol]["symbol_id"],
                "digits": metadata[self._symbol_ids[symbol]["symbol_id"]]["digits"],
            }
            for symbol in self.symbols
        }
        stream = M1IntrabarStream(
            pip_sizes=self.pip_sizes,
            on_candle_close=self._record_candle,
        )
        self._adapter = CTraderIntrabarAdapter(
            account_id=self._account_id,
            symbols=adapter_symbols,
            stream=stream,
            on_candidate=self._record_candidate,
        )
        self._stage = "subscribing"
        ids = [self._symbol_ids[symbol]["symbol_id"] for symbol in self.symbols]
        self._submit(
            build_subscribe_spots_request(self._account_id, ids),
            "subscribe",
            continuation=self._on_subscribed,
            account_id=self._account_id,
            validator=lambda response: getattr(response, "ctidTraderAccountId", None) == self._account_id,
        )

    def _on_subscribed(self, _response):
        self._stage = "streaming"
        logger.info(
            "Persistent cTrader DEMO M1 spot stream subscribed; symbols=%d account_classification=DEMO",
            len(self.symbols),
        )

    def accounts_snapshot(self):
        """Return the single broker-confirmed DEMO account for protected reads."""
        if self._stage != "streaming" or self._account_id is None:
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        return {
            "mode": "DEMO",
            "accounts": [{
                "ctidTraderAccountId": self._account_id,
                "isLive": False,
                "classification_confirmed": True,
            }],
            "account_count": 1,
            "execution_enabled": False,
            "orders_submitted": False,
            "permission_scope": self._permission_scope,
            "trade_permission_confirmed": self._permission_scope == 1,
            "live_trading_enabled": False,
            "orders_submitted": False,
            "source": "persistent_demo_session",
        }

    def symbols_snapshot(self, *, account_id):
        """Return broker symbol IDs already discovered on the persistent socket."""
        if self._stage != "streaming" or self._account_id is None:
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        found = [
            {
                "symbol_id": self._symbol_ids[symbol]["symbol_id"],
                "symbol_name": self._symbol_ids[symbol]["symbol_name"],
            }
            for symbol in self.symbols
        ]
        found_names = {_normalise_symbol(item["symbol_name"]) for item in found}
        missing = [symbol for symbol in WATCH_SYMBOLS if symbol not in found_names]
        return {
            "mode": "DEMO",
            "account_id": self._account_id,
            "account_classification_confirmed": True,
            "read_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
            "market_prices_available": False,
            "source": "persistent_demo_session",
            "available_symbol_count": self._available_symbol_count,
            "major_pairs_found": found,
            "major_pairs_found_count": len(found),
            "major_pairs_missing": missing,
        }

    def spot_snapshot(self, *, account_id, symbols=None, max_quote_age_seconds=10.0):
        """Return the current read-only spot cache without opening another socket."""
        if self._stage != "streaming" or self._adapter is None:
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        selected = tuple(symbols or self.symbols)
        if not selected or any(symbol not in self.symbols for symbol in selected):
            raise CTraderAuthError("Spot snapshot symbols must be selected from the persistent DEMO watchlist.")
        if max_quote_age_seconds <= 0 or max_quote_age_seconds > 60:
            raise ValueError("max_quote_age_seconds must be between 0 and 60")
        now = time.time()
        snapshots = self._adapter.stream.snapshot()
        rows = []
        for symbol in selected:
            state = snapshots[symbol]
            bid, ask = state["bid"], state["ask"]
            bid_received, ask_received = state["bid_received_at"], state["ask_received_at"]
            bid_age = None if bid_received is None else max(0.0, now - bid_received)
            ask_age = None if ask_received is None else max(0.0, now - ask_received)
            bid_broker_age = None if state["bid_timestamp"] is None else now - state["bid_timestamp"]
            ask_broker_age = None if state["ask_timestamp"] is None else now - state["ask_timestamp"]
            fresh = (
                bid is not None and ask is not None and bid <= ask
                and bid_age is not None and ask_age is not None
                and bid_age <= max_quote_age_seconds and ask_age <= max_quote_age_seconds
            )
            symbol_id = self._symbol_ids[symbol]["symbol_id"]
            digits = self._metadata[symbol_id]["digits"]
            rows.append({
                "symbol": symbol,
                "symbol_id": symbol_id,
                "symbol_name": self._symbol_ids[symbol]["symbol_name"],
                "digits": digits,
                "bid": bid if fresh else None,
                "ask": ask if fresh else None,
                "spread": round(ask - bid, digits) if fresh else None,
                "event_timestamp": state["event_timestamp"],
                "bid_timestamp": state["bid_timestamp"],
                "ask_timestamp": state["ask_timestamp"],
                "bid_received_at": bid_received,
                "ask_received_at": ask_received,
                "bid_age_seconds": bid_age,
                "ask_age_seconds": ask_age,
                "bid_broker_age_seconds": bid_broker_age,
                "ask_broker_age_seconds": ask_broker_age,
                "status": "available" if fresh else "unavailable",
            })
        return {
            "mode": "DEMO",
            "account_id": self._account_id,
            "account_classification_confirmed": True,
            "read_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
            "source": "persistent_demo_session",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "market_prices_available": any(row["status"] == "available" for row in rows),
            "complete": all(row["status"] == "available" for row in rows),
            "prices": rows,
        }

    def intrabar_candle_snapshot(self, *, symbol):
        """Return the current developing M1 candle from the live stream cache."""
        if self._stage != "streaming" or self._adapter is None:
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if symbol not in self.symbols:
            raise CTraderAuthError("M1 candle symbol is not in the configured watchlist.")
        snapshot = self._adapter.stream.snapshot()[symbol]
        candle = snapshot.get("candle")
        if not isinstance(candle, dict) or candle.get("complete") is not False:
            raise CTraderSessionError("No developing M1 candle is available for this symbol.")
        return {"symbol": symbol, **dict(candle)}

    def contract_snapshot(self, *, account_id, symbol):
        """Return validated broker contract metadata already loaded on this socket."""
        from ctrader_auth import CTraderAuthError
        from ctrader_contracts import ContractMetadataError

        if self._stage != "streaming":
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        selected = _normalise_symbol(symbol)
        if selected not in self._symbol_ids:
            raise CTraderAuthError("Contract symbol is outside the persistent DEMO watchlist.")
        symbol_id = self._symbol_ids[selected]["symbol_id"]
        light = self._light_symbols.get(selected)
        full = self._full_symbols.get(symbol_id)
        if light is None or full is None:
            raise ContractMetadataError("Complete broker contract metadata is unavailable.")
        contract = parse_symbol_contract(
            light, full, expected_symbol_id=symbol_id
        )
        return {
            "mode": "DEMO",
            "account_id": self._account_id,
            "account_classification_confirmed": True,
            "read_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
            "contract": contract,
            "source": "persistent_demo_session",
        }

    def conversion_quotes(
        self, *, account_id, source_asset_id, deposit_asset_id, timeout=20.0,
    ):
        """Resolve and price a broker conversion chain using the live spot cache."""
        from ctrader_auth import CTraderAuthError
        from conversion_chain import validate_conversion_chain
        from currency_conversion import ConversionQuote, conversion_rate

        if self._stage != "streaming":
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 20:
            raise ValueError("Conversion quote timeout must be between 0 and 20 seconds.")
        for value in (source_asset_id, deposit_asset_id):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise CTraderAuthError("Conversion asset IDs must be positive integers.")
        if source_asset_id == deposit_asset_id:
            return {
                "mode": "DEMO", "account_id": self._account_id,
                "source_asset_id": source_asset_id,
                "deposit_asset_id": deposit_asset_id,
                "conversion_rate": 1.0, "quotes": [], "same_currency": True,
                "execution_enabled": False, "orders_submitted": False,
                "live_trading_enabled": False,
                "source": "persistent_demo_session",
            }
        future = self.submit_request(
            build_conversion_symbols_request(
                self._account_id, source_asset_id, deposit_asset_id
            ),
            expected_payload_type=self._request_types["conversion_chain"]().payloadType,
            timeout=timeout,
            account_id=self._account_id,
        )
        response = self._await_request(future, timeout, "conversion chain")
        chain = validate_conversion_chain(
            response.symbol,
            first_asset_id=source_asset_id,
            last_asset_id=deposit_asset_id,
        )
        symbol_by_id = {
            item["symbol_id"]: symbol for symbol, item in self._symbol_ids.items()
        }
        if any(item["symbol_id"] not in symbol_by_id for item in chain):
            raise CTraderAuthError(
                "Broker conversion chain requires a symbol outside the persistent DEMO watchlist."
            )
        symbols = tuple(symbol_by_id[item["symbol_id"]] for item in chain)
        snapshot = self.spot_snapshot(
            account_id=self._account_id,
            symbols=symbols,
            max_quote_age_seconds=10.0,
        )
        quotes_by_symbol = {item["symbol"]: item for item in snapshot["prices"]}
        rows = []
        rate_quotes = []
        for item, symbol in zip(chain, symbols):
            quote = quotes_by_symbol[symbol]
            if quote["status"] != "available":
                raise CTraderAuthError("A conversion-chain quote is unavailable or locally stale.")
            bid_age = quote["bid_broker_age_seconds"]
            ask_age = quote["ask_broker_age_seconds"]
            if (
                bid_age is None or ask_age is None
                or bid_age < 0 or ask_age < 0
                or bid_age > 30 or ask_age > 30
            ):
                raise CTraderAuthError("A conversion-chain broker quote is stale or future-dated.")
            age = max(bid_age, ask_age)
            rows.append({
                **item,
                "symbol": symbol,
                "digits": quote["digits"],
                "bid": quote["bid"],
                "ask": quote["ask"],
                "bid_timestamp": quote["bid_timestamp"],
                "ask_timestamp": quote["ask_timestamp"],
                "bid_age_seconds": bid_age,
                "ask_age_seconds": ask_age,
                "age_seconds": age,
            })
            rate_quotes.append(ConversionQuote(
                symbol_id=item["symbol_id"],
                base_asset_id=item["base_asset_id"],
                quote_asset_id=item["quote_asset_id"],
                bid=quote["bid"],
                ask=quote["ask"],
                age_seconds=age,
            ))
        rate = conversion_rate(
            source_asset_id=source_asset_id,
            target_asset_id=deposit_asset_id,
            quotes=rate_quotes,
            max_quote_age_seconds=30.0,
        )
        return {
            "mode": "DEMO",
            "account_id": self._account_id,
            "source_asset_id": source_asset_id,
            "deposit_asset_id": deposit_asset_id,
            "conversion_rate": rate,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "same_currency": False,
            "quotes": rows,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
            "source": "persistent_demo_session",
        }

    def daily_history(
        self, *, account_id, from_timestamp, to_timestamp, timeout=20.0
    ):
        """Fetch UTC-day deals and cashflows through the authenticated DEMO socket."""
        if self._stage != "streaming" or self._dispatcher is None:
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 20:
            raise ValueError("Daily-history timeout must be between 0 and 20 seconds.")
        requests = (
            ("deals", build_daily_deals_request(
                self._account_id, from_timestamp, to_timestamp
            )),
            ("cashflows", build_daily_cashflow_request(
                self._account_id, from_timestamp, to_timestamp
            )),
        )
        pending = {
            key: self.submit_request(
                request,
                expected_payload_type=self._request_types[key]().payloadType,
                timeout=timeout,
                account_id=self._account_id,
            )
            for key, request in requests
        }
        received = {}
        for key, future in pending.items():
            response = self._await_request(future, timeout, "daily history")
            if getattr(response, "ctidTraderAccountId", None) != self._account_id:
                raise CTraderAuthError("Daily-history response belongs to a different DEMO account.")
            received[key] = response
        return {
            "deals": received["deals"],
            "cashflows": received["cashflows"],
            "permission_scope": self._permission_scope,
            "trade_permission_confirmed": self._permission_scope == 1,
            "mode": "DEMO",
            "account_id": self._account_id,
            "source": "persistent_demo_session",
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
        }

    def account_state_snapshot(self, *, account_id, timeout=20.0):
        """Fetch balance, equity, open positions and PnL on the persistent socket."""
        from ctrader_auth import CTraderAuthError
        from ctrader_account_state import summarise_account_state

        if self._stage != "streaming":
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 20:
            raise ValueError("Account-state timeout must be between 0 and 20 seconds.")
        requests = (
            ("trader", build_demo_trader_request(self._account_id)),
            ("reconcile", build_demo_reconcile_request(self._account_id)),
            ("pnl", build_demo_position_unrealized_pnl_request(self._account_id)),
            ("assets", build_asset_list_request(self._account_id)),
        )
        pending = {
            key: self.submit_request(
                request,
                expected_payload_type=self._request_types[key]().payloadType,
                timeout=timeout,
                account_id=self._account_id,
            )
            for key, request in requests
        }
        received = {}
        for key, future in pending.items():
            response = self._await_request(future, timeout, "account state")
            if getattr(response, "ctidTraderAccountId", None) != self._account_id:
                raise CTraderAuthError("Account-state response belongs to a different DEMO account.")
            received[key] = response.trader if key == "trader" else response
        result = summarise_account_state(
            received["trader"],
            received["reconcile"],
            received["pnl"],
            received["assets"].asset,
        )
        result.update({
            "source": "persistent_demo_session",
            "permission_scope": self._permission_scope,
            "token_trade_permission_confirmed": self._permission_scope == 1,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
        })
        return result

    def historical_candles(
        self, *, account_id, symbol, period, count=250, timeout=20.0,
    ):
        """Fetch completed candles through the already-authenticated stream socket."""
        from ctrader_auth import CTraderAuthError

        if self._stage != "streaming" or self._adapter is None:
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        selected = _normalise_symbol(symbol)
        if selected not in self.symbols:
            raise CTraderAuthError("Historical symbol is outside the persistent DEMO watchlist.")
        if period not in {"M1", "M5", "M15", "H1", "H4"}:
            raise CTraderAuthError("Unsupported cTrader candle period.")
        if isinstance(count, bool) or not isinstance(count, int) or not 200 <= count <= 500:
            raise CTraderAuthError("Candle count must be between 200 and 500.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 20:
            raise ValueError("Historical request timeout must be between 0 and 20 seconds.")
        request = build_trendbars_request(
            self._account_id, self._symbol_ids[selected]["symbol_id"],
            period, count=count,
        )
        response_future = self.submit_request(
            request,
            expected_payload_type=self._request_types["trendbars"]().payloadType,
            timeout=timeout,
            account_id=self._account_id,
        )
        response = self._await_request(response_future, timeout, "historical candles")
        if getattr(response, "ctidTraderAccountId", None) != self._account_id:
            raise CTraderAuthError("Historical response belongs to a different DEMO account.")
        if getattr(response, "period", None) != request.period:
            raise CTraderAuthError("Historical response timeframe did not match the request.")
        symbol_id = self._symbol_ids[selected]["symbol_id"]
        digits = self._metadata[symbol_id]["digits"]
        candles = decode_trendbars(response, digits=digits, period=period)
        return {
            "mode": "DEMO",
            "account_id": self._account_id,
            "account_classification_confirmed": True,
            "read_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
            "symbol": selected,
            "symbol_id": symbol_id,
            "digits": digits,
            "timeframe": period,
            "requested_count": count,
            "returned_count": len(candles),
            "has_more": bool(getattr(response, "hasMore", False)),
            "candles": candles,
            "source": "persistent_demo_session",
        }

    @staticmethod
    def _await_request(future, timeout, label):
        try:
            return future.result(timeout=timeout + 5)
        except FutureTimeout as exc:
            raise CTraderSessionError(f"cTrader {label} request timed out.") from exc

    def submit_demo_execution_request(
        self, *, account_id, request, intent_state, timeout=20.0,
    ):
        """Submit a persisted DEMO order/close/cancel intent on this same socket."""
        from ctrader_auth import CTraderAuthError

        if self._stage != "streaming":
            raise CTraderSessionError("persistent cTrader M1 session is not authenticated and streaming")
        if isinstance(account_id, bool) or account_id != self._account_id:
            raise CTraderAuthError("Requested account does not match the authenticated DEMO stream.")
        if intent_state != "SENT":
            raise CTraderAuthError("Execution intent must be durably marked SENT before broker submission.")
        import os
        if (
            os.getenv("MODE", "DEMO").strip().upper() != "DEMO"
            or not _live_trading_is_disabled()
            or os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() != "true"
        ):
            raise CTraderAuthError("Persistent DEMO execution is disabled by runtime safety switches.")
        if timeout <= 0 or timeout > 20:
            raise CTraderAuthError("DEMO execution response timeout must be between 0 and 20 seconds.")

        request_types = {
            key: self._request_types[key]
            for key in ("new_order", "close_position", "cancel_order")
        }
        request_kind = next(
            (key for key, message_type in request_types.items()
             if isinstance(request, message_type)),
            None,
        )
        if request_kind is None:
            raise CTraderAuthError("Only DEMO market-order, position-close, or order-cancel requests are accepted.")
        request_account_id = getattr(request, "ctidTraderAccountId", None)
        if (
            isinstance(request_account_id, bool)
            or not isinstance(request_account_id, int)
            or request_account_id != self._account_id
        ):
            raise CTraderAuthError("Execution request account does not match the authenticated DEMO account.")

        if request_kind == "new_order":
            symbol_id = getattr(request, "symbolId", None)
            allowed_symbol_ids = {
                item["symbol_id"] for item in self._symbol_ids.values()
            }
            stop_distance = getattr(request, "relativeStopLoss", 0)
            target_distance = getattr(request, "relativeTakeProfit", 0)
            order_type = getattr(request, "orderType", None)
            trade_side = getattr(request, "tradeSide", None)
            volume = getattr(request, "volume", None)
            if (
                isinstance(symbol_id, bool) or not isinstance(symbol_id, int)
                or symbol_id not in allowed_symbol_ids
                or isinstance(order_type, bool) or order_type != 1
                or isinstance(trade_side, bool) or trade_side not in (1, 2)
                or isinstance(volume, bool) or not isinstance(volume, int) or volume <= 0
                or isinstance(stop_distance, bool) or not isinstance(stop_distance, int) or stop_distance <= 0
                or isinstance(target_distance, bool) or not isinstance(target_distance, int)
                or target_distance < stop_distance * 2
                or getattr(request, "ctidTraderAccountId", None) != self._account_id
                or getattr(request, "label", "") != "ForexSignalEngine-DEMO"
                or not isinstance(getattr(request, "clientOrderId", None), str)
                or not getattr(request, "clientOrderId", "").strip()
                or len(request.clientOrderId) > 50
            ):
                raise CTraderAuthError("DEMO market order must be a configured-symbol, labelled, protected order.")
        elif request_kind == "close_position":
            position_id = getattr(request, "positionId", 0)
            volume = getattr(request, "volume", 0)
            if (
                isinstance(position_id, bool) or not isinstance(position_id, int) or position_id <= 0
                or isinstance(volume, bool) or not isinstance(volume, int) or volume <= 0
            ):
                raise CTraderAuthError("DEMO position close requires a positive position ID and volume.")
        elif request_kind == "cancel_order":
            order_id = getattr(request, "orderId", 0)
            if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id <= 0:
                raise CTraderAuthError("DEMO order cancellation requires a positive order ID.")

        if self.intent_verifier is None:
            raise CTraderAuthError("A durable order-ledger verifier is required before DEMO submission.")
        try:
            verified = self.intent_verifier(self._account_id, request)
        except Exception as exc:
            raise CTraderAuthError("Durable DEMO order intent could not be verified.") from exc
        if verified is not True:
            raise CTraderAuthError("Durable DEMO order intent verification failed.")

        return self.submit_request(
            request,
            expected_payload_type=self._request_types["execution"]().payloadType,
            timeout=timeout,
            account_id=self._account_id,
            error_payload_types=(self._request_types["order_error"]().payloadType,),
        )

    def submit_request(
        self, request, *, expected_payload_type, timeout=20.0,
        account_id=None, validate_response=None, error_payload_types=(),
    ):
        """Queue an already-authenticated request on this same persistent socket.

        Call from a worker thread and await the returned Future there. This is
        the migration seam for existing cTrader reads: it avoids opening a
        second connection while the M1 spot subscription remains active.
        """
        from concurrent.futures import Future

        result = Future()
        if timeout <= 0 or timeout > 20 or expected_payload_type is None:
            result.set_exception(ValueError("valid response type and timeout are required"))
            return result

        def enqueue():
            if self._stopping or self._stage != "streaming" or self._dispatcher is None:
                result.set_exception(CTraderSessionError(
                    "persistent cTrader session is not authenticated and streaming"
                ))
                return
            scoped_account = self._account_id if account_id is None else account_id
            try:
                pending = self._dispatcher.submit(
                    request,
                    expected_payload_type=expected_payload_type,
                    account_id=scoped_account,
                    validate_response=validate_response,
                    error_payload_types=error_payload_types,
                    timeout=timeout,
                )
            except Exception as exc:
                result.set_exception(exc)
                return

            def completed(future):
                if result.done():
                    return
                try:
                    result.set_result(future.result())
                except Exception as exc:
                    result.set_exception(exc)

            pending.add_done_callback(completed)

        if self._reactor is None:
            result.set_exception(CTraderSessionError("cTrader reactor is unavailable"))
        else:
            self._reactor.callFromThread(enqueue)
        return result

    def _submit(self, request, stage, *, continuation, account_id=None, validator=None):
        dispatcher = self._dispatcher
        if dispatcher is None or dispatcher.closed:
            raise CTraderSessionError("cTrader request dispatcher is unavailable.")
        future = dispatcher.submit(
            request,
            expected_payload_type=self._request_types[stage]().payloadType,
            account_id=account_id,
            validate_response=validator,
            timeout=20.0,
        )

        generation = self._generation

        def completed(result):
            self._reactor.callFromThread(
                self._complete_request, result, continuation, generation
            )

        future.add_done_callback(completed)

    def _complete_request(self, future, continuation, generation):
        if (
            self._stopping
            or self._stage == "reconnecting"
            or generation != self._generation
        ):
            return
        try:
            response = future.result()
            continuation(response)
        except Exception as exc:
            self._last_error = type(exc).__name__
            logger.error(
                "Persistent cTrader M1 session failed at stage=%s error_type=%s reason=%s",
                self._stage, type(exc).__name__, str(exc)[:180],
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            if "transport" in str(exc).lower() or "timed out" in str(exc).lower():
                self._restart_client()
            else:
                self._fail(type(exc).__name__)

    def _on_message(self, _client, message):
        dispatcher = self._dispatcher
        if dispatcher is None:
            return
        try:
            dispatcher.handle_message(message, self._protobuf.extract)
            if dispatcher.closed and not self._stopping:
                self._restart_client()
        except Exception as exc:
            logger.error("Persistent cTrader message routing failed; reconnecting: %s", type(exc).__name__)
            self._restart_client()

    def _on_disconnected(self, _client, reason):
        if not self._stopping:
            # Invalidate callbacks before closing the dispatcher: close() fails
            # pending futures synchronously, and their callbacks must recognise
            # this as an expected disconnect rather than a fatal auth failure.
            self._generation += 1
            self._stage = "reconnecting"
            self._last_error = type(getattr(reason, "value", reason)).__name__
        if self._dispatcher is not None:
            self._dispatcher.close("cTrader transport disconnected")
            self._dispatcher = None
        if not self._stopping:
            logger.warning("Persistent cTrader DEMO stream disconnected; SDK ClientService will reconnect.")

    def _handle_spot_event(self, event):
        if self._adapter is None or self._stopping:
            return
        if getattr(event, "ctidTraderAccountId", None) != self._account_id:
            return
        symbol_id = getattr(event, "symbolId", None)
        if symbol_id not in {item["symbol_id"] for item in self._symbol_ids.values()}:
            return
        self._last_tick_at = time.time()
        self._tick_count += 1
        self._adapter.handle_event(event, received_at=self._last_tick_at)

    def _record_candle(self, candle):
        if self._stopping:
            return
        self._candle_count += 1
        if self.on_candle is not None:
            self._candidate_executor.submit(self._store_candle, dict(candle))

    def _store_candle(self, candle):
        try:
            self.on_candle(candle, self._account_id)
        except Exception as exc:
            logger.error(
                "M1 DEMO candle persistence failed; error_type=%s",
                type(exc).__name__,
            )

    def _record_candidate(self, decision):
        self._candidate_count += 1
        if self.on_candidate is not None:
            self._candidate_executor.submit(self._store_candidate, dict(decision))

    def _store_candidate(self, decision):
        try:
            self.on_candidate(decision, self._account_id)
        except Exception as exc:
            logger.error("M1 DEMO observation persistence failed; error_type=%s", type(exc).__name__)

    def _restart_client(self):
        if self._stopping or self._client is None or self._restart_pending:
            return
        self._restart_pending = True
        client = self._client
        try:
            from twisted.application.internet import ClientService
            stopped = ClientService.stopService(client)
            if hasattr(stopped, "addBoth"):
                stopped.addBoth(lambda _result: self._reactor.callLater(1.0, self._restart_service))
            else:
                self._reactor.callLater(1.0, self._restart_service)
            self._stage = "reconnecting"
        except Exception as exc:
            self._fail(type(exc).__name__)

    def _restart_service(self):
        self._restart_pending = False
        if self._stopping or self._client is None:
            return
        try:
            self._client.startService()
        except Exception as exc:
            self._fail(type(exc).__name__)

    def _fail_generation(self, reason, generation):
        if not self._stopping and generation == self._generation:
            self._fail(reason)

    def _fail(self, reason):
        self._last_error = str(reason)[:120]
        self._stage = "failed"
        self.stop(final_state="failed")

    def stop(self, *, final_state="stopped"):
        with self._state_lock:
            if self._stopping:
                return False
            self._stopping = True
        def finish_stop(_result=None):
            self._stage = final_state
            if self._lease:
                release_persistent_stream_lease()
                self._lease = False
            self._candidate_executor.shutdown(wait=False, cancel_futures=True)
            self._token_executor.shutdown(wait=False, cancel_futures=True)

        def stop_on_reactor():
            if self._dispatcher is not None:
                self._dispatcher.close("persistent cTrader M1 session stopped")
                self._dispatcher = None
            if self._client is not None:
                try:
                    from twisted.application.internet import ClientService
                    stopped = ClientService.stopService(self._client)
                    if hasattr(stopped, "addBoth"):
                        stopped.addBoth(finish_stop)
                        return
                except Exception:
                    pass
            finish_stop()
        if self._reactor is not None:
            self._reactor.callFromThread(stop_on_reactor)
        else:
            stop_on_reactor()
        return True

    def market_snapshot(self):
        """Return current in-memory M1 quote/candle state without opening a connection."""
        if self._adapter is None:
            return {}
        return self._adapter.stream.snapshot()

    @property
    def account_id(self):
        """Authenticated account ID, exposed only to internal app handlers."""
        return self._account_id

    def health(self):
        age = None if self._last_tick_at is None else max(0.0, time.time() - self._last_tick_at)
        return {
            "state": self._stage,
            "connected": bool(self._client is not None and getattr(self._client, "isConnected", False)),
            "subscribed": self._stage == "streaming",
            "feed_healthy": self._stage == "streaming" and age is not None and age <= 10.0,
            "last_tick_age_seconds": age,
            "tick_count": self._tick_count,
            "candidate_count": self._candidate_count,
            "completed_candle_count": self._candle_count,
            "pending_request_count": (
                self._dispatcher.pending_count if self._dispatcher is not None else 0
            ),
            "symbol_count": len(self.symbols),
            "mode": "DEMO",
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "live_trading_enabled": False,
            "last_error": self._last_error,
        }
