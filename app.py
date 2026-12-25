""""Minimal secure cTrader OAuth callback service. Demo-only; no order routes."""
from __future__ import annotations

import hashlib
import hmac
import json
import gc
import logging
import os
import threading
import time
from math import isfinite
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ctrader_auth import CTraderAuthError, exchange_authorization_code, refresh_access_token
from ctrader_accounts import discover_authorized_accounts
from ctrader_market_data import fetch_demo_symbols
from ctrader_spot_prices import fetch_demo_spot_prices
from ctrader_account_state import fetch_demo_account_state
from ctrader_order_history import fetch_demo_order_history
from deal_pnl import aggregate_position_deal_pnl
from ctrader_conversion_quotes import fetch_demo_conversion_quotes
from ctrader_daily_loss import fetch_demo_daily_history, summarise_daily_loss, nairobi_daily_history_window
from ctrader_contract_data import fetch_demo_symbol_contract
from market_features import calculate_features
from multi_timeframe import score_multi_timeframe_setup
from candidate_engine import (
    CandidateError, build_demo_candidate, completed_candle_age_seconds,
    TIMEFRAME_FRESHNESS_LIMITS, TIMEFRAME_SECONDS,
)
from ctrader_historical_data import fetch_demo_historical_candles, fetch_demo_historical_candles_batch
from oauth_security import generate_oauth_state, validate_redirect_uri
from demo_execution import DemoExecutionError, DemoExecutionNotSentError, _preflight, execute_reserved_demo_market_order, close_demo_position_for_profit
from order_ledger import (
    OrderLedgerError, ensure_order_ledger, reserve_order_intent,
    transition_order_intent, order_fingerprint, count_unresolved_order_intents,
    has_unresolved_order_intent_for_symbol, merge_order_intent_reconciliation,
    record_preintent_decision_event,
)
from ctrader_session import build_demo_market_order_request
from ctrader_expected_margin import candidate_margin_volumes, select_margin_compatible_volume, fetch_demo_expected_margin
from ctrader_auth import select_demo_account
from config import EXECUTION_SYMBOLS, MAJOR_PAIRS, USER_CONFIRMED_DEMO_DEPOSIT_CURRENCY, execution_symbol_for_tick
from mtf_fallback_policy import select_mtf_fallback_symbol, should_run_mtf_fallback
from m1_shadow_scanner import run_m1_shadow_scan
from shadow_scan_schedule import due_research_timeframes
from candle_demo_execution import execute_completed_candle
from profit_exit_manager import (
    choose_weaker_position, fresh_exit_still_valid, managed_position_snapshot,
    PROFIT_EXIT_SAMPLE_RETENTION_MS,
)
from strategy_observations import ensure_strategy_observation_schema, record_strategy_observations, get_strategy_observation_summary, resolve_strategy_observations
from strategy_performance_report import get_daily_strategy_performance, build_daily_strategy_performance
from conditional_strategy_orchestrator import evaluate_strategy_switch, normalize_validated_specialist
from strategy_lifecycle_store import ensure_strategy_lifecycle_schema, list_strategy_lifecycle_inventory, list_strategy_lifecycle_events
from mtf_directional_journal import record_mtf_candidate_observation
from daily_profit_objective import evaluate_daily_profit_objective
from research_history import fetch_demo_research_history
from research_pipeline import run_research_tournament
from research_spread_costs import collect_empirical_spread_costs

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
_M1_BACKGROUND_LOCK = threading.Lock()
_RESEARCH_QUEUE_STOP = threading.Event()
_RESEARCH_QUEUE_THREAD = None
_RESEARCH_QUEUE_THREAD_LOCK = threading.Lock()
MARKET_DATA_SCAN_LOCK_KEY = 20261220
_PROFIT_MANAGER_LOCK = threading.Lock()
app = FastAPI(title="Forex Signal Engine OAuth", docs_url=None, redoc_url=None)

@app.on_event("startup")
def initialize_database_schema() -> None:
    """Create and migrate the persistent schema before serving production requests."""
    if not os.getenv("DATABASE_URL", "").strip():
        # The container smoke test intentionally runs without production credentials.
        logger.warning("DATABASE_URL is not configured; database initialization skipped.")
        return
    _init_schema()
    with _connect() as conn:
        ensure_order_ledger(conn)
        ensure_strategy_observation_schema(conn)
        ensure_strategy_lifecycle_schema(conn)
    _start_research_queue_worker()
    logger.info("Database schema initialization completed; mode=DEMO; live_trading_enabled=false")


@app.on_event("shutdown")
def stop_research_queue_worker() -> None:
    _RESEARCH_QUEUE_STOP.set()
    worker = _RESEARCH_QUEUE_THREAD
    if worker is not None and worker.is_alive():
        worker.join(timeout=3)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _connect():
    return psycopg.connect(_required("DATABASE_URL"), connect_timeout=10)


def _persist_research_supervised_samples(conn, job_id: str, supervised_rows: list[dict]) -> int:
    """Bulk-insert research labels using a psycopg cursor within the caller's transaction."""
    if not supervised_rows:
        return 0
    rows = (
        (
            job_id, index, sample["symbol"], sample["strategy"],
            sample["regime"], sample["direction"],
            sample["entry_timestamp"], sample["label_end_timestamp"],
            sample["independence_group"],
            json.dumps(sample["features"], allow_nan=False),
            sample["target"], sample["net_pips"], sample["net_r"],
            sample["cluster_sample_weight"],
        )
        for index, sample in enumerate(supervised_rows)
    )
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO research_supervised_samples (
                job_id, sample_index, symbol, strategy, regime, direction,
                entry_timestamp, label_end_timestamp, independence_group,
                features_json, target, net_pips, net_r, cluster_sample_weight
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
                %s, %s, %s, %s
            )
        """, rows)
    return len(supervised_rows)

MARKET_DATA_LEASE_SECONDS = 300
MARKET_DATA_LEASE_HEARTBEAT_SECONDS = 30
MARKET_DATA_M1_PRIORITY_GRACE_SECONDS = 20
M1_SCAN_QUEUE_ADVISORY_LOCK_KEY = 728104311
MARKET_DATA_RESEARCH_WAIT_SECONDS = 20 * 60
RESEARCH_RUN_BUDGET_SECONDS = 60 * 60


def _acquire_market_data_lease(
    owner_id: str, *, wait_seconds: float = 0, yield_to_research: bool = False,
    yield_to_m1: bool = False, abort_if=None,
) -> bool:
    """Atomically acquire the shared lease; optional abort callback supports runtime pause."""
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    while True:
        if abort_if is not None and abort_if():
            raise ResearchPaused("research_runtime_paused_while_waiting_for_market_data")
        with _connect() as conn:
            if yield_to_research:
                # Check active-session priority in the same SQL statement as
                # lease acquisition. Queued work between sessions must not
                # block the next one-minute M1 scanner tick.
                row = conn.execute("""
                    INSERT INTO market_data_scan_leases (
                        lock_key, owner_id, acquired_at, heartbeat_at, lease_until
                    )
                    SELECT %s, %s, NOW(), NOW(), NOW() + (%s * INTERVAL '1 second')
                    WHERE EXISTS (
                        SELECT 1 FROM m1_scan_requests WHERE status IN ('queued','running')
                    ) OR NOT EXISTS (
                        SELECT 1 FROM research_tournament_jobs
                        WHERE EXISTS (
                            SELECT 1 FROM research_runtime_control
                            WHERE id=1 AND enabled=TRUE
                        )
                          AND (
                              status='starting'
                              OR (status='running' AND market_data_released_at IS NULL
                                  AND updated_at >= NOW() - INTERVAL '5 minutes')
                          )
                    )
                    ON CONFLICT (lock_key) DO UPDATE
                    SET owner_id=EXCLUDED.owner_id,
                        acquired_at=NOW(),
                        heartbeat_at=NOW(),
                        lease_until=NOW() + (%s * INTERVAL '1 second')
                    WHERE market_data_scan_leases.lease_until <= NOW()
                      AND (
                          EXISTS (SELECT 1 FROM m1_scan_requests WHERE status IN ('queued','running'))
                          OR NOT EXISTS (
                          SELECT 1 FROM research_tournament_jobs
                          WHERE EXISTS (
                              SELECT 1 FROM research_runtime_control
                              WHERE id=1 AND enabled=TRUE
                          )
                            AND (
                                status='starting'
                                OR (status='running' AND market_data_released_at IS NULL
                                    AND updated_at >= NOW() - INTERVAL '5 minutes')
                            )
                          )
                      )
                    RETURNING owner_id
                """, (
                    MARKET_DATA_SCAN_LOCK_KEY, owner_id,
                    MARKET_DATA_LEASE_SECONDS, MARKET_DATA_LEASE_SECONDS,
                )).fetchone()
            elif yield_to_m1:
                # Research may reacquire only when no M1 request is queued or running.
                # This closes the grace-period race where M1 was waiting behind
                # the profit manager while research reacquired the shared lease.
                row = conn.execute("""
                    INSERT INTO market_data_scan_leases (
                        lock_key, owner_id, acquired_at, heartbeat_at, lease_until
                    )
                    SELECT %s, %s, NOW(), NOW(), NOW() + (%s * INTERVAL '1 second')
                    WHERE NOT EXISTS (
                        SELECT 1 FROM m1_scan_requests
                        WHERE status IN ('queued','running')
                    )
                    ON CONFLICT (lock_key) DO UPDATE
                    SET owner_id=EXCLUDED.owner_id,
                        acquired_at=NOW(),
                        heartbeat_at=NOW(),
                        lease_until=NOW() + (%s * INTERVAL '1 second')
                    WHERE market_data_scan_leases.lease_until <= NOW()
                      AND NOT EXISTS (
                          SELECT 1 FROM m1_scan_requests
                          WHERE status IN ('queued','running')
                      )
                    RETURNING owner_id
                """, (
                    MARKET_DATA_SCAN_LOCK_KEY, owner_id,
                    MARKET_DATA_LEASE_SECONDS, MARKET_DATA_LEASE_SECONDS,
                )).fetchone()
            else:
                row = conn.execute("""
                    INSERT INTO market_data_scan_leases (
                        lock_key, owner_id, acquired_at, heartbeat_at, lease_until
                    ) VALUES (
                        %s, %s, NOW(), NOW(), NOW() + (%s * INTERVAL '1 second')
                    )
                    ON CONFLICT (lock_key) DO UPDATE
                    SET owner_id=EXCLUDED.owner_id,
                        acquired_at=NOW(),
                        heartbeat_at=NOW(),
                        lease_until=NOW() + (%s * INTERVAL '1 second')
                    WHERE market_data_scan_leases.lease_until <= NOW()
                    RETURNING owner_id
                """, (
                    MARKET_DATA_SCAN_LOCK_KEY, owner_id,
                    MARKET_DATA_LEASE_SECONDS, MARKET_DATA_LEASE_SECONDS,
                )).fetchone()
        if row:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(5.0, max(0.1, deadline - time.monotonic())))


def _renew_market_data_lease(owner_id: str) -> bool:
    """Renew only the lease still owned by this worker."""
    with _connect() as conn:
        row = conn.execute("""
            UPDATE market_data_scan_leases
            SET heartbeat_at=NOW(),
                lease_until=NOW() + (%s * INTERVAL '1 second')
            WHERE lock_key=%s AND owner_id=%s AND lease_until > NOW()
            RETURNING owner_id
        """, (
            MARKET_DATA_LEASE_SECONDS,
            MARKET_DATA_SCAN_LOCK_KEY, owner_id,
        )).fetchone()
    return bool(row)


def _release_market_data_lease(owner_id: str) -> None:
    """Release only this worker's lease; never clear another worker's lock."""
    with _connect() as conn:
        conn.execute(
            "DELETE FROM market_data_scan_leases WHERE lock_key=%s AND owner_id=%s",
            (MARKET_DATA_SCAN_LOCK_KEY, owner_id),
        )


def _research_tournament_needs_market_data() -> bool:
    """Return whether an active research session currently needs broker market data.

    A queued job between scheduled sessions must not block or preempt M1.
    CPU-only simulation also releases the shared market-data lease.
    """
    with _connect() as conn:
        row = conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM research_tournament_jobs
                WHERE (
                    status='starting'
                    OR (status='running' AND market_data_released_at IS NULL
                        AND updated_at >= NOW() - INTERVAL '5 minutes')
                )
                  AND EXISTS (
                      SELECT 1 FROM research_runtime_control
                      WHERE id=1 AND enabled=TRUE
                  )
            )
        """).fetchone()
    return bool(row and row[0])


def _market_data_lease_heartbeat(owner_id, stop_event, lost_event, worker_name):
    yield_requested = False
    while not stop_event.wait(MARKET_DATA_LEASE_HEARTBEAT_SECONDS):
        try:
            # An active M1 scan must not drop its lease mid-request: doing so
            # could let research overlap the same cTrader history calls. Mark
            # it to stop at its next safe checkpoint, but retain the lease
            # until the worker's finally block releases it.
            if worker_name == "m1_scanner" and not yield_requested and _research_tournament_needs_market_data():
                yield_requested = True
                lost_event.set()
                logger.warning(
                    "MARKET_DATA_LEASE stage=research_yield_requested "
                    "worker=%s owner_id=%s",
                    worker_name, owner_id,
                )
            if not _renew_market_data_lease(owner_id):
                lost_event.set()
                logger.error(
                    "MARKET_DATA_LEASE stage=lost worker=%s owner_id=%s",
                    worker_name, owner_id,
                )
                return
        except Exception:
            logger.exception(
                "MARKET_DATA_LEASE stage=heartbeat_error worker=%s owner_id=%s",
                worker_name, owner_id,
            )


def _assert_market_data_lease(lost_event, worker_name):
    # Check at every existing safe checkpoint as well as from the heartbeat.
    # This avoids waiting for the next 30-second heartbeat when a scan phase
    # has just completed and research is already queued.
    if worker_name == "m1_scanner" and not lost_event.is_set() and _research_tournament_needs_market_data():
        lost_event.set()
        logger.warning(
            "MARKET_DATA_LEASE stage=research_yield_checkpoint worker=%s",
            worker_name,
        )
    if lost_event.is_set():
        raise RuntimeError(f"{worker_name}_market_data_lease_lost")



def _cipher() -> Fernet:
    try:
        return Fernet(_required("TOKEN_ENCRYPTION_KEY").encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def _state_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _init_schema() -> None:
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS oauth_pending_states (
                state_hash TEXT PRIMARY KEY,
                expires_at TIMESTAMPTZ NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ctrader_credentials (
                id SMALLINT PRIMARY KEY CHECK (id = 1),
                access_token_enc TEXT NOT NULL,
                refresh_token_enc TEXT NOT NULL,
                token_type TEXT NOT NULL,
                expires_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_data_scan_leases (
                lock_key BIGINT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                acquired_at TIMESTAMPTZ NOT NULL,
                heartbeat_at TIMESTAMPTZ NOT NULL,
                lease_until TIMESTAMPTZ NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS m1_scan_requests (
                id BIGSERIAL PRIMARY KEY,
                status TEXT NOT NULL CHECK (status IN ('queued','running','completed','failed')),
                requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                started_at TIMESTAMPTZ,
                completed_at TIMESTAMPTZ,
                attempts INTEGER NOT NULL DEFAULT 0,
                result_json JSONB,
                error_code TEXT
            )
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS m1_scan_one_queued_request_idx
            ON m1_scan_requests ((status)) WHERE status='queued'
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS m1_scan_requests_recovery_idx
            ON m1_scan_requests (status, requested_at)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS research_tournament_jobs (
                job_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                pages INTEGER NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                market_data_released_at TIMESTAMPTZ,
                result_json JSONB,
                error_code TEXT,
                attempts INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS research_tournament_sessions (
                session_id TEXT PRIMARY KEY,
                workflow_run_id TEXT NOT NULL,
                workflow_attempt INTEGER NOT NULL DEFAULT 1,
                session_date_eat DATE NOT NULL,
                session_number SMALLINT,
                scheduled_cron TEXT,
                session_kind TEXT NOT NULL DEFAULT 'scheduled',
                job_id TEXT REFERENCES research_tournament_jobs(job_id) ON DELETE SET NULL,
                status TEXT NOT NULL,
                requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                work_started_at TIMESTAMPTZ,
                work_finished_at TIMESTAMPTZ,
                work_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                progress_snapshot_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                progress_started_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                checkpoint_delta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                error_code TEXT,
                UNIQUE (workflow_run_id, workflow_attempt)
            )
        """)
        conn.execute("ALTER TABLE research_tournament_sessions ADD COLUMN IF NOT EXISTS progress_started_json JSONB NOT NULL DEFAULT '{}'::jsonb")
        conn.execute("ALTER TABLE research_tournament_sessions ADD COLUMN IF NOT EXISTS checkpoint_delta_json JSONB NOT NULL DEFAULT '{}'::jsonb")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS research_tournament_sessions_daily_idx
            ON research_tournament_sessions (session_date_eat, status)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS conditional_strategy_shadow_assignments (
                cell_key TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                regime TEXT NOT NULL,
                session TEXT NOT NULL,
                exit_profile TEXT NOT NULL,
                assignment_json JSONB,
                switch_state_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS conditional_strategy_shadow_events (
                event_id BIGSERIAL PRIMARY KEY,
                cell_key TEXT NOT NULL,
                observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                decision_status TEXT NOT NULL,
                decision_reason TEXT NOT NULL,
                selected_strategy TEXT,
                selected_version TEXT,
                incumbent_strategy TEXT,
                incumbent_version TEXT,
                calibration_id TEXT,
                decision_json JSONB NOT NULL,
                research_only BOOLEAN NOT NULL DEFAULT TRUE,
                execution_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                orders_submitted BOOLEAN NOT NULL DEFAULT FALSE,
                live_trading_enabled BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS conditional_strategy_shadow_events_cell_idx
            ON conditional_strategy_shadow_events (cell_key, observed_at DESC)
        """)
        conn.execute("""
            CREATE OR REPLACE FUNCTION reject_conditional_strategy_shadow_event_mutation()
            RETURNS trigger LANGUAGE plpgsql AS $function$
            BEGIN
                RAISE EXCEPTION 'conditional strategy shadow events are append-only';
            END;
            $function$
        """)
        conn.execute("""
            DROP TRIGGER IF EXISTS conditional_strategy_shadow_events_immutable
            ON conditional_strategy_shadow_events
        """)
        conn.execute("""
            CREATE TRIGGER conditional_strategy_shadow_events_immutable
            BEFORE UPDATE OR DELETE ON conditional_strategy_shadow_events
            FOR EACH ROW EXECUTE FUNCTION reject_conditional_strategy_shadow_event_mutation()
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS research_runtime_control (
                id SMALLINT PRIMARY KEY CHECK (id = 1),
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_by TEXT NOT NULL DEFAULT 'system'
            )
        """)
        conn.execute("""
            INSERT INTO research_runtime_control (id, enabled, updated_by)
            VALUES (1, TRUE, 'migration_default')
            ON CONFLICT (id) DO NOTHING
        """)
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS progress_stage TEXT")
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS heartbeat_at TIMESTAMPTZ")
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS market_data_released_at TIMESTAMPTZ")
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS interruptions INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS history_checkpoint_json JSONB NOT NULL DEFAULT '{}'::jsonb")
        conn.execute("ALTER TABLE research_tournament_jobs ADD COLUMN IF NOT EXISTS spread_checkpoint_json JSONB NOT NULL DEFAULT '{}'::jsonb")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS research_supervised_samples (
                job_id TEXT NOT NULL REFERENCES research_tournament_jobs(job_id) ON DELETE CASCADE,
                sample_index INTEGER NOT NULL CHECK (sample_index >= 0),
                symbol TEXT NOT NULL,
                strategy TEXT NOT NULL,
                regime TEXT NOT NULL,
                direction TEXT NOT NULL CHECK (direction IN ('BUY','SELL')),
                entry_timestamp BIGINT NOT NULL,
                label_end_timestamp BIGINT NOT NULL CHECK (label_end_timestamp > entry_timestamp),
                independence_group TEXT NOT NULL,
                features_json JSONB NOT NULL,
                target SMALLINT NOT NULL CHECK (target IN (0,1)),
                net_pips DOUBLE PRECISION NOT NULL,
                net_r DOUBLE PRECISION NOT NULL,
                cluster_sample_weight DOUBLE PRECISION NOT NULL CHECK (cluster_sample_weight > 0),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (job_id, sample_index)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS research_supervised_samples_group_idx
            ON research_supervised_samples (job_id, independence_group)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mtf_fallback_runs (
                id BIGSERIAL PRIMARY KEY,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                enabled BOOLEAN NOT NULL,
                profit_manager_gate TEXT NOT NULL,
                unresolved_intents INTEGER NOT NULL,
                m1_signals INTEGER,
                selected_symbol TEXT,
                status TEXT NOT NULL,
                reason TEXT,
                orders_submitted BOOLEAN,
                scan_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb
            )
        """)


def _require_start_key(value: str | None) -> None:
    if not value or not hmac.compare_digest(value, _required("OAUTH_START_KEY")):
        raise HTTPException(status_code=401, detail="Authorization required")


@app.get("/health")
def health():
    return {
        "status": "ok", "mode": "DEMO", "live_trading_enabled": False,
        "candle_engine_primary": os.getenv("CANDLE_ENGINE_PRIMARY", "false").strip().lower() == "true",
        "demo_autonomous_trading_enabled": os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() == "true",
        "m1_demo_execution_enabled": os.getenv("ENABLE_CANDLE_DEMO_EXECUTION", "false").strip().lower() == "true",
    }


def _run_ctrader_candle_shadow_scan(x_start_key: str | None, candle_period: str = "M1", *, force_research_only: bool = False):
    """Run an idempotent broker-candle scan; only M1 may use guarded DEMO execution."""
    _require_start_key(x_start_key)
    logger.info("M1_SCAN stage=broker_scan_start timeframe=%s", candle_period)
    if os.getenv("MODE", "DEMO").strip().upper() != "DEMO" or os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true":
        raise HTTPException(status_code=403, detail="M1 scanner refuses non-DEMO or live-enabled configuration.")
    try:
        logger.info("M1_SCAN stage=credential_db_read_start timeframe=%s", candle_period)
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, refresh_token_enc, expires_at
                FROM ctrader_credentials WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, refresh_enc, expires_at = row
        cipher = _cipher()
        access_token = cipher.decrypt(access_enc.encode("ascii")).decode("utf-8")
        refresh_token = cipher.decrypt(refresh_enc.encode("ascii")).decode("utf-8")
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc) + timedelta(minutes=5):
            tokens = refresh_access_token(
                client_id=_required("CTRADER_CLIENT_ID"),
                client_secret=_required("CTRADER_CLIENT_SECRET"),
                refresh_token=refresh_token,
            )
            access_token, refresh_token = tokens.access_token, tokens.refresh_token
            expiry = datetime.now(timezone.utc) + timedelta(seconds=tokens.expires_in)
            with _connect() as conn:
                conn.execute("""
                    UPDATE ctrader_credentials
                    SET access_token_enc=%s, refresh_token_enc=%s, token_type=%s,
                        expires_at=%s, updated_at=NOW()
                    WHERE id=1
                """, (cipher.encrypt(access_token.encode()).decode(),
                      cipher.encrypt(refresh_token.encode()).decode(),
                      tokens.token_type, expiry))
        client_id = _required("CTRADER_CLIENT_ID")
        client_secret = _required("CTRADER_CLIENT_SECRET")
        logger.info("M1_SCAN stage=account_discovery_start timeframe=%s", candle_period)
        accounts = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=25,
        ).get("accounts", [])
        logger.info("M1_SCAN stage=account_discovery_complete timeframe=%s account_count=%s", candle_period, len(accounts))
        demo = [a for a in accounts if a.get("isLive") is False
                and a.get("classification_confirmed") is True
                and isinstance(a.get("ctidTraderAccountId"), int)]
        if len(demo) != 1:
            raise HTTPException(status_code=403, detail="Exactly one explicitly classified DEMO account is required.")
        account_id = int(demo[0]["ctidTraderAccountId"])

        # One broker connection fetches all seven major-pair histories.
        # The scanner's per-symbol worker callbacks read this immutable snapshot;
        # only a stale-bar refresh opens an additional single-symbol session.
        logger.info("M1_SCAN stage=batch_history_start timeframe=%s symbol_count=%s", candle_period, len(EXECUTION_SYMBOLS))
        histories = fetch_demo_historical_candles_batch(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
            symbols=EXECUTION_SYMBOLS, period=candle_period,
            count=200, timeout=25, authorized_accounts=accounts,
        )
        logger.info("M1_SCAN stage=batch_history_complete timeframe=%s returned_symbol_count=%s", candle_period, len(histories))
        history_call_counts = {}
        history_call_lock = threading.Lock()

        def fetch_history(**kwargs):
            symbol = str(kwargs.get("symbol", "")).upper()
            with history_call_lock:
                call_number = history_call_counts.get(symbol, 0)
                history_call_counts[symbol] = call_number + 1
            if call_number == 0:
                history = histories.get(symbol)
                if not isinstance(history, dict) or history.get("error"):
                    reason = history.get("error") if isinstance(history, dict) else "missing_batch_history"
                    raise CTraderAuthError(str(reason))
                return history
            return fetch_demo_historical_candles(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, timeout=25,
                authorized_accounts=accounts, **kwargs,
            )

        def fetch_quotes(**kwargs):
            return fetch_demo_spot_prices(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, timeout=25,
                authorized_accounts=accounts, **kwargs,
            )

        execution_enabled = (
            os.getenv("MODE", "DEMO").strip().upper() == "DEMO"
            and os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() != "true"
            and os.getenv("CANDLE_ENGINE_PRIMARY", "false").strip().lower() == "true"
            and os.getenv("ENABLE_CANDLE_DEMO_EXECUTION", "false").strip().lower() == "true"
            and candle_period == "M1"
            and os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() == "true"
            and (datetime.now(timezone.utc) + timedelta(hours=3)).weekday() < 5
            and not force_research_only
        )

        def execute_m1_signal(decision):
            if not execution_enabled:
                raise RuntimeError("M1 DEMO execution is disabled by configuration.")
            return execute_completed_candle(
                decision=decision,
                account_id=account_id,
                token_provider=lambda: access_token,
                db_connect=_connect,
                authorized_accounts=accounts,
                refresh_history=(
                    (lambda **kwargs: fetch_history(account_id=account_id, **kwargs))
                    if candle_period == "M1" else None
                ),
            )

        logger.info("M1_SCAN stage=scanner_start timeframe=%s", candle_period)
        result = run_m1_shadow_scan(
            account_id=account_id, fetch_history=fetch_history,
            fetch_quotes=fetch_quotes, connect=_connect,
            execute_signal=execute_m1_signal if execution_enabled else None,
            candle_period=candle_period,
        )
        logger.info("M1_SCAN stage=scanner_complete timeframe=%s evaluated=%s signals=%s", candle_period, result.get("evaluated_symbols"), result.get("signals"))
        result["execution_enabled"] = execution_enabled
        result["research_only"] = not execution_enabled
        return result
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        logger.exception("M1 DEMO shadow scan failed closed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="DEMO candle shadow scan could not be completed safely.") from exc



def _position_has_verified_stop_loss(position):
    """Require a finite, positive broker-reported stop-loss price."""
    if not isinstance(position, dict):
        return False
    try:
        stop_loss = float(position.get("stop_loss"))
    except (TypeError, ValueError, OverflowError):
        return False
    return isfinite(stop_loss) and stop_loss > 0


def _position_has_verified_protection(position):
    """Require finite, positive broker-reported stop-loss AND take-profit values."""
    if not _position_has_verified_stop_loss(position):
        return False
    try:
        take_profit = float(position.get("take_profit"))
    except (TypeError, ValueError, OverflowError):
        return False
    return isfinite(take_profit) and take_profit > 0


def _run_periodic_demo_order_reconciliation(account_id, *, interval_minutes=10):
    """Reconcile ambiguous DEMO intents from broker history at most every ten minutes."""
    if not isinstance(account_id, int) or account_id <= 0:
        return {"status": "SKIPPED", "reason": "verified_demo_account_missing"}
    lock_key = 2026122101
    with _connect() as lock_conn:
        # The session-level advisory lock must survive while broker I/O runs,
        # but an implicit transaction must not remain idle during that I/O.
        # Autocommit keeps the lock session-scoped without holding a DB transaction.
        lock_conn.autocommit = True
        acquired = lock_conn.execute(
            "SELECT pg_try_advisory_lock(%s)", (lock_key,)
        ).fetchone()[0]
        if not acquired:
            return {"status": "SKIPPED", "reason": "reconciliation_already_running"}
        try:
            lock_conn.execute("""
                CREATE TABLE IF NOT EXISTS demo_order_reconciliation_schedule (
                    id SMALLINT PRIMARY KEY CHECK (id = 1),
                    last_run_at TIMESTAMPTZ
                )
            """)
            lock_conn.execute("""
                INSERT INTO demo_order_reconciliation_schedule (id, last_run_at)
                VALUES (1, NULL) ON CONFLICT (id) DO NOTHING
            """)
            last_run = lock_conn.execute("""
                SELECT last_run_at FROM demo_order_reconciliation_schedule
                WHERE id = 1 FOR UPDATE
            """).fetchone()[0]
            if last_run is not None:
                elapsed = lock_conn.execute(
                    "SELECT EXTRACT(EPOCH FROM (NOW() - %s))", (last_run,)
                ).fetchone()[0]
                if float(elapsed) < interval_minutes * 60:
                    return {"status": "SKIPPED", "reason": "interval_not_due"}
            lock_conn.execute("""
                UPDATE demo_order_reconciliation_schedule
                SET last_run_at = NOW() WHERE id = 1
            """)
            with _connect() as conn:
                intents = conn.execute("""
                    SELECT client_order_id, signal_key, state, order_id,
                           position_id, result_json, created_at
                    FROM demo_order_intents
                    WHERE account_id = %s
                      AND state IN ('SENT','ACCEPTED','FILLED_UNVERIFIED','PARTIAL','UNKNOWN','PROTECTED','CLOSED')
                      AND (state <> 'CLOSED' OR result_json->>'realized_pnl_status' IS DISTINCT FROM 'COMPLETE')
                    ORDER BY created_at ASC
                """, (account_id,)).fetchall()
            if not intents:
                return {"status": "COMPLETE", "checked": 0, "updated": 0}

            with _connect() as conn:
                credentials = conn.execute("""
                    SELECT access_token_enc, refresh_token_enc, expires_at
                    FROM ctrader_credentials WHERE id = 1
                """).fetchone()
            if not credentials:
                return {"status": "UNAVAILABLE", "reason": "credentials_missing"}
            access_enc, refresh_enc, expires_at = credentials
            cipher = _cipher()
            access_token = cipher.decrypt(access_enc.encode("ascii")).decode("utf-8")
            refresh_token = cipher.decrypt(refresh_enc.encode("ascii")).decode("utf-8")
            expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
            if expiry <= datetime.now(timezone.utc) + timedelta(minutes=5):
                tokens = refresh_access_token(
                    client_id=_required("CTRADER_CLIENT_ID"),
                    client_secret=_required("CTRADER_CLIENT_SECRET"),
                    refresh_token=refresh_token,
                )
                access_token, refresh_token = tokens.access_token, tokens.refresh_token
                expiry = datetime.now(timezone.utc) + timedelta(seconds=tokens.expires_in)
                with _connect() as conn:
                    conn.execute("""
                        UPDATE ctrader_credentials
                        SET access_token_enc=%s, refresh_token_enc=%s, token_type=%s,
                            expires_at=%s, updated_at=NOW()
                        WHERE id=1
                    """, (
                        cipher.encrypt(access_token.encode()).decode(),
                        cipher.encrypt(refresh_token.encode()).decode(),
                        tokens.token_type, expiry,
                    ))

            client_id = _required("CTRADER_CLIENT_ID")
            client_secret = _required("CTRADER_CLIENT_SECRET")
            oldest = min(row[6] for row in intents)
            oldest = oldest if oldest.tzinfo else oldest.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            history_start = max(oldest.timestamp() - 60, now.timestamp() - 7 * 86400)
            from_ms, to_ms = int(history_start * 1000), int(now.timestamp() * 1000)
            orders_response = fetch_demo_order_history(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                from_timestamp=from_ms, to_timestamp=to_ms,
            )
            if bool(getattr(orders_response, "hasMore", False)):
                return {"status": "INCOMPLETE", "reason": "broker_order_history_has_more",
                        "checked": len(intents), "updated": 0}
            account = fetch_demo_account_state(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
            )
            utc_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            deals_history = fetch_demo_daily_history(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                from_timestamp=int(history_start * 1000),
                to_timestamp=to_ms,
            )
            orders_by_client = {
                str(getattr(order, "clientOrderId", "") or ""): order
                for order in getattr(orders_response, "order", [])
                if str(getattr(order, "clientOrderId", "") or "")
            }
            closed_volume_by_position = {}
            deal_pnl_by_position = {}
            broker_deals = deals_history.get("deals")
            if not bool(getattr(broker_deals, "hasMore", False)):
                deal_rows = list(getattr(broker_deals, "deal", []))
                try:
                    deal_pnl_by_position = aggregate_position_deal_pnl(deal_rows)
                except (TypeError, ValueError):
                    logger.exception("DEMO reconciliation could not aggregate complete deal PnL")
                for deal in deal_rows:
                    try:
                        if deal.HasField("closePositionDetail"):
                            detail = deal.closePositionDetail
                            position_id = int(
                                getattr(detail, "positionId", 0)
                                or getattr(deal, "positionId", 0)
                            )
                            closed_volume = int(
                                getattr(detail, "closedVolume", 0)
                                or getattr(deal, "filledVolume", 0)
                            )
                            if position_id > 0 and closed_volume > 0:
                                closed_volume_by_position[position_id] = (
                                    closed_volume_by_position.get(position_id, 0) + closed_volume
                                )
                    except (AttributeError, TypeError, ValueError):
                        continue

            updated = 0
            for client_order_id, signal_key, current_state, old_order_id, old_position_id, old_details, created_at in intents:
                order = orders_by_client.get(str(client_order_id))
                if order is None:
                    continue
                status = int(getattr(order, "orderStatus", 0) or 0)
                order_id = int(getattr(order, "orderId", 0) or 0) or None
                trade = getattr(order, "tradeData", None)
                symbol_id = int(getattr(trade, "symbolId", 0) or 0) if trade is not None else 0
                side_code = int(getattr(trade, "tradeSide", 0) or 0) if trade is not None else 0
                side = "BUY" if side_code == 1 else "SELL" if side_code == 2 else None
                requested_volume = int(getattr(trade, "volume", 0) or 0) if trade is not None else 0
                executed_volume = int(getattr(order, "executedVolume", 0) or 0)
                position_id = int(getattr(order, "positionId", 0) or 0) or old_position_id
                details = {
                    "broker_reconciliation_complete": True,
                    "reconciled_from_broker_history": True,
                    "reconciled_at": now.isoformat(),
                    "broker_order_status": status,
                    "order_id": order_id,
                    "position_id": position_id,
                    "symbol_id": symbol_id or None,
                    "side": side,
                    "requested_volume": requested_volume or None,
                    "executed_volume": executed_volume or None,
                    "orders_submitted": True,
                }
                target = None
                if status == 1:
                    target = "ACCEPTED"
                elif status == 3 and executed_volume <= 0:
                    target = "REJECTED"
                    details["orders_submitted"] = True
                elif status == 6 or (0 < executed_volume < requested_volume):
                    target = "PARTIAL"
                elif status == 2:
                    target = "FILLED_UNVERIFIED"
                    positions = [
                        p for p in account.get("open_positions", [])
                        if symbol_id and p.get("symbol_id") == symbol_id
                        and (side is None or p.get("side") == side)
                        and (not executed_volume or p.get("volume_protocol_units") == executed_volume)
                    ]
                    if position_id:
                        positions = [p for p in positions if p.get("position_id") == position_id]
                    if len(positions) == 1:
                        position = positions[0]
                        position_id = position["position_id"]
                        details["position_id"] = position_id
                        details["protection_verified"] = _position_has_verified_protection(position)
                        if details["protection_verified"]:
                            target = "PROTECTED"
                        else:
                            # A broker-confirmed fill without BOTH protective levels
                            # must not remain exposed. Close only the single position
                            # matched by broker order identity, symbol, side and volume.
                            details["protection_failure_detected"] = True
                            details["protection_failure_reason"] = "missing_or_invalid_stop_loss_or_take_profit"
                            prior_close_attempted = (
                                isinstance(old_details, dict)
                                and old_details.get("unprotected_position_close_attempted") is True
                            )
                            if prior_close_attempted:
                                details["unprotected_position_close_attempted"] = True
                                prior_close_result = old_details.get("unprotected_position_close_result")
                                if (isinstance(prior_close_result, dict)
                                        and prior_close_result.get("status") != "RISK_EXIT_CONFIRMED"):
                                    prior_close_result = {
                                        **prior_close_result,
                                        "requires_manual_intervention": True,
                                        **({"position_remains_open": True}
                                           if prior_close_result.get("status") == "NOT_SENT"
                                           and prior_close_result.get("orders_submitted") is False else {}),
                                    }
                                details["unprotected_position_close_result"] = prior_close_result
                                details["requires_manual_intervention"] = True
                                target = "UNKNOWN"
                            else:
                                # Persist the one-shot marker BEFORE network I/O so a
                                # timeout/restart cannot blindly submit a second close.
                                with _connect() as conn:
                                    conn.execute("""
                                        UPDATE demo_order_intents
                                        SET result_json = result_json || %s::jsonb,
                                            updated_at = NOW()
                                        WHERE account_id = %s AND client_order_id = %s
                                    """, (
                                        json.dumps({
                                            "unprotected_position_close_attempted": True,
                                            "unprotected_position_close_started_at": now.isoformat(),
                                        }),
                                        account_id, client_order_id,
                                    ))
                            if not prior_close_attempted:
                                try:
                                    close_volume = int(position.get("volume_protocol_units") or 0)
                                    if close_volume <= 0:
                                        raise ValueError("matched_position_volume_invalid")
                                    close_result = close_demo_position_for_profit(
                                        client_id=client_id,
                                        client_secret=client_secret,
                                        access_token=access_token,
                                        account_id=account_id,
                                        target_position_id=int(position_id),
                                        target_volume=close_volume,
                                    )
                                    if close_result.get("status") != "RISK_EXIT_CONFIRMED":
                                        close_result = {
                                            **close_result,
                                            "requires_manual_intervention": True,
                                            **({"position_remains_open": True}
                                               if close_result.get("status") == "NOT_SENT"
                                               and close_result.get("orders_submitted") is False else {}),
                                        }
                                    details["unprotected_position_close_result"] = close_result
                                    details["unprotected_position_close_attempted"] = True
                                    details["requires_manual_intervention"] = (
                                        close_result.get("status") != "RISK_EXIT_CONFIRMED"
                                    )
                                    # A confirmed close still needs broker deal-history
                                    # volume evidence before the ledger can become CLOSED.
                                    target = "UNKNOWN"
                                    logger.warning(
                                        "DEMO reconciliation found unprotected filled position; close_status=%s stage=%s broker_error=%s transport_error=%s position_id=%s",
                                        close_result.get("status"), close_result.get("stage"),
                                        close_result.get("broker_error"),
                                        close_result.get("transport_error_type"), position_id,
                                    )
                                except Exception as close_exc:
                                    # The one-shot marker was persisted before the call;
                                    # never blindly repeat a close after an uncertain result.
                                    details["unprotected_position_close_attempted"] = True
                                    details["unprotected_position_close_error"] = type(close_exc).__name__
                                    details["requires_manual_intervention"] = True
                                    target = "UNKNOWN"
                                    logger.exception(
                                        "Could not safely close unprotected DEMO position; position_id=%s",
                                        position_id,
                                    )
                    elif (position_id and closed_volume_by_position.get(position_id, 0)
                          >= (executed_volume or requested_volume or 1)):
                        target = "CLOSED"
                        details["broker_close_deal_confirmed"] = True
                        details["broker_confirmed_closed_volume"] = closed_volume_by_position[position_id]
                if target == "CLOSED" and position_id:
                    pnl = deal_pnl_by_position.get(int(position_id))
                    expected_closed_volume = executed_volume or requested_volume or 1
                    if (created_at.timestamp() >= history_start
                            and isinstance(pnl, dict) and pnl.get("status") == "COMPLETE"
                            and int(pnl.get("closed_volume", 0) or 0) >= expected_closed_volume
                            and closed_volume_by_position.get(int(position_id), 0) >= expected_closed_volume):
                        details.update({
                            "status": "CLOSED",
                            "realized_pnl_status": "COMPLETE",
                            "realized_pnl_account_currency": pnl["net_profit"],
                            "realized_gross_profit_account_currency": pnl["gross_profit"],
                            "realized_swap_account_currency": pnl["swap"],
                            "realized_commission_account_currency": pnl["commission"],
                            "realized_pnl_conversion_fee_account_currency": pnl["pnl_conversion_fee"],
                            "realized_pnl_deal_ids": pnl["deal_ids"],
                            "realized_pnl_recorded_at": now.isoformat(),
                        })
                    else:
                        details["realized_pnl_status"] = "INCOMPLETE"
                already_terminal = target == current_state and target != "UNKNOWN"
                pnl_backfill_needed = (
                    current_state == "CLOSED" and target == "CLOSED"
                    and details.get("realized_pnl_status") == "COMPLETE"
                    and (not isinstance(old_details, dict)
                         or old_details.get("realized_pnl_status") != "COMPLETE")
                )
                if (target is None or (already_terminal and not pnl_backfill_needed)
                        or (current_state == "PROTECTED" and target == "FILLED_UNVERIFIED")):
                    continue
                if current_state == "CLOSED" and target == "CLOSED" and pnl_backfill_needed:
                    with _connect() as conn:
                        merge_order_intent_reconciliation(
                            conn, account_id=account_id,
                            client_order_id=client_order_id, details=details,
                        )
                    updated += 1
                    continue
                if target == current_state == "UNKNOWN":
                    with _connect() as conn:
                        merge_order_intent_reconciliation(
                            conn, account_id=account_id,
                            client_order_id=client_order_id, details=details,
                        )
                    updated += 1
                    continue
                with _connect() as conn:
                    if current_state in {"UNKNOWN", "SENT", "ACCEPTED"} and target == "PROTECTED":
                        transition_order_intent(
                            conn, account_id=account_id, client_order_id=client_order_id,
                            target_state="FILLED_UNVERIFIED", details=details,
                        )
                        transition_order_intent(
                            conn, account_id=account_id, client_order_id=client_order_id,
                            target_state="PROTECTED", details=details,
                        )
                    elif current_state in {"UNKNOWN", "SENT", "ACCEPTED"} and target == "CLOSED":
                        transition_order_intent(
                            conn, account_id=account_id, client_order_id=client_order_id,
                            target_state="FILLED_UNVERIFIED", details=details,
                        )
                        transition_order_intent(
                            conn, account_id=account_id, client_order_id=client_order_id,
                            target_state="CLOSED", details=details,
                        )
                    else:
                        transition_order_intent(
                            conn, account_id=account_id, client_order_id=client_order_id,
                            target_state=target, details=details,
                        )
                updated += 1
            return {
                "status": "COMPLETE", "checked": len(intents), "updated": updated,
                "broker_history_complete": True,
            }
        except Exception as exc:
            logger.exception(
                "Periodic DEMO order reconciliation failed; exception_type=%s",
                type(exc).__name__,
            )
            return {"status": "UNAVAILABLE", "reason": type(exc).__name__}
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (lock_key,))


def _should_run_mtf_demo_fallback(m1_result, gate, unresolved_intents, *, enabled, fallback_symbol=None):
    """Gate MTF fallback; legacy callers without a symbol remain conservative.

    The live scan passes a selected fallback_symbol and therefore applies
    symbol-scoped blocking. Older callers/tests that omit it cannot establish
    which instrument is being considered, so retain the safe account-wide
    ambiguity check rather than treating an unknown symbol as unblocked.
    """
    if fallback_symbol is None:
        if not isinstance(m1_result, dict):
            return False
        # Legacy callers have no candidate symbol to apply the new scoped
        # policy to. Permit zero signals, or a complete set of definitively
        # terminal M1 outcomes; missing/ambiguous outcomes remain blocked.
        try:
            signal_count = int(m1_result.get("signals", -1))
        except (TypeError, ValueError):
            return False
        decisions = [
            item for item in m1_result.get("decisions", [])
            if isinstance(item, dict)
            and item.get("signal") in {"BUY", "SELL"}
            and not item.get("duplicate")
        ]
        if signal_count < 0 or (signal_count > 0 and len(decisions) != signal_count):
            return False
        for decision in decisions:
            if not isinstance(decision, dict) or decision.get("signal") not in {"BUY", "SELL"}:
                continue
            if decision.get("duplicate"):
                continue
            execution = decision.get("execution")
            if not isinstance(execution, dict):
                continue
            submitted = execution.get("orders_submitted")
            status = str(execution.get("status") or "").upper()
            if submitted is None or (submitted is True and status != "REJECTED"):
                return False
        fallback_symbol = "LEGACY_UNSPECIFIED"
    return should_run_mtf_fallback(
        m1_result, gate, enabled=enabled, fallback_symbol=fallback_symbol,
    )


def _profit_manager_scan_gate(result):
    """Only permit M1 DEMO entry execution after profit protection is healthy."""
    if not isinstance(result, dict):
        return "BLOCK"
    status = result.get("status")
    if status == "DISABLED":
        return "RESEARCH_ONLY"
    if status == "PROFIT_MANAGER_MONITORED":
        return "ALLOW_DEMO"
    if status in {"PROFIT_EXIT_CONFIRMED", "RISK_EXIT_CONFIRMED"}:
        exit_result = result.get("result")
        if isinstance(exit_result, dict) and exit_result.get("status") == status:
            return "ALLOW_DEMO"
    return "BLOCK"


def _run_profit_manager_tick(x_start_key):
    """Reuse the same protected manager path used by the five-minute scheduler."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/ctrader/profit-manager-tick",
        "raw_path": b"/ctrader/profit-manager-tick",
        "query_string": b"",
        "headers": [(b"host", b"localhost")],
        "client": ("127.0.0.1", 12345),
        "server": ("localhost", 443),
    }
    return ctrader_autonomous_demo_tick(Request(scope), x_start_key)


def _reconcile_before_profit_manager_gate(manager_result):
    """Reconcile broker intents independently of entry/exit manager enablement."""
    account_id = manager_result.get("account_id") if isinstance(manager_result, dict) else None
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        # A disabled profit manager deliberately returns no account ID. Recover
        # the sole account already recorded by the DEMO order ledger; the
        # reconciliation routine still re-verifies its DEMO classification
        # against cTrader before reading broker history.
        try:
            with _connect() as conn:
                rows = conn.execute("""
                    SELECT DISTINCT account_id
                    FROM demo_order_intents
                    WHERE state IN ('SENT','ACCEPTED','FILLED_UNVERIFIED','PARTIAL','UNKNOWN','PROTECTED')
                       OR (state = 'CLOSED'
                           AND result_json->>'realized_pnl_status' IS DISTINCT FROM 'COMPLETE')
                    ORDER BY account_id
                """).fetchall()
            account_ids = sorted({
                int(row[0]) for row in rows
                if row and not isinstance(row[0], bool) and int(row[0]) > 0
            })
        except Exception:
            logger.exception("M1_WORKER_SCAN stage=order_reconciliation_account_lookup_failed")
            return {"status": "ERROR", "reason": "account_lookup_failed", "updated": 0}
        if len(account_ids) != 1:
            return {
                "status": "SKIPPED",
                "reason": "verified_demo_account_id_missing_or_ambiguous",
                "updated": 0,
            }
        account_id = account_ids[0]

    try:
        result = _run_periodic_demo_order_reconciliation(account_id)
    except Exception:
        logger.exception(
            "M1_WORKER_SCAN stage=order_reconciliation_failed account_id=%s",
            account_id,
        )
        return {"status": "ERROR", "reason": "reconciliation_failed", "updated": 0}
    logger.info(
        "M1_WORKER_SCAN stage=order_reconciliation status=%s updated=%s account_id=%s",
        result.get("status"), result.get("updated", 0), account_id,
    )
    return result


@app.post("/ctrader/m1-shadow-scan", status_code=202)
def ctrader_m1_shadow_scan(x_start_key: str | None = Header(default=None)):
    """Return immediately and detach the long broker scan from the HTTP request lifecycle."""
    _require_start_key(x_start_key)
    # FastAPI BackgroundTasks run inside the response-serving process lifecycle.
    # Dispatch a daemon worker explicitly so a short-lived proxy/request cannot
    # interrupt broker I/O after the 202 acknowledgement. The worker's own
    # locks still serialize profit protection and the full M1 scan independently.
    with _connect() as request_conn:
        request_conn.execute("SELECT pg_advisory_xact_lock(%s)", (M1_SCAN_QUEUE_ADVISORY_LOCK_KEY,))
        request_row = request_conn.execute("""
            INSERT INTO m1_scan_requests (status)
            VALUES ('queued')
            ON CONFLICT DO NOTHING
            RETURNING id
        """).fetchone()
        if request_row:
            request_id = int(request_row[0])
            coalesced = False
        else:
            queued_row = request_conn.execute(
                "SELECT id FROM m1_scan_requests WHERE status='queued' ORDER BY requested_at LIMIT 1"
            ).fetchone()
            if not queued_row:
                raise HTTPException(status_code=503, detail="M1 scan queue could not accept the request.")
            request_id = int(queued_row[0])
            coalesced = True
    worker = threading.Thread(
        target=_run_m1_shadow_scan_background,
        args=(x_start_key,),
        name="m1-shadow-scan",
        daemon=True,
    )
    try:
        worker.start()
    except RuntimeError as exc:
        logger.exception("M1_WORKER_SCAN stage=thread_start_failed")
        raise HTTPException(status_code=503, detail="M1 scan worker could not be started; request remains queued.") from exc
    logger.info("M1_WORKER_SCAN stage=thread_dispatched request_id=%s coalesced=%s", request_id, coalesced)
    return {
        "mode": "DEMO", "status": "M1_SCAN_ACCEPTED", "accepted": True,
        "request_id": request_id, "coalesced": coalesced,
        "profit_manager_scheduled": True, "live_trading_enabled": False,
    }


def _claim_m1_scan_request():
    """Claim one durable M1 request; recover only after its market-data lease expires."""
    with _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (M1_SCAN_QUEUE_ADVISORY_LOCK_KEY,))
        conn.execute("""
            UPDATE m1_scan_requests SET status='failed',
                error_code='retry_budget_exhausted', completed_at=NOW()
            WHERE status='queued' AND attempts >= 5
        """)
        stale = conn.execute("""
            SELECT id FROM m1_scan_requests AS stale
            WHERE stale.status='running'
              AND stale.started_at < NOW() - INTERVAL '5 minutes'
              AND NOT EXISTS (
                  SELECT 1 FROM market_data_scan_leases
                  WHERE lease_until > NOW()
              )
            ORDER BY stale.started_at, stale.id
            FOR UPDATE SKIP LOCKED LIMIT 1
        """).fetchone()
        if stale:
            pending = conn.execute(
                "SELECT id FROM m1_scan_requests WHERE status='queued' LIMIT 1"
            ).fetchone()
            if pending:
                conn.execute("""
                    UPDATE m1_scan_requests
                    SET status='completed', completed_at=NOW(),
                        started_at=NULL, error_code='worker_interrupted_coalesced'
                    WHERE id=%s AND status='running'
                """, (stale[0],))
            else:
                conn.execute("""
                    UPDATE m1_scan_requests
                    SET status='queued', completed_at=NULL,
                        started_at=NULL, error_code='worker_interrupted',
                        requested_at=NOW()
                    WHERE id=%s AND status='running'
                """, (stale[0],))
        queued = conn.execute("""
            SELECT id, attempts FROM m1_scan_requests
            WHERE status='queued' AND attempts < 5
            ORDER BY requested_at, id
            FOR UPDATE SKIP LOCKED LIMIT 1
        """).fetchone()
        if not queued:
            return None
        return conn.execute("""
            UPDATE m1_scan_requests
            SET status='running', attempts=attempts+1,
                started_at=NOW(), error_code=NULL
            WHERE id=%s AND status='queued'
            RETURNING id, attempts
        """, (queued[0],)).fetchone()


def _finish_m1_scan_request(request_id, *, result=None, error_code=None, retry=False):
    """Persist outcome; transient failures remain queued for the next trigger."""
    if retry:
        with _connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (M1_SCAN_QUEUE_ADVISORY_LOCK_KEY,))
            conn.execute("""
                UPDATE m1_scan_requests AS request
                SET status=CASE
                    WHEN EXISTS (
                        SELECT 1 FROM m1_scan_requests queued
                        WHERE queued.status='queued' AND queued.id <> request.id
                    ) THEN 'completed'
                    WHEN attempts < 5 THEN 'queued'
                    ELSE 'failed'
                END,
                    completed_at=CASE WHEN attempts >= 5 OR EXISTS (
                        SELECT 1 FROM m1_scan_requests queued
                        WHERE queued.status='queued' AND queued.id <> request.id
                    ) THEN NOW() ELSE completed_at END,
                    requested_at=NOW(), started_at=NULL,
                    error_code=CASE WHEN EXISTS (
                        SELECT 1 FROM m1_scan_requests queued
                        WHERE queued.status='queued' AND queued.id <> request.id
                    ) THEN 'retry_coalesced_into_pending_request' ELSE %s END
                WHERE id=%s AND status='running'
            """, (str(error_code or "worker_retry")[:100], request_id))
        return
    with _connect() as conn:
        conn.execute("""
            UPDATE m1_scan_requests
            SET status='completed', completed_at=NOW(),
                result_json=%s::jsonb, error_code=%s
            WHERE id=%s AND status='running'
        """, (
            json.dumps(_research_json_safe(result or {}), allow_nan=False),
            str(error_code)[:100] if error_code else None,
            request_id,
        ))


def _run_m1_shadow_scan_background(x_start_key: str) -> None:
    """Run protection first, then consume a durable, coalesced M1 scan request."""
    if not _PROFIT_MANAGER_LOCK.acquire(blocking=False):
        logger.info("M1_WORKER_SCAN stage=profit_manager_skipped reason=already_running")
        return
    try:
        logger.info("M1_WORKER_SCAN stage=profit_manager_start")
        manager_result = _run_profit_manager_tick(x_start_key)
        reconciliation_result = _reconcile_before_profit_manager_gate(manager_result)
    except Exception:
        logger.exception("M1_WORKER_SCAN stage=profit_manager_failed; queued scan retained")
        return
    finally:
        _PROFIT_MANAGER_LOCK.release()

    # Do not claim a pending request until the single-scan lock is available.
    if not _M1_BACKGROUND_LOCK.acquire(blocking=False):
        logger.info("M1_WORKER_SCAN stage=scan_waiting reason=already_running")
        return
    request = None
    try:
        request = _claim_m1_scan_request()
        if not request:
            logger.info("M1_WORKER_SCAN stage=no_pending_request")
            return
        request_id, attempt = int(request[0]), int(request[1])
        logger.info("M1_WORKER_SCAN stage=request_claimed request_id=%s attempt=%s", request_id, attempt)
        try:
            result = _run_m1_shadow_scan_job(
                x_start_key,
                manager_result=manager_result,
                reconciliation_result=reconciliation_result,
            )
            if isinstance(result, dict) and result.get("status") == "M1_SCAN_SKIPPED_ALREADY_RUNNING":
                _finish_m1_scan_request(
                    request_id, error_code="market_data_lease_unavailable", retry=True,
                )
                logger.info("M1_WORKER_SCAN stage=request_requeued request_id=%s", request_id)
            else:
                _finish_m1_scan_request(request_id, result=result)
                logger.info("M1_WORKER_SCAN stage=request_completed request_id=%s", request_id)
        except RuntimeError as exc:
            if str(exc) == "m1_scanner_market_data_lease_lost":
                logger.info(
                    "M1_WORKER_SCAN stage=yielded_to_research request_id=%s",
                    request_id,
                )
                _finish_m1_scan_request(
                    request_id, error_code="yielded_to_research", retry=True,
                )
            else:
                logger.exception("M1_WORKER_SCAN stage=background_failed request_id=%s", request_id)
                _finish_m1_scan_request(
                    request_id, error_code=type(exc).__name__, retry=True,
                )
        except Exception as exc:
            logger.exception("M1_WORKER_SCAN stage=background_failed request_id=%s", request_id)
            _finish_m1_scan_request(
                request_id, error_code=type(exc).__name__, retry=True,
            )
    finally:
        _M1_BACKGROUND_LOCK.release()


def _run_m1_shadow_scan_job(
    x_start_key: str, *, manager_result: dict, reconciliation_result: dict,
):
    """Run M1 and scheduled M5/M15 research scans after profit protection."""
    _require_start_key(x_start_key)
    logger.info("M1_WORKER_SCAN stage=request_authenticated")
    gate = _profit_manager_scan_gate(manager_result)
    logger.info("M1_WORKER_SCAN stage=profit_manager_complete gate=%s status=%s", gate, manager_result.get("status") if isinstance(manager_result, dict) else "INVALID_RESULT")
    if gate == "BLOCK":
        return {
            "mode": "DEMO", "status": "PROFIT_MANAGER_BLOCKED",
            "profit_manager": manager_result,
            "order_reconciliation": reconciliation_result,
            "orders_submitted": (
                bool(manager_result.get("orders_submitted", False))
                if isinstance(manager_result, dict) else False
            ),
            "live_trading_enabled": False,
            "entry_scan_started": False,
        }

    # Keep only one full M1 scan active across Render instances. The
    # Cloudflare trigger runs every minute; a slow seven-pair scan must not
    # create a queue of overlapping cTrader sessions.
    logger.info("M1_WORKER_SCAN stage=market_data_lease_start")
    with _connect() as scan_lock_conn:
        scan_lock_conn.autocommit = True
        lease_owner = uuid4().hex
        if not _acquire_market_data_lease(
            lease_owner, wait_seconds=MARKET_DATA_RESEARCH_WAIT_SECONDS,
            yield_to_research=True,
        ):
            return {
                "mode": "DEMO", "status": "M1_SCAN_SKIPPED_ALREADY_RUNNING",
                "profit_manager": manager_result,
                "profit_manager_gate": gate,
                "orders_submitted": bool(manager_result.get("orders_submitted", False)),
                "live_trading_enabled": False,
                "entry_scan_started": False,
            }
        lease_stop = threading.Event()
        lease_lost = threading.Event()
        lease_thread = threading.Thread(
            target=_market_data_lease_heartbeat,
            args=(lease_owner, lease_stop, lease_lost, "m1_scanner"),
            name=f"market-data-lease-m1-{lease_owner[:8]}",
            daemon=True,
        )
        lease_thread.start()
        logger.info("M1_WORKER_SCAN stage=market_data_lease_acquired")
        try:
            # Snapshot PostgreSQL time before the M1 broker calls. M1 can take
            # long enough to cross a minute boundary; scheduling from the start
            # keeps a due M5/M15 scan from being skipped.
            schedule_now = scan_lock_conn.execute("SELECT NOW()").fetchone()[0]
            unresolved_intents = count_unresolved_order_intents(scan_lock_conn)
            previous_rows = scan_lock_conn.execute("""
                SELECT strategy_version, MAX(created_at)
                FROM candle_shadow_decisions
                WHERE strategy_version IN (
                    'single-candle-impulse-0.1-M5',
                    'single-candle-impulse-0.1-M15',
                    'single-candle-impulse-0.1-H1'
                )
                GROUP BY strategy_version
            """).fetchall()
            last_scanned_at = {
                strategy_version.rsplit("-", 1)[-1]: scanned_at
                for strategy_version, scanned_at in previous_rows
            }
            due_periods = [] if _research_runs_paused() else due_research_timeframes(schedule_now, last_scanned_at)
            logger.info("M1_WORKER_SCAN stage=schedule_ready due_periods=%s research_paused=%s unresolved_intents=%s", due_periods, _research_runs_paused(), unresolved_intents)
            # An unresolved intent is isolated to its symbol by the execution
            # ledger. Do not suppress valid signals on every other FX pair.
            force_research_only = gate == "RESEARCH_ONLY"
            logger.info("M1_WORKER_SCAN stage=m1_scan_start research_only=%s", force_research_only)
            result = _run_ctrader_candle_shadow_scan(
                x_start_key, "M1", force_research_only=force_research_only,
            )
            _assert_market_data_lease(lease_lost, "m1_scanner")
            logger.info("M1_WORKER_SCAN stage=m1_scan_complete evaluated=%s signals=%s", result.get("evaluated_symbols"), result.get("signals"))

            # Keep MTF directional learning alive while the profit/risk gate
            # pauses order submission. This path only evaluates broker data
            # and writes paired forward observations; it never submits orders.
            mtf_research_result = None
            if gate == "RESEARCH_ONLY":
                research_tick = int(datetime.now(timezone.utc).timestamp() // 60)
                research_symbol = select_mtf_fallback_symbol(result, research_tick)
                if research_symbol:
                    try:
                        research_account_id = manager_result.get("account_id")
                        if research_account_id is None:
                            research_account_id = next(
                                (
                                    item.get("account_id")
                                    for item in result.get("decisions", [])
                                    if isinstance(item, dict) and item.get("account_id") is not None
                                ),
                                None,
                            )
                        if research_account_id is None:
                            raise RuntimeError("Verified DEMO account ID is unavailable for MTF research.")
                        mtf_research_result = ctrader_demo_candidate(
                            account_id=int(research_account_id),
                            symbol=research_symbol,
                            research_only=True,
                            x_start_key=x_start_key,
                        )
                        mtf_research_result = {
                            "status": "RESEARCH_RECORDED",
                            "symbol": research_symbol,
                            "read_only": True,
                            "orders_submitted": False,
                            "candidate": mtf_research_result.get("candidate"),
                        }
                    except Exception as exc:
                        logger.exception(
                            "M1_WORKER_SCAN stage=mtf_research_only_failed symbol=%s",
                            research_symbol,
                        )
                        mtf_research_result = {
                            "status": "RESEARCH_ERROR",
                            "symbol": research_symbol,
                            "reason": type(exc).__name__,
                            "orders_submitted": False,
                        }
                result["mtf_research_only"] = mtf_research_result
            result["profit_manager"] = manager_result
            result["profit_manager_gate"] = gate
            result["unresolved_order_intents"] = unresolved_intents
            result["order_reconciliation"] = reconciliation_result

            # M1 remains primary. If it produces no entry signal, allow one
            # rotating MTF candidate through the same DEMO risk pipeline.
            # Ambiguous intents are isolated by symbol inside each executor;
            # they must not disable unrelated pairs account-wide.
            mtf_fallback_result = None
            mtf_fallback_enabled = (
                os.getenv("ENABLE_MTF_DEMO_FALLBACK", "false").strip().lower() == "true"
            )
            fallback_tick = int(datetime.now(timezone.utc).timestamp() // 60)
            fallback_symbol = select_mtf_fallback_symbol(result, fallback_tick)
            if _should_run_mtf_demo_fallback(
                result, gate, unresolved_intents, enabled=mtf_fallback_enabled,
                fallback_symbol=fallback_symbol,
            ):
                _assert_market_data_lease(lease_lost, "m1_scanner")
                logger.info(
                    "M1_WORKER_SCAN stage=mtf_fallback_start symbol=%s",
                    fallback_symbol,
                )
                try:
                    fallback_account_id = manager_result.get("account_id")
                    if fallback_account_id is None:
                        fallback_account_id = next(
                            (
                                item.get("account_id")
                                for item in result.get("decisions", [])
                                if isinstance(item, dict) and item.get("account_id") is not None
                            ),
                            None,
                        )
                    if fallback_account_id is None:
                        raise RuntimeError("Verified DEMO account ID is missing from the scan snapshot.")
                    mtf_fallback_result = ctrader_execute_demo_candidate(
                        account_id=int(fallback_account_id),
                        symbol=fallback_symbol,
                        x_start_key=x_start_key,
                    )
                except HTTPException as exc:
                    mtf_fallback_result = {
                        "status": "BLOCKED", "symbol": fallback_symbol,
                        "http_status": exc.status_code,
                        "reason": str(exc.detail)[:240],
                        "orders_submitted": False,
                    }
                except Exception as exc:
                    logger.exception(
                        "M1_WORKER_SCAN stage=mtf_fallback_failed symbol=%s",
                        fallback_symbol,
                    )
                    mtf_fallback_result = {
                        "status": "UNKNOWN", "symbol": fallback_symbol,
                        "reason": type(exc).__name__,
                        "orders_submitted": None,
                        "retry_allowed": False,
                    }
                result["mtf_fallback"] = mtf_fallback_result
                logger.info(
                    "M1_WORKER_SCAN stage=mtf_fallback_complete symbol=%s status=%s submitted=%s",
                    fallback_symbol, mtf_fallback_result.get("status"),
                    mtf_fallback_result.get("orders_submitted"),
                )

            # Persist every fallback decision, including disabled/skipped paths.
            # This makes a zero-trade scan diagnosable without exposing credentials.
            try:
                raw_signals = result.get("signals", 0)
                try:
                    m1_signal_count = int(raw_signals)
                except (TypeError, ValueError):
                    m1_signal_count = -1
                fallback_should_run = _should_run_mtf_demo_fallback(
                    result, gate, unresolved_intents, enabled=mtf_fallback_enabled,
                    fallback_symbol=fallback_symbol,
                )
                if not mtf_fallback_enabled:
                    fallback_audit_status = "SKIPPED_DISABLED"
                    fallback_audit_reason = "ENABLE_MTF_DEMO_FALLBACK is false"
                elif gate != "ALLOW_DEMO":
                    fallback_audit_status = "SKIPPED_GATE"
                    fallback_audit_reason = "profit_manager_gate_not_allow_demo"
                elif fallback_should_run and isinstance(mtf_fallback_result, dict):
                    fallback_audit_status = str(mtf_fallback_result.get("status") or "UNKNOWN")[:48]
                    fallback_audit_reason = str(
                        mtf_fallback_result.get("reason")
                        or "; ".join(mtf_fallback_result.get("reasons", [])[:4])
                        or ""
                    )[:500]
                elif m1_signal_count == 0:
                    fallback_audit_status = "SKIPPED_INVALID_SCAN"
                    fallback_audit_reason = "M1 scan result failed fallback eligibility validation"
                elif m1_signal_count > 0 and fallback_symbol is None:
                    fallback_audit_status = "SKIPPED_NO_UNBLOCKED_FALLBACK_SYMBOL"
                    fallback_audit_reason = "All configured execution symbols have a filled or ambiguous M1 outcome in this cycle"
                elif m1_signal_count > 0:
                    fallback_audit_status = "SKIPPED_INVALID_SCAN"
                    fallback_audit_reason = "Fallback eligibility validation failed"
                else:
                    fallback_audit_status = "UNKNOWN"
                    fallback_audit_reason = "M1 signal count unavailable"
                with _connect() as audit_conn:
                    audit_conn.execute("""
                        INSERT INTO mtf_fallback_runs
                            (enabled, profit_manager_gate, unresolved_intents,
                             m1_signals, selected_symbol, status, reason,
                             orders_submitted, scan_snapshot)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    """, (
                        mtf_fallback_enabled, str(gate), int(unresolved_intents),
                        m1_signal_count,
                        mtf_fallback_result.get("symbol") if isinstance(mtf_fallback_result, dict)
                        else (fallback_symbol if fallback_should_run else None),
                        fallback_audit_status, fallback_audit_reason,
                        mtf_fallback_result.get("orders_submitted")
                        if isinstance(mtf_fallback_result, dict) else False,
                        json.dumps({
                            "evaluated_symbols": result.get("evaluated_symbols"),
                            "signals": raw_signals,
                            "entry_execution_enabled": bool(result.get("execution_enabled", False)),
                            "mode": "DEMO",
                            "live_trading_enabled": False,
                        }),
                    ))
                logger.info(
                    "M1_WORKER_SCAN stage=mtf_fallback_audited enabled=%s gate=%s unresolved=%s m1_signals=%s status=%s",
                    mtf_fallback_enabled, gate, unresolved_intents,
                    m1_signal_count, fallback_audit_status,
                )
            except Exception:
                logger.exception("M1_WORKER_SCAN stage=mtf_fallback_audit_failed")

            actual_execution_enabled = bool(result.get("execution_enabled", False))
            result["entry_execution_gate"] = (
                "ALLOW_DEMO_SYMBOL_GUARDED" if actual_execution_enabled
                else "RESEARCH_ONLY"
            )
            if not actual_execution_enabled:
                result["entry_execution_block_reason"] = "demo_entry_execution_disabled_by_environment_or_schedule"
            if unresolved_intents > 0:
                result["unresolved_intents_symbol_guarded"] = True
            m1_orders_submitted = result.get("orders_submitted")
            manager_orders_submitted = manager_result.get("orders_submitted")
            fallback_orders_submitted = (
                mtf_fallback_result.get("orders_submitted", False)
                if isinstance(mtf_fallback_result, dict) else False
            )
            order_submission_states = (
                m1_orders_submitted, manager_orders_submitted, fallback_orders_submitted,
            )
            result["orders_submitted"] = (
                None if any(value is None for value in order_submission_states)
                else any(value is True for value in order_submission_states)
            )
            _assert_market_data_lease(lease_lost, "m1_scanner")
            research_scans = {}
            logger.info("Higher-timeframe research scans due from database clock: %s", due_periods)
            for period in due_periods:
                try:
                    logger.info("M1_WORKER_SCAN stage=research_scan_start timeframe=%s", period)
                    research_scans[period] = _run_ctrader_candle_shadow_scan(x_start_key, period)
                    logger.info("M1_WORKER_SCAN stage=research_scan_complete timeframe=%s", period)
                except HTTPException as exc:
                    logger.exception("Scheduled %s research scan failed; M1 scan remains successful.", period)
                    research_scans[period] = {
                        "status": "ERROR", "timeframe": period,
                        "http_status": exc.status_code,
                        "reason": str(exc.detail)[:180],
                        "research_only": True, "execution_enabled": False,
                        "orders_submitted": False, "live_trading_enabled": False,
                    }
            result["scheduled_research_scans"] = research_scans
            return result
        finally:
            lease_stop.set()
            lease_thread.join(timeout=2)
            _release_market_data_lease(lease_owner)


@app.post("/ctrader/m5-shadow-scan")
def ctrader_m5_shadow_scan(x_start_key: str | None = Header(default=None)):
    return _run_ctrader_candle_shadow_scan(x_start_key, "M5")


@app.post("/ctrader/m15-shadow-scan")
def ctrader_m15_shadow_scan(x_start_key: str | None = Header(default=None)):
    return _run_ctrader_candle_shadow_scan(x_start_key, "M15")


@app.get("/ctrader/credentials/status")
def ctrader_credentials_status(x_start_key: str | None = Header(default=None)):
    """Return credential health only; never expose decrypted tokens or account data."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, refresh_token_enc, token_type, expires_at, updated_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            return {
                "connected": False,
                "credentials_stored": False,
                "mode": "DEMO",
                "live_trading_enabled": False,
            }

        access_enc, refresh_enc, token_type, expires_at, updated_at = row
        cipher = _cipher()
        # Decrypt only to verify that both encrypted values are readable.
        access_token = cipher.decrypt(access_enc.encode("ascii"))
        refresh_token = cipher.decrypt(refresh_enc.encode("ascii"))
        if not access_token or not refresh_token:
            raise InvalidToken
        now = datetime.now(timezone.utc)
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        return {
            "connected": True,
            "credentials_stored": True,
            "encryption_valid": True,
            "access_token_valid": expiry > now,
            "expires_at": expiry.isoformat(),
            "updated_at": updated_at.isoformat() if updated_at else None,
            "token_type": token_type,
            "mode": "DEMO",
            "live_trading_enabled": False,
        }
    except (InvalidToken, UnicodeError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Stored credentials could not be verified.") from exc


@app.get("/ctrader/accounts")
def ctrader_demo_accounts(x_start_key: str | None = Header(default=None)):
    """Discover authorised accounts through cTrader DEMO endpoint; never trade."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        result = discover_authorized_accounts(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            access_token=access_token,
        )
        return result
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Read-only cTrader demo account discovery failed.") from exc


@app.get("/ctrader/symbols")
def ctrader_demo_symbols(
    account_id: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Return broker symbol IDs after re-verifying the selected account is DEMO."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        return fetch_demo_symbols(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            access_token=access_token,
            account_id=account_id,
        )
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Read-only cTrader demo symbol lookup failed.") from exc


@app.get("/ctrader/spot-prices")
def ctrader_demo_spot_prices(
    account_id: int = Query(..., gt=0),
    symbol: str | None = Query(default=None, min_length=6, max_length=12),
    x_start_key: str | None = Header(default=None),
):
    """Return bounded read-only DEMO bid/ask snapshots; never place orders."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        return fetch_demo_spot_prices(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            access_token=access_token,
            account_id=account_id,
            symbols=(symbol.upper(),) if symbol else None,
        )
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Read-only cTrader DEMO spot-price snapshot failed.") from exc


@app.get("/ctrader/historical-candles")
def ctrader_demo_historical_candles(
    account_id: int = Query(..., gt=0),
    symbol: str = Query(..., min_length=6, max_length=12),
    timeframe: str = Query(..., pattern="^(M15|H1|H4)$"),
    count: int = Query(default=250, ge=200, le=500),
    x_start_key: str | None = Header(default=None),
):
    """Return completed read-only historical candles from the verified DEMO account."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        return fetch_demo_historical_candles(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            access_token=access_token,
            account_id=account_id,
            symbol=symbol,
            period=timeframe,
            count=count,
        )
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Read-only cTrader DEMO historical-candle retrieval failed.") from exc





def _research_json_safe(value):
    """Convert non-finite metrics to JSON null before persisting research output."""
    if isinstance(value, dict):
        return {str(key): _research_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_research_json_safe(item) for item in value]
    if isinstance(value, float) and not __import__("math").isfinite(value):
        return None
    return value



def _recover_research_queue_jobs() -> None:
    """Recover process/deploy interruptions separately from genuine research failures.

    A Render restart must not consume the job's research-attempt budget. Repeated
    interruptions are bounded independently so a crashing worker cannot loop forever.
    """
    with _connect() as conn:
        conn.execute("""
            UPDATE research_tournament_jobs
            SET status = CASE WHEN interruptions < 3 THEN 'queued' ELSE 'failed' END,
                interruptions = interruptions + 1,
                error_code = 'worker_interrupted', updated_at = NOW()
            WHERE status IN ('starting','running')
              AND COALESCE(heartbeat_at, updated_at) < NOW() - INTERVAL '5 minutes'
        """)
        # Close orphaned work intervals after a process crash. The next claim
        # can resume this same workflow session without losing accrued seconds.
        conn.execute("""
            UPDATE research_tournament_sessions AS session
            SET work_seconds = work_seconds + CASE
                    WHEN session.work_started_at IS NOT NULL
                    THEN GREATEST(
                        0, EXTRACT(EPOCH FROM (
                            COALESCE(job.heartbeat_at, session.work_started_at)
                            - session.work_started_at
                        ))
                    )
                    ELSE 0 END,
                work_started_at=NULL,
                work_finished_at=NOW(),
                status=CASE WHEN job.status='queued' THEN 'interrupted' ELSE 'failed' END,
                error_code='worker_interrupted'
            FROM research_tournament_jobs AS job
            WHERE session.job_id=job.job_id
              AND session.status IN ('running','starting','resume_queued')
              AND job.status IN ('queued','failed')
              AND job.error_code='worker_interrupted'
        """)
        # Supersede older queued jobs when a newer run has already taken priority.
        conn.execute("""
            UPDATE research_tournament_jobs AS older
            SET status='failed', error_code='superseded_by_newer_job', updated_at=NOW()
            WHERE older.status='queued'
              AND EXISTS (
                  SELECT 1 FROM research_tournament_jobs AS newer
                  WHERE newer.created_at > older.created_at
                    AND newer.status IN ('queued','starting','running','completed')
              )
        """)
        # Retry an interrupted job only when no newer run supersedes it.
        conn.execute("""
            UPDATE research_tournament_jobs AS interrupted
            SET status='queued', interruptions=interruptions + 1,
                error_code='worker_interrupted_retry', updated_at=NOW()
            WHERE interrupted.status='failed'
              AND interrupted.error_code='worker_interrupted'
              AND interrupted.interruptions < 3
              AND interrupted.updated_at < NOW() - INTERVAL '5 seconds'
              AND interrupted.created_at >= NOW() - INTERVAL '24 hours'
              AND NOT EXISTS (
                  SELECT 1 FROM research_tournament_jobs AS newer
                  WHERE newer.created_at > interrupted.created_at
                    AND newer.status IN ('queued','starting','running','completed')
              )
        """)


class ResearchPaused(Exception):
    """Raised at a safe checkpoint when the runtime research switch is ON."""


def _research_runs_enabled() -> bool:
    """Read the durable runtime switch; no deployment or process restart required."""
    try:
        with _connect() as conn:
            row = conn.execute("SELECT enabled FROM research_runtime_control WHERE id=1").fetchone()
        return bool(row and row[0])
    except Exception:
        logger.exception("RESEARCH_CONTROL stage=read_failed; failing closed")
        return False


def _assert_research_enabled(job_id: str, stage: str) -> None:
    if not _research_runs_enabled():
        logger.info("RESEARCH_JOB stage=paused job_id=%s checkpoint=%s", job_id, stage)
        raise ResearchPaused("research_runtime_paused")


def _research_runs_paused() -> bool:
    """Compatibility helper: true only when the runtime switch is ON."""
    return not _research_runs_enabled()


def _claim_next_research_job():
    """Atomically claim one queued job only while the runtime switch is OFF."""
    with _connect() as conn:
        return conn.execute("""
            WITH next_job AS (
                SELECT job.job_id FROM research_tournament_jobs AS job
                WHERE job.status='queued'
                  AND EXISTS (SELECT 1 FROM research_runtime_control AS control
                              WHERE control.id=1 AND control.enabled=TRUE)
                  -- One research tournament at a time across all app instances.
                  AND NOT EXISTS (
                      SELECT 1 FROM research_tournament_jobs AS active
                      WHERE active.status IN ('starting','running')
                  )
                  -- Never claim research while M1 is queued/running or still owns the lease.
                  AND NOT EXISTS (
                      SELECT 1 FROM m1_scan_requests
                      WHERE status IN ('queued','running')
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM market_data_scan_leases
                      WHERE lease_until > NOW()
                  )
                ORDER BY job.created_at DESC, job.job_id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE research_tournament_jobs AS job
            SET status='starting', attempts=attempts+1, market_data_released_at=NULL,
                error_code=NULL, progress_stage='claimed', heartbeat_at=NOW(), updated_at=NOW()
            FROM next_job
            WHERE job.job_id=next_job.job_id
            RETURNING job.job_id, job.timeframe, job.pages, job.attempts
        """).fetchone()


def _attach_research_session_to_job(job_id: str) -> None:
    """Bind one accepted/resume-queued workflow session to a real work slice."""
    with _connect() as conn:
        conn.execute("""
            WITH candidate AS (
                SELECT session_id FROM research_tournament_sessions
                WHERE status IN ('registered','accepted','resume_queued','interrupted')
                  AND (job_id IS NULL OR job_id=%s)
                ORDER BY requested_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE research_tournament_sessions AS session
            SET job_id=%s, status='starting', work_started_at=NULL,
                work_finished_at=NULL,
                progress_started_json=COALESCE((
                    SELECT jsonb_build_object(
                        'job_status', job.status, 'progress_stage', job.progress_stage,
                        'history_candles',
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'AUDUSD'->'candles'),0)+
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'EURUSD'->'candles'),0)+
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'GBPUSD'->'candles'),0)+
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'NZDUSD'->'candles'),0)+
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDCAD'->'candles'),0)+
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDCHF'->'candles'),0)+
                            COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDJPY'->'candles'),0),
                        'bid_ticks',
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'AUDUSD'->'quote_state'->'bid_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'EURUSD'->'quote_state'->'bid_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'GBPUSD'->'quote_state'->'bid_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'NZDUSD'->'quote_state'->'bid_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCAD'->'quote_state'->'bid_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCHF'->'quote_state'->'bid_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDJPY'->'quote_state'->'bid_ticks'),0),
                        'ask_ticks',
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'AUDUSD'->'quote_state'->'ask_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'EURUSD'->'quote_state'->'ask_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'GBPUSD'->'quote_state'->'ask_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'NZDUSD'->'quote_state'->'ask_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCAD'->'quote_state'->'ask_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCHF'->'quote_state'->'ask_ticks'),0)+
                            COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDJPY'->'quote_state'->'ask_ticks'),0)
                    ) FROM research_tournament_jobs job WHERE job.job_id=%s
                ), '{}'::jsonb),
                checkpoint_delta_json='{}'::jsonb
            FROM candidate
            WHERE session.session_id=candidate.session_id
        """, (job_id, job_id))


def _start_research_session_work(job_id: str) -> None:
    """Start/count a work interval only after the worker owns the market-data lease."""
    with _connect() as conn:
        conn.execute("""
            UPDATE research_tournament_sessions
            SET status='running', work_started_at=NOW(), work_finished_at=NULL
            WHERE job_id=%s
              AND status IN ('starting','resume_queued','interrupted')
              AND work_started_at IS NULL
        """, (job_id,))
        conn.execute(
            "UPDATE research_tournament_jobs SET heartbeat_at=NOW() WHERE job_id=%s AND status='running'",
            (job_id,),
        )


def _pause_research_session_work(job_id: str) -> None:
    """Close the active work interval before yielding the lease to M1."""
    with _connect() as conn:
        conn.execute("""
            UPDATE research_tournament_sessions
            SET work_seconds = work_seconds + CASE
                    WHEN work_started_at IS NOT NULL
                    THEN GREATEST(0, EXTRACT(EPOCH FROM (NOW() - work_started_at)))
                    ELSE 0 END,
                work_finished_at=NOW(), work_started_at=NULL,
                status='resume_queued'
            WHERE job_id=%s AND status='running'
        """, (job_id,))
        conn.execute(
            "UPDATE research_tournament_jobs SET heartbeat_at=NOW() WHERE job_id=%s AND status='running'",
            (job_id,),
        )


def _research_queue_worker_loop() -> None:
    """Durable DB-backed queue consumer; any healthy app instance can resume work."""
    logger.info("RESEARCH_QUEUE stage=worker_started")
    while not _RESEARCH_QUEUE_STOP.wait(5):
        try:
            _recover_research_queue_jobs()
            job = _claim_next_research_job()
            if job:
                job_id, timeframe, pages, attempts = job
                _attach_research_session_to_job(str(job_id))
                logger.info("RESEARCH_QUEUE stage=job_claimed job_id=%s attempt=%s", job_id, attempts)
                _run_research_tournament_job(str(job_id), str(timeframe), int(pages))
        except Exception:
            logger.exception("RESEARCH_QUEUE stage=worker_iteration_failed")
            _RESEARCH_QUEUE_STOP.wait(5)
    logger.info("RESEARCH_QUEUE stage=worker_stopped")


def _start_research_queue_worker() -> None:
    """Start one local queue consumer; DB claims coordinate multiple instances."""
    global _RESEARCH_QUEUE_THREAD
    with _RESEARCH_QUEUE_THREAD_LOCK:
        if _RESEARCH_QUEUE_THREAD is not None and _RESEARCH_QUEUE_THREAD.is_alive():
            return
        _RESEARCH_QUEUE_STOP.clear()
        _RESEARCH_QUEUE_THREAD = threading.Thread(
            target=_research_queue_worker_loop,
            name="research-job-queue-worker", daemon=True,
        )
        _RESEARCH_QUEUE_THREAD.start()


def _research_history_coverage(history: dict, spread_costs: dict) -> dict:
    """Build a compact per-symbol history/cost quality manifest."""
    coverage = {}
    for symbol, item in history.get("history", {}).items():
        candles = item.get("candles") or []
        coverage[symbol] = {
            "candle_count": item.get("candle_count", len(candles)),
            "pages_fetched": item.get("pages_fetched", 0),
            "segment_lengths": item.get("segment_lengths", []),
            "gap_count": item.get("gap_count", 0),
            "contiguous": item.get("contiguous", False),
            "expected_bar_count": item.get("expected_bar_count", 0),
            "observed_bar_count": item.get("observed_bar_count", item.get("candle_count", len(candles))),
            "missing_bar_count": item.get("missing_bar_count", 0),
            "coverage_ratio": item.get("coverage_ratio", 0.0),
            "data_quality": item.get("data_quality", {}),
            "first_candle_timestamp": candles[0].get("timestamp") if candles else None,
            "last_candle_timestamp": candles[-1].get("timestamp") if candles else None,
            "errors": item.get("errors", []),
            "historical_spread_cost": spread_costs.get("reports", {}).get(symbol),
            "historical_spread_error": spread_costs.get("errors", {}).get(symbol),
        }
    return coverage


def _research_tournament_summary(tournament: dict) -> dict:
    """Persist every decision-grade strategy research report, not just aggregates."""
    report_keys = (
        "symbols", "trade_count", "tournament", "directional_tournament",
        "specialist_discovery", "specialist_rankings", "specialist_rolling_oos",
        "specialist_promotion_gate", "specialist_validation",
        "conditional_strategy_switching_replay", "specialist_partition_counts",
        "cost_sensitivity", "directional_cost_sensitivity", "cost_model",
        "totals", "supervised_dataset_summary", "supervised_model_evaluation",
    )
    missing = [key for key in report_keys if key not in tournament]
    if missing:
        raise ValueError("research tournament report is incomplete: " + ",".join(missing))
    return {key: tournament[key] for key in report_keys}


def _run_research_tournament_job(job_id: str, timeframe: str, pages: int) -> None:
    """Background, read-only DEMO history collection and strategy simulation."""
    market_data_lease_owner = uuid4().hex
    market_data_lease_stop = threading.Event()
    market_data_lease_lost = threading.Event()
    market_data_lease_thread = None
    heartbeat_stop = threading.Event()
    heartbeat_thread = None
    attempt_started_monotonic = time.monotonic()

    def heartbeat():
        while not heartbeat_stop.wait(60):
            try:
                with _connect() as heartbeat_conn:
                    heartbeat_conn.execute(
                        "UPDATE research_tournament_jobs SET heartbeat_at=NOW() WHERE job_id=%s AND status IN ('starting','running')",
                        (job_id,),
                    )
            except Exception:
                logger.exception("Research heartbeat update failed; job_id=%s", job_id)

    def progress(stage):
        logger.info("RESEARCH_JOB stage=%s job_id=%s", stage, job_id)
        with _connect() as progress_conn:
            progress_conn.execute(
                "UPDATE research_tournament_jobs SET progress_stage=%s, heartbeat_at=NOW(), updated_at=NOW() WHERE job_id=%s",
                (str(stage)[:120], job_id),
            )

    def check_research_checkpoint(stage):
        _assert_research_enabled(job_id, stage)
        elapsed_seconds = time.monotonic() - attempt_started_monotonic
        if elapsed_seconds >= RESEARCH_RUN_BUDGET_SECONDS:
            logger.info(
                "RESEARCH_JOB stage=run_budget_reached job_id=%s elapsed_seconds=%.1f budget_seconds=%s checkpoint=%s",
                job_id, elapsed_seconds, RESEARCH_RUN_BUDGET_SECONDS, stage,
            )
            raise ResearchPaused("research_run_budget_reached")

    def persist_history_page(symbol, page_number, cursor, candles, metadata, *, complete=False):
        """Persist cumulative de-duplicated candles before yielding or process restart."""
        checkpoint = {
            "pages_fetched": int(page_number),
            "cursor": int(cursor),
            "candles": candles,
            "metadata": metadata,
            "complete": bool(complete),
        }
        with _connect() as checkpoint_conn:
            checkpoint_conn.execute(
                """
                UPDATE research_tournament_jobs
                SET history_checkpoint_json = jsonb_set(
                    COALESCE(history_checkpoint_json, '{}'::jsonb),
                    ARRAY[%s], %s::jsonb, TRUE
                ), progress_stage=%s, heartbeat_at=NOW(), updated_at=NOW()
                WHERE job_id=%s AND status IN ('starting','running')
                """,
                (symbol, json.dumps(checkpoint, allow_nan=False), f"history_page:{symbol}:{page_number}", job_id),
            )

    def persist_spread_page(symbol, quote_state):
        """Persist the exact BID/ASK page cursor and cumulative ticks before yielding."""
        checkpoint = {"complete": False, "quote_state": quote_state}
        with _connect() as checkpoint_conn:
            checkpoint_conn.execute(
                """
                UPDATE research_tournament_jobs
                SET spread_checkpoint_json = jsonb_set(
                    COALESCE(spread_checkpoint_json, '{}'::jsonb),
                    ARRAY[%s], %s::jsonb, TRUE
                ), progress_stage=%s, heartbeat_at=NOW(), updated_at=NOW()
                WHERE job_id=%s AND status IN ('starting','running')
                """,
                (symbol, json.dumps(checkpoint, allow_nan=False), f"spread_page:{symbol}", job_id),
            )

    def persist_spread_symbol(symbol, checkpoint):
        """Persist each completed empirical spread result for restart-safe reuse."""
        with _connect() as checkpoint_conn:
            checkpoint_conn.execute(
                """
                UPDATE research_tournament_jobs
                SET spread_checkpoint_json = jsonb_set(
                    COALESCE(spread_checkpoint_json, '{}'::jsonb),
                    ARRAY[%s], %s::jsonb, TRUE
                ), progress_stage=%s, heartbeat_at=NOW(), updated_at=NOW()
                WHERE job_id=%s AND status IN ('starting','running')
                """,
                (symbol, json.dumps(checkpoint, allow_nan=False), f"spread_complete:{symbol}", job_id),
            )

    def yield_market_data_at_checkpoint(stage):
        """Yield between broker requests so M1 can run, then resume this job."""
        nonlocal market_data_lease_thread, market_data_lease_stop, market_data_lease_lost
        check_research_checkpoint(f"before_yield:{stage}")
        _pause_research_session_work(job_id)
        logger.info("RESEARCH_JOB stage=market_data_yield job_id=%s checkpoint=%s", job_id, stage)
        market_data_lease_stop.set()
        if market_data_lease_thread is not None:
            market_data_lease_thread.join(timeout=2)
            market_data_lease_thread = None
        _release_market_data_lease(market_data_lease_owner)
        with _connect() as release_conn:
            release_conn.execute(
                "UPDATE research_tournament_jobs SET market_data_released_at=NOW(), heartbeat_at=NOW(), updated_at=NOW() WHERE job_id=%s AND status='running'",
                (job_id,),
            )
        _assert_research_enabled(job_id, f"after_yield_release:{stage}")
        # M1 performs profit protection/reconciliation before requesting this lease.
        # Keep the lease free briefly so an already-dispatched M1 worker can acquire it.
        time.sleep(MARKET_DATA_M1_PRIORITY_GRACE_SECONDS)
        _assert_research_enabled(job_id, f"after_m1_priority_window:{stage}")
        if not _acquire_market_data_lease(
            market_data_lease_owner,
            wait_seconds=0,
            yield_to_m1=True,
            abort_if=lambda: not _research_runs_enabled(),
        ):
            # Return this work slice to the durable queue. The queue claimant
            # also checks M1 requests and active leases, so research will not
            # spin while M1 is waiting for protection/reconciliation.
            raise ResearchPaused("research_yield_to_m1")
        with _connect() as reacquire_conn:
            reacquire_conn.execute(
                "UPDATE research_tournament_jobs SET market_data_released_at=NULL, heartbeat_at=NOW(), updated_at=NOW() WHERE job_id=%s AND status='running'",
                (job_id,),
            )
        market_data_lease_stop = threading.Event()
        market_data_lease_lost = threading.Event()
        market_data_lease_thread = threading.Thread(
            target=_market_data_lease_heartbeat,
            args=(market_data_lease_owner, market_data_lease_stop, market_data_lease_lost, "research"),
            name=f"research-lease-resume-{job_id[:8]}",
            daemon=True,
        )
        market_data_lease_thread.start()
        _start_research_session_work(job_id)
        _assert_market_data_lease(market_data_lease_lost, "research")
        _assert_research_enabled(job_id, f"after_yield_reacquire:{stage}")
        logger.info("RESEARCH_JOB stage=market_data_resumed job_id=%s checkpoint=%s", job_id, stage)

    try:
        if (os.getenv("MODE", "DEMO").strip().upper() != "DEMO"
                or os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true"):
            raise RuntimeError("research_requires_demo_only_configuration")

        # Use an expiring DB lease rather than a session advisory lock: Neon
        # pooled connections use PgBouncer transaction pooling, which cannot
        # preserve session-level locks across independent statements.
        heartbeat_thread = threading.Thread(
            target=heartbeat, name=f"research-heartbeat-{job_id[:8]}", daemon=True,
        )
        heartbeat_thread.start()
        _assert_research_enabled(job_id, "before_market_data_lease")
        if not _acquire_market_data_lease(
            market_data_lease_owner, wait_seconds=0,
            yield_to_m1=True,
            abort_if=lambda: not _research_runs_enabled(),
        ):
            raise ResearchPaused("research_yield_to_m1")
        market_data_lease_thread = threading.Thread(
            target=_market_data_lease_heartbeat,
            args=(market_data_lease_owner, market_data_lease_stop, market_data_lease_lost, "research"),
            name=f"market-data-lease-research-{job_id[:8]}",
            daemon=True,
        )
        market_data_lease_thread.start()
        _start_research_session_work(job_id)
        logger.info("Research tournament acquired expiring market-data lease; job_id=%s", job_id)

        with _connect() as conn:
            conn.execute(
                "UPDATE research_tournament_jobs SET status='running', progress_stage='initializing', heartbeat_at=NOW(), updated_at=NOW() WHERE job_id=%s",
                (job_id,),
            )
            row = conn.execute("""
                SELECT access_token_enc, refresh_token_enc, expires_at
                FROM ctrader_credentials WHERE id=1
            """).fetchone()
        if not row:
            raise RuntimeError("ctrader_credentials_missing")
        _assert_research_enabled(job_id, "credentials_loaded")
        access_enc, refresh_enc, expires_at = row
        cipher = _cipher()
        access_token = cipher.decrypt(access_enc.encode("ascii")).decode("utf-8")
        refresh_token = cipher.decrypt(refresh_enc.encode("ascii")).decode("utf-8")
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        client_id = _required("CTRADER_CLIENT_ID")
        client_secret = _required("CTRADER_CLIENT_SECRET")
        if expiry <= datetime.now(timezone.utc) + timedelta(minutes=5):
            tokens = refresh_access_token(
                client_id=client_id, client_secret=client_secret,
                refresh_token=refresh_token,
            )
            access_token, refresh_token = tokens.access_token, tokens.refresh_token
            expiry = datetime.now(timezone.utc) + timedelta(seconds=tokens.expires_in)
            with _connect() as conn:
                conn.execute("""
                    UPDATE ctrader_credentials
                    SET access_token_enc=%s, refresh_token_enc=%s, token_type=%s,
                        expires_at=%s, updated_at=NOW() WHERE id=1
                """, (
                    cipher.encrypt(access_token.encode()).decode(),
                    cipher.encrypt(refresh_token.encode()).decode(),
                    tokens.token_type, expiry,
                ))
        accounts = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, timeout=25,
        ).get("accounts", [])
        demo_accounts = [
            account for account in accounts
            if account.get("isLive") is False
            and account.get("classification_confirmed") is True
            and isinstance(account.get("ctidTraderAccountId"), int)
        ]
        if len(demo_accounts) != 1:
            raise RuntimeError("exactly_one_classified_demo_account_required")
        account_id = int(demo_accounts[0]["ctidTraderAccountId"])
        _assert_market_data_lease(market_data_lease_lost, "research")
        _assert_research_enabled(job_id, "before_historical_collection")
        progress("historical_candle_collection_start")
        with _connect() as checkpoint_conn:
            checkpoint_row = checkpoint_conn.execute(
                "SELECT history_checkpoint_json FROM research_tournament_jobs WHERE job_id=%s",
                (job_id,),
            ).fetchone()
        history_resume_state = checkpoint_row[0] if checkpoint_row and checkpoint_row[0] else {}
        history = fetch_demo_research_history(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
            symbols=list(MAJOR_PAIRS), period=timeframe,
            count=500, pages=pages, timeout=25,
            authorized_accounts=accounts,
            resume_state=history_resume_state,
            page_persist=persist_history_page,
            page_checkpoint=lambda symbol, page, cursor: yield_market_data_at_checkpoint(
                f"candle_page:{symbol}:{page}"
            ),
        )
        _assert_market_data_lease(market_data_lease_lost, "research")
        _assert_research_enabled(job_id, "after_historical_collection")
        progress("historical_candle_collection_complete")
        pip_sizes = {
            symbol: (0.01 if symbol.endswith("JPY") else 0.0001)
            for symbol in MAJOR_PAIRS
        }
        progress("historical_spread_collection_start")
        with _connect() as checkpoint_conn:
            spread_checkpoint_row = checkpoint_conn.execute(
                "SELECT spread_checkpoint_json FROM research_tournament_jobs WHERE job_id=%s",
                (job_id,),
            ).fetchone()
        spread_resume_state = spread_checkpoint_row[0] if spread_checkpoint_row and spread_checkpoint_row[0] else {}
        spread_costs = collect_empirical_spread_costs(
            history, client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
            pip_sizes=pip_sizes, authorized_accounts=accounts,
            minimum_paired_quotes=500,
            resume_state=spread_resume_state,
            symbol_result_checkpoint=persist_spread_symbol,
            page_checkpoint=lambda symbol, checkpoint: (
                persist_spread_page(symbol, checkpoint),
                yield_market_data_at_checkpoint(
                    f"spread_quote_page:{symbol}:{checkpoint.get('total_pages', 0)}"
                ),
            ),
            symbol_checkpoint=lambda symbol: yield_market_data_at_checkpoint(
                f"spread_symbol:{symbol}"
            ),
        )
        _assert_market_data_lease(market_data_lease_lost, "research")
        _assert_research_enabled(job_id, "after_spread_collection")
        progress("historical_spread_collection_complete")
        spreads_pips = spread_costs["spreads_pips"]
        usable_history = {
            symbol: item for symbol, item in history["history"].items()
            if symbol in spreads_pips
        }
        if not usable_history:
            # Keep per-symbol broker diagnostics visible without weakening cost validation.
            diagnostic = {symbol: reason for symbol, reason in sorted(spread_costs.get("errors", {}).items())}
            logger.error("Research spread-cost collection produced no eligible symbols; diagnostics=%s", json.dumps(diagnostic, sort_keys=True)[:3000])
            raise RuntimeError("no_symbols_with_sufficient_historical_bid_ask_spread_data:" + json.dumps(diagnostic, sort_keys=True)[:1200])
        _assert_market_data_lease(market_data_lease_lost, "research")
        # Broker history and paired bid/ask collection are complete. The rest
        # of this job is CPU/DB-only, so it must not monopolize the shared
        # market-data lease while simulations and validation run.
        market_data_lease_stop.set()
        if market_data_lease_thread is not None:
            market_data_lease_thread.join(timeout=2)
            market_data_lease_thread = None
        _release_market_data_lease(market_data_lease_owner)
        market_data_lease_owner = None
        with _connect() as release_conn:
            release_conn.execute(
                "UPDATE research_tournament_jobs SET market_data_released_at=NOW(), updated_at=NOW() WHERE job_id=%s",
                (job_id,),
            )
        logger.info("RESEARCH_JOB stage=market_data_released job_id=%s", job_id)
        _assert_research_enabled(job_id, "before_simulation")
        progress("strategy_tournament_start")
        tournament = run_research_tournament(
            {"history": usable_history},
            pip_sizes=pip_sizes, spreads_pips=spreads_pips,
            spreads_pips_by_utc_hour=spread_costs["spreads_pips_by_utc_hour"],
            checkpoint=check_research_checkpoint,
        )
        _assert_research_enabled(job_id, "after_simulation")
        progress("strategy_tournament_complete")
        coverage = _research_history_coverage(history, spread_costs)
        tournament_summary = _research_tournament_summary(tournament)
        summary = _research_json_safe({
            "result_schema_version": 1,
            "job_id": job_id,
            "code_revision": (
                os.getenv("RENDER_GIT_COMMIT")
                or os.getenv("GIT_COMMIT_SHA")
                or os.getenv("GITHUB_SHA")
            ),
            "timeframe": timeframe, "pages_requested": pages,
            "history_coverage": coverage,
            "historical_spread_costs": spread_costs["reports"],
            "historical_spread_cost_errors": spread_costs["errors"],
            "spread_cost_source": spread_costs["source"],
            "minimum_paired_quotes": spread_costs["minimum_paired_quotes"],
            "tournament": tournament_summary,
            "cost_warning": (
                "Backtests use each pair's empirical 90th-percentile spread from "
                "aligned historical DEMO BID/ASK ticks by UTC entry hour when at "
                "least 20 observations exist, otherwise overall p90. This remains "
                "a spread proxy, not a tick-level fill simulation. Commission, "
                "slippage and swap are excluded. Symbols without sufficient complete "
                "tick samples are excluded; no current-spread fallback is used."
            ),
            "research_only": True, "execution_enabled": False,
            "orders_submitted": False,
        })
        supervised_rows = tournament.get("supervised_dataset", {}).get("rows", [])
        # Keep only the compact persisted summary and the supervised rows needed
        # for DB insertion. Release candles, simulated trades and spread inputs
        # before serializing/persisting to keep peak RSS below the service limit.
        del tournament, history, usable_history, spread_costs, pip_sizes, spreads_pips
        gc.collect()
        _assert_research_enabled(job_id, "before_persisting_results")
        progress("persisting_research_results")
        with _connect() as conn:
            conn.execute("DELETE FROM research_supervised_samples WHERE job_id=%s", (job_id,))
            if supervised_rows:
                _persist_research_supervised_samples(conn, job_id, supervised_rows)
            conn.execute("""
                UPDATE research_tournament_jobs
                SET status='completed', result_json=%s::jsonb, error_code=NULL,
                    progress_stage='completed', heartbeat_at=NULL, updated_at=NOW()
                WHERE job_id=%s
            """, (json.dumps(summary, allow_nan=False), job_id))
    except ResearchPaused as exc:
        # Pausing is not a failed attempt: retain the same durable job for resume.
        # The exact pause reason distinguishes an operator pause from the one-hour work-slice limit.
        try:
            with _connect() as conn:
                conn.execute("""
                    UPDATE research_tournament_jobs
                    SET status=CASE WHEN %s THEN 'paused' ELSE 'queued' END,
                        attempts=GREATEST(attempts-1, 0),
                        market_data_released_at=NULL, error_code=%s,
                        progress_stage=CASE WHEN %s THEN 'budget_paused' ELSE 'paused' END,
                        heartbeat_at=NULL, updated_at=NOW()
                    WHERE job_id=%s AND status IN ('starting','running')
                """, (
                    str(exc) == "research_run_budget_reached",
                    str(exc)[:80],
                    str(exc) == "research_run_budget_reached",
                    job_id,
                ))
        except Exception:
            logger.exception("Could not requeue paused research job; job_id=%s", job_id)
    except Exception as exc:
        logger.exception("Research tournament job failed; job_id=%s", job_id)
        error_code = type(exc).__name__[:80]
        try:
            with _connect() as conn:
                conn.execute("""
                    UPDATE research_tournament_jobs
                    SET status='failed', error_code=%s, progress_stage='failed',
                        heartbeat_at=NULL, updated_at=NOW()
                    WHERE job_id=%s
                """, (error_code, job_id))
        except Exception:
            logger.exception("Could not persist research job failure; job_id=%s", job_id)
    finally:
        # Count only actual worker execution, never queue wait or monitor polling.
        try:
            with _connect() as session_conn:
                session_conn.execute("""
                    UPDATE research_tournament_sessions AS session
                    SET work_seconds = work_seconds + CASE
                            WHEN session.work_started_at IS NOT NULL
                            THEN GREATEST(0, EXTRACT(EPOCH FROM (NOW() - session.work_started_at)))
                            ELSE 0 END,
                        work_finished_at=NOW(),
                        status=CASE
                            WHEN job.status='completed' THEN 'completed'
                            WHEN job.status='paused' AND job.error_code='research_run_budget_reached' THEN 'budget_paused'
                            WHEN job.status='queued' THEN 'resume_queued'
                            WHEN job.status='failed' THEN 'failed'
                            ELSE 'interrupted'
                        END,
                        error_code=job.error_code,
                        progress_snapshot_json=jsonb_build_object(
                            'progress_stage', job.progress_stage,
                            'job_status', job.status,
                            'updated_at', job.updated_at,
                            'history_candles',
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'AUDUSD'->'candles'),0)+
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'EURUSD'->'candles'),0)+
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'GBPUSD'->'candles'),0)+
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'NZDUSD'->'candles'),0)+
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDCAD'->'candles'),0)+
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDCHF'->'candles'),0)+
                                COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDJPY'->'candles'),0),
                            'bid_ticks',
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'AUDUSD'->'quote_state'->'bid_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'EURUSD'->'quote_state'->'bid_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'GBPUSD'->'quote_state'->'bid_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'NZDUSD'->'quote_state'->'bid_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCAD'->'quote_state'->'bid_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCHF'->'quote_state'->'bid_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDJPY'->'quote_state'->'bid_ticks'),0),
                            'ask_ticks',
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'AUDUSD'->'quote_state'->'ask_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'EURUSD'->'quote_state'->'ask_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'GBPUSD'->'quote_state'->'ask_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'NZDUSD'->'quote_state'->'ask_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCAD'->'quote_state'->'ask_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCHF'->'quote_state'->'ask_ticks'),0)+
                                COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDJPY'->'quote_state'->'ask_ticks'),0)
                        ),
                        checkpoint_delta_json=jsonb_build_object(
                            'history_candles_delta',
                                (COALESCE(jsonb_array_length(job.history_checkpoint_json->'AUDUSD'->'candles'),0)+
                                 COALESCE(jsonb_array_length(job.history_checkpoint_json->'EURUSD'->'candles'),0)+
                                 COALESCE(jsonb_array_length(job.history_checkpoint_json->'GBPUSD'->'candles'),0)+
                                 COALESCE(jsonb_array_length(job.history_checkpoint_json->'NZDUSD'->'candles'),0)+
                                 COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDCAD'->'candles'),0)+
                                 COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDCHF'->'candles'),0)+
                                 COALESCE(jsonb_array_length(job.history_checkpoint_json->'USDJPY'->'candles'),0))
                                - COALESCE((session.progress_started_json->>'history_candles')::bigint,0),
                            'bid_ticks_delta',
                                (COALESCE(jsonb_array_length(job.spread_checkpoint_json->'AUDUSD'->'quote_state'->'bid_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'EURUSD'->'quote_state'->'bid_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'GBPUSD'->'quote_state'->'bid_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'NZDUSD'->'quote_state'->'bid_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCAD'->'quote_state'->'bid_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCHF'->'quote_state'->'bid_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDJPY'->'quote_state'->'bid_ticks'),0))
                                - COALESCE((session.progress_started_json->>'bid_ticks')::bigint,0),
                            'ask_ticks_delta',
                                (COALESCE(jsonb_array_length(job.spread_checkpoint_json->'AUDUSD'->'quote_state'->'ask_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'EURUSD'->'quote_state'->'ask_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'GBPUSD'->'quote_state'->'ask_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'NZDUSD'->'quote_state'->'ask_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCAD'->'quote_state'->'ask_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDCHF'->'quote_state'->'ask_ticks'),0)+
                                 COALESCE(jsonb_array_length(job.spread_checkpoint_json->'USDJPY'->'quote_state'->'ask_ticks'),0))
                                - COALESCE((session.progress_started_json->>'ask_ticks')::bigint,0)
                        )
                    FROM research_tournament_jobs AS job
                    WHERE session.job_id=job.job_id
                      AND session.status IN ('running','starting','resume_queued')
                """)
        except Exception:
            logger.exception("Could not close research work-session interval; job_id=%s", job_id)
        heartbeat_stop.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=2)
        market_data_lease_stop.set()
        if market_data_lease_thread is not None:
            market_data_lease_thread.join(timeout=2)
        if market_data_lease_owner is not None:
            try:
                _release_market_data_lease(market_data_lease_owner)
            except Exception:
                logger.exception("Could not release research market-data lease; job_id=%s", job_id)


@app.get("/research/control")
def get_research_control(x_start_key: str | None = Header(default=None)):
    """Read the live research switch. OFF=enabled; ON=paused."""
    _require_start_key(x_start_key)
    with _connect() as conn:
        row = conn.execute("SELECT enabled, updated_at, updated_by FROM research_runtime_control WHERE id=1").fetchone()
    if not row:
        raise HTTPException(status_code=503, detail="Research control state is not initialized.")
    return {"enabled": bool(row[0]), "switch": "OFF" if row[0] else "ON",
            "updated_at": row[1].isoformat(), "updated_by": row[2],
            "research_only": True, "execution_enabled": False, "orders_submitted": False}


@app.put("/research/control")
def set_research_control(
    enabled: bool = Query(..., description="true=OFF/resume research; false=ON/pause research"),
    x_start_key: str | None = Header(default=None),
):
    """Change the research switch immediately, without a Render deployment."""
    _require_start_key(x_start_key)
    with _connect() as conn:
        row = conn.execute("""
            INSERT INTO research_runtime_control (id, enabled, updated_by)
            VALUES (1, %s, 'api')
            ON CONFLICT (id) DO UPDATE
            SET enabled=EXCLUDED.enabled, updated_at=NOW(), updated_by='api'
            RETURNING enabled, updated_at, updated_by
        """, (enabled,)).fetchone()
    logger.warning("RESEARCH_CONTROL stage=updated enabled=%s", bool(row[0]))
    return {"enabled": bool(row[0]), "switch": "OFF" if row[0] else "ON",
            "updated_at": row[1].isoformat(), "updated_by": row[2],
            "active_jobs_pause_at_safe_checkpoint": not bool(row[0]),
            "research_only": True, "execution_enabled": False, "orders_submitted": False}


@app.post("/research/strategy-switch/shadow")
def record_conditional_strategy_shadow_decision(
    payload: dict = Body(...),
    x_start_key: str | None = Header(default=None),
):
    """Persist one exact-cell strategy assignment decision in shadow mode only."""
    _require_start_key(x_start_key)
    if _research_runs_paused():
        raise HTTPException(status_code=423, detail="Research is paused by the runtime switch.")
    if (os.getenv("MODE", "DEMO").strip().upper() != "DEMO"
            or os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true"):
        raise HTTPException(status_code=403, detail="Shadow strategy research requires DEMO-only configuration.")
    context = payload.get("context") if isinstance(payload, dict) else None
    research_job_id = payload.get("research_job_id") if isinstance(payload, dict) else None
    policy_config = payload.get("config") if isinstance(payload, dict) else None
    if (not isinstance(context, dict) or not isinstance(research_job_id, str)
            or not research_job_id.strip() or not isinstance(policy_config, dict)):
        raise HTTPException(status_code=422, detail="context, research_job_id and config are required.")
    fields = ("symbol", "direction", "regime", "session", "exit_profile")
    try:
        cell = {field: context[field].strip() for field in fields}
        for field in ("symbol", "direction", "regime", "session"):
            cell[field] = cell[field].upper()
        cell_key = hashlib.sha256(
            json.dumps(cell, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    except (KeyError, AttributeError, TypeError):
        raise HTTPException(status_code=422, detail="A complete strategy context cell is required.")
    now = datetime.now(timezone.utc)
    now_seconds = now.timestamp()
    with _connect() as conn:
        job_row = conn.execute("""
            SELECT status, result_json, updated_at
            FROM research_tournament_jobs
            WHERE job_id=%s
        """, (research_job_id.strip(),)).fetchone()
    if not job_row:
        raise HTTPException(status_code=404, detail="Research job was not found.")
    if job_row[0] != "completed" or not isinstance(job_row[1], dict):
        raise HTTPException(status_code=409, detail="Only completed research jobs can supply specialist evidence.")
    if (job_row[1].get("result_schema_version") != 1
            or job_row[1].get("research_only") is not True
            or job_row[1].get("execution_enabled") is not False
            or job_row[1].get("orders_submitted") is not False):
        raise HTTPException(status_code=409, detail="Research job result does not satisfy the read-only research contract.")
    tournament_report = job_row[1].get("tournament")
    if not isinstance(tournament_report, dict):
        raise HTTPException(status_code=409, detail="Completed job has no tournament evidence.")
    partition_counts = tournament_report.get("specialist_partition_counts")
    if (not isinstance(partition_counts, dict)
            or any(isinstance(partition_counts.get(field), bool)
                   or not isinstance(partition_counts.get(field), int)
                   or partition_counts.get(field) < 1
                   for field in ("training_observations", "specialist_validation_observations",
                                 "independent_switching_holdout_observations"))):
        raise HTTPException(
            status_code=409,
            detail="Research job lacks a complete purged three-way specialist validation and switching holdout.",
        )
    specialist_report = tournament_report.get("specialist_validation")
    validation_rows = specialist_report.get("validation_results") if isinstance(specialist_report, dict) else None
    if not isinstance(validation_rows, list):
        raise HTTPException(status_code=409, detail="Completed job has no persisted specialist validation report.")
    switching_report = tournament_report.get("conditional_strategy_switching_replay")
    replay_policy = switching_report.get("policy_config") if isinstance(switching_report, dict) else None
    replay_comparison = (
        switching_report.get("paired_opportunity_comparison")
        if isinstance(switching_report, dict) else None
    )
    replay_minimums = (
        switching_report.get("minimum_evidence_requirements")
        if isinstance(switching_report, dict) else None
    )
    replay_counts = {
        "independent_replay_cluster_count": (
            switching_report.get("independent_replay_cluster_count")
            if isinstance(switching_report, dict) else None
        ),
        "paired_opportunities": replay_comparison.get("count")
            if isinstance(replay_comparison, dict) else None,
        "switch_events": switching_report.get("switch_count")
            if isinstance(switching_report, dict) else None,
    }
    required_replay_minimums = {
        "independent_replay_clusters": 30,
        "paired_opportunities": 30,
        "switch_events": 5,
    }
    replay_count_gate = isinstance(replay_minimums, dict) and all(
        isinstance(replay_counts[field], int)
        and not isinstance(replay_counts[field], bool)
        and replay_minimums.get(minimum_field) == required
        and replay_counts[field] >= required
        for field, minimum_field, required in (
            ("independent_replay_cluster_count", "independent_replay_clusters", 30),
            ("paired_opportunities", "paired_opportunities", 30),
            ("switch_events", "switch_events", 5),
        )
    )
    replay_hash = switching_report.get("validation_data_hash") if isinstance(switching_report, dict) else None
    if (not isinstance(switching_report, dict)
            or switching_report.get("status") != "REPLAY_COMPLETED"
            or switching_report.get("evidence_status") != "ELIGIBLE_FOR_RESEARCH_REVIEW_ONLY"
            or switching_report.get("research_review_eligible") is not True
            or switching_report.get("promotion_eligible") is not False
            or not replay_count_gate
            or not isinstance(replay_hash, str) or not replay_hash.strip()
            or not isinstance(replay_policy, dict)
            or replay_policy.get("walk_forward_verified") is not True
            or replay_policy.get("validation_data_hash") != replay_hash
            or replay_policy.get("calibration_id") != f"independent-switch-replay-v1:{replay_hash[:16]}"):
        raise HTTPException(
            status_code=409,
            detail="Completed job lacks sufficient independent walk-forward switching replay calibration.",
        )
    canonical_evidence = {
        "research_job_id": research_job_id.strip(),
        "code_revision": job_row[1].get("code_revision"),
        "timeframe": job_row[1].get("timeframe"),
        "history_coverage": job_row[1].get("history_coverage"),
        "historical_spread_costs": job_row[1].get("historical_spread_costs"),
        "specialist_validation": specialist_report,
        "conditional_strategy_switching_replay": switching_report,
        "specialist_partition_counts": partition_counts,
        "cost_model": tournament_report.get("cost_model"),
    }
    validation_data_hash = hashlib.sha256(
        json.dumps(canonical_evidence, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    validated_at = job_row[2].isoformat() if job_row[2] else None
    if not validated_at:
        raise HTTPException(status_code=409, detail="Research job completion timestamp is unavailable.")
    candidates = []
    evidence_rejections = []
    for validation_row in validation_rows:
        if not isinstance(validation_row, dict):
            continue
        if any(validation_row.get(field) != cell[field] for field in fields):
            continue
        if validation_row.get("status") != "VALIDATED_FOR_THIS_CELL":
            continue
        if validation_row.get("risk_metrics_status") != "COMPLETE" or validation_row.get("max_drawdown_r") is None:
            evidence_rejections.append({
                "strategy": validation_row.get("strategy"),
                "strategy_version": validation_row.get("strategy_version"),
                "reason": "HOLDOUT_RISK_METRICS_INCOMPLETE",
            })
            continue
        risk_metrics = {**validation_row, "validation_data_hash": validation_data_hash}
        try:
            candidate = normalize_validated_specialist(
                validation_row, risk_metrics,
                validation_data_hash=validation_data_hash,
                validated_at=validated_at,
            )
        except (TypeError, ValueError) as exc:
            evidence_rejections.append({
                "strategy": validation_row.get("strategy"),
                "strategy_version": validation_row.get("strategy_version"),
                "reason": "AUTHORITATIVE_EVIDENCE_INVALID",
                "detail": str(exc),
            })
            continue
        candidates.append(candidate)
    # Caller-supplied thresholds are never trusted. The exact policy values
    # must come from the completed job's independently replayed, later holdout.
    config = {
        **replay_policy,
        "walk_forward_verified": True,
        "calibration_id": f"research-job:{research_job_id.strip()}:{validation_data_hash[:16]}",
        "validation_data_hash": validation_data_hash,
    }
    evidence_source = {
        "type": "completed_research_tournament",
        "research_job_id": research_job_id.strip(),
        "validation_data_hash": validation_data_hash,
        "validated_at": validated_at,
        "code_revision": job_row[1].get("code_revision"),
        "specialist_partition_counts": partition_counts,
        "candidate_count": len(candidates),
        "rejected_candidate_count": len(evidence_rejections),
    }
    with _connect() as conn:
        # Lock the completed research row through the assignment/event commit.
        # This prevents evidence changing between the earlier validation read and
        # the durable shadow decision write.
        locked_job = conn.execute("""
            SELECT status, result_json, updated_at
            FROM research_tournament_jobs
            WHERE job_id=%s
            FOR SHARE
        """, (research_job_id.strip(),)).fetchone()
        if (not locked_job or locked_job[0] != "completed"
                or locked_job[1] != job_row[1] or locked_job[2] != job_row[2]):
            raise HTTPException(status_code=409, detail="Research evidence changed before the shadow assignment could be committed.")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (cell_key,))
        stored = conn.execute("""
            SELECT assignment_json, switch_state_json
            FROM conditional_strategy_shadow_assignments
            WHERE cell_key=%s
            FOR UPDATE
        """, (cell_key,)).fetchone()
        current_assignment = stored[0] if stored else None
        switch_state = stored[1] if stored and isinstance(stored[1], dict) else {}
        try:
            decision = evaluate_strategy_switch(
                context=context, candidates=candidates,
                current_assignment=current_assignment,
                switch_state=switch_state, now=now_seconds, config=config,
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        next_assignment = current_assignment
        next_state = dict(switch_state)
        if decision["status"] in {"PROPOSE_INITIAL_ASSIGNMENT", "PROPOSE_SWITCH"}:
            next_assignment = decision.get("selected")
            next_state = {
                "pending_challenger": None,
                "consecutive_confirmations": 0,
                "incumbent_assigned_at": now.isoformat(),
            }
        elif decision["status"] == "HOLD_CANDIDATE":
            next_state["pending_challenger"] = decision.get("pending_challenger")
            next_state["consecutive_confirmations"] = decision.get("consecutive_confirmations", 0)
        else:
            next_state["pending_challenger"] = None
            next_state["consecutive_confirmations"] = 0
        conn.execute("""
            INSERT INTO conditional_strategy_shadow_assignments (
                cell_key, symbol, direction, regime, session, exit_profile,
                assignment_json, switch_state_json, updated_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,NOW())
            ON CONFLICT (cell_key) DO UPDATE SET
                assignment_json=EXCLUDED.assignment_json,
                switch_state_json=EXCLUDED.switch_state_json,
                updated_at=NOW()
        """, (
            cell_key, cell["symbol"], cell["direction"], cell["regime"],
            cell["session"], cell["exit_profile"],
            json.dumps(next_assignment, allow_nan=False) if next_assignment is not None else None,
            json.dumps(next_state, allow_nan=False),
        ))
        selected = decision.get("selected") or {}
        incumbent = decision.get("incumbent") or {}
        conn.execute("""
            INSERT INTO conditional_strategy_shadow_events (
                cell_key, decision_status, decision_reason, selected_strategy,
                selected_version, incumbent_strategy, incumbent_version,
                calibration_id, decision_json, research_only,
                execution_enabled, orders_submitted, live_trading_enabled
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,TRUE,FALSE,FALSE,FALSE)
        """, (
            cell_key, decision["status"], decision["reason"],
            selected.get("strategy"), selected.get("strategy_version"),
            incumbent.get("strategy"), incumbent.get("strategy_version"),
            decision.get("calibration_id"),
            json.dumps({**decision, "evidence_source": evidence_source,
                        "evidence_rejections": evidence_rejections}, allow_nan=False),
        ))
    return {
        **decision,
        "cell_key": cell_key,
        "evidence_source": evidence_source,
        "evidence_rejections": evidence_rejections,
        "persisted_assignment": next_assignment,
        "switch_state": next_state,
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False, "live_trading_enabled": False,
    }


@app.get("/research/strategy-switch/shadow")
def get_conditional_strategy_shadow_state(
    symbol: str = Query(..., min_length=6, max_length=12),
    direction: str = Query(..., pattern="^(BUY|SELL)$"),
    regime: str = Query(..., min_length=1, max_length=40),
    market_session: str = Query(..., min_length=1, max_length=40),
    exit_profile: str = Query(..., min_length=1, max_length=80),
    x_start_key: str | None = Header(default=None),
):
    """Read the persisted shadow assignment and append-only decision history for one exact cell."""
    _require_start_key(x_start_key)
    cell = {
        "symbol": symbol.strip().upper(),
        "direction": direction.strip().upper(),
        "regime": regime.strip().upper(),
        "session": market_session.strip().upper(),
        "exit_profile": exit_profile.strip(),
    }
    cell_key = hashlib.sha256(
        json.dumps(cell, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with _connect() as conn:
        assignment = conn.execute("""
            SELECT assignment_json, switch_state_json, updated_at
            FROM conditional_strategy_shadow_assignments
            WHERE cell_key=%s
        """, (cell_key,)).fetchone()
        events = conn.execute("""
            SELECT event_id, observed_at, decision_status, decision_reason,
                   selected_strategy, selected_version, incumbent_strategy,
                   incumbent_version, calibration_id, decision_json
            FROM conditional_strategy_shadow_events
            WHERE cell_key=%s
            ORDER BY observed_at DESC, event_id DESC
            LIMIT 50
        """, (cell_key,)).fetchall()
    return {
        "cell": cell,
        "cell_key": cell_key,
        "assignment": assignment[0] if assignment else None,
        "switch_state": assignment[1] if assignment else {},
        "updated_at": assignment[2].isoformat() if assignment and assignment[2] else None,
        "events": [{
            "event_id": row[0],
            "observed_at": row[1].isoformat() if row[1] else None,
            "decision_status": row[2], "decision_reason": row[3],
            "selected_strategy": row[4], "selected_version": row[5],
            "incumbent_strategy": row[6], "incumbent_version": row[7],
            "calibration_id": row[8], "decision": row[9],
        } for row in events],
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False, "live_trading_enabled": False,
    }


@app.post("/research/sessions/register", status_code=202)
def register_research_session(
    x_start_key: str | None = Header(default=None),
    x_research_session_id: str | None = Header(default=None),
    x_research_session_attempt: str | None = Header(default=None),
    x_research_schedule_cron: str | None = Header(default=None),
):
    """Register a scheduled trigger before runtime-switch or queue decisions."""
    _require_start_key(x_start_key)
    session_id = (x_research_session_id if isinstance(x_research_session_id, str) else "").strip()
    run_id = session_id.split(":", 1)[0] if session_id else ""
    if not session_id or len(session_id) > 160 or not run_id:
        raise HTTPException(status_code=400, detail="A valid scheduled session identifier is required.")
    try:
        run_attempt = max(1, int(x_research_session_attempt if isinstance(x_research_session_attempt, str) else "1"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid research session attempt.")
    with _connect() as conn:
        enabled_row = conn.execute(
            "SELECT enabled FROM research_runtime_control WHERE id=1"
        ).fetchone()
        runtime_enabled = bool(enabled_row and enabled_row[0])
        conn.execute("""
            INSERT INTO research_tournament_sessions (
                session_id, workflow_run_id, workflow_attempt, session_date_eat,
                scheduled_cron, status, session_number
            ) VALUES (
                %s, %s, %s, (NOW() AT TIME ZONE 'Africa/Nairobi')::date,
                %s, %s,
                CASE %s
                    WHEN '0 2 * * *' THEN 1 WHEN '33 3 * * *' THEN 2
                    WHEN '7 5 * * *' THEN 3 WHEN '40 6 * * *' THEN 4
                    WHEN '13 8 * * *' THEN 5 WHEN '47 9 * * *' THEN 6
                    WHEN '20 11 * * *' THEN 7 WHEN '53 12 * * *' THEN 8
                    WHEN '27 14 * * *' THEN 9 WHEN '0 16 * * *' THEN 10
                    ELSE NULL END
            )
            ON CONFLICT (workflow_run_id, workflow_attempt) DO UPDATE
            SET scheduled_cron=COALESCE(EXCLUDED.scheduled_cron, research_tournament_sessions.scheduled_cron)
        """, (session_id, run_id, run_attempt, x_research_schedule_cron,
              "registered" if runtime_enabled else "runtime_paused", x_research_schedule_cron))
    return {
        "session_id": session_id,
        "registered": True,
        "runtime_enabled": runtime_enabled,
        "counts_as_work": False,
        "research_only": True, "execution_enabled": False, "orders_submitted": False,
    }


@app.post("/research/tournament", status_code=202)
def start_research_tournament(
    timeframe: str = Query(default="M15", pattern="^(M15|H1)$"),
    pages: int = Query(default=12, ge=1, le=12),
    x_start_key: str | None = Header(default=None),
    x_research_session_id: str | None = Header(default=None),
    x_research_session_attempt: str | None = Header(default=None),
    x_research_schedule_cron: str | None = Header(default=None),
):
    """Queue bounded DEMO-only candle research; this endpoint cannot submit orders."""
    _require_start_key(x_start_key)
    if _research_runs_paused():
        raise HTTPException(status_code=423, detail="Research is paused by the runtime switch. Turn the switch OFF to resume.")
    if (os.getenv("MODE", "DEMO").strip().upper() != "DEMO"
            or os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true"):
        raise HTTPException(status_code=403, detail="Research requires DEMO-only configuration.")
    # Scheduled workflow run/attempt is the idempotency key. Manual starts
    # without these headers do not consume the daily session quota.
    session_id = (x_research_session_id if isinstance(x_research_session_id, str) else "").strip()
    run_id = session_id.split(":", 1)[0] if session_id else ""
    schedule_cron = x_research_schedule_cron if isinstance(x_research_schedule_cron, str) else None
    schedule_cron = schedule_cron if isinstance(schedule_cron, str) else None
    try:
        run_attempt = max(1, int(x_research_session_attempt if isinstance(x_research_session_attempt, str) else "1"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid research session attempt.")
    if session_id and (len(session_id) > 160 or not run_id):
        raise HTTPException(status_code=400, detail="Invalid research session identifier.")
    job_id = uuid4().hex
    with _connect() as conn:
        # Serialize queue admission so simultaneous requests cannot start two
        # long-running cTrader history collectors on the same account.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (2026122201,))
        conn.execute("""
            DELETE FROM research_tournament_jobs
            WHERE created_at < NOW() - INTERVAL '30 days'
              AND status IN ('completed','failed')
        """)
        active = conn.execute("""
            SELECT job_id,status,timeframe,pages FROM research_tournament_jobs
            WHERE status IN ('queued','starting','running','paused')
            ORDER BY created_at DESC LIMIT 1
        """).fetchone()
        if active:
            active_job_id, active_status, active_timeframe, active_pages = active
            if session_id:
                conn.execute("""
                    INSERT INTO research_tournament_sessions (
                        session_id, workflow_run_id, workflow_attempt, session_date_eat,
                        scheduled_cron, job_id, status, session_number
                    ) VALUES (
                        %s, %s, %s, (NOW() AT TIME ZONE 'Africa/Nairobi')::date,
                        %s, %s,
                        CASE WHEN %s IN ('running','starting') THEN 'monitor_only' ELSE 'resume_queued' END,
                        CASE %s
                            WHEN '0 2 * * *' THEN 1 WHEN '33 3 * * *' THEN 2
                            WHEN '7 5 * * *' THEN 3 WHEN '40 6 * * *' THEN 4
                            WHEN '13 8 * * *' THEN 5 WHEN '47 9 * * *' THEN 6
                            WHEN '20 11 * * *' THEN 7 WHEN '53 12 * * *' THEN 8
                            WHEN '27 14 * * *' THEN 9 WHEN '0 16 * * *' THEN 10
                            ELSE NULL END
                    )
                    ON CONFLICT (workflow_run_id, workflow_attempt) DO UPDATE
                    SET job_id=EXCLUDED.job_id,
                        status=EXCLUDED.status
                """, (session_id, run_id, run_attempt, schedule_cron,
                      active_job_id, active_status, schedule_cron))
            if active_status == "paused":
                conn.execute("""
                    UPDATE research_tournament_jobs
                    SET status='queued', progress_stage='resume_queued',
                        heartbeat_at=NOW(), updated_at=NOW(), error_code=NULL
                    WHERE job_id=%s AND status='paused'
                """, (active_job_id,))
                active_status = "queued"
            logger.info(
                "RESEARCH_QUEUE stage=existing_active_job_reused job_id=%s status=%s",
                active_job_id, active_status,
            )
            return {
                "job_id": str(active_job_id), "status": str(active_status),
                "timeframe": str(active_timeframe), "pages": int(active_pages),
                "symbols": list(MAJOR_PAIRS), "reused_existing_job": True,
                "research_only": True, "execution_enabled": False,
                "orders_submitted": False,
            }
        conn.execute("""
            INSERT INTO research_tournament_jobs (job_id,status,timeframe,pages)
            VALUES (%s,'queued',%s,%s)
        """, (job_id, timeframe, pages))
        if session_id:
            conn.execute("""
                INSERT INTO research_tournament_sessions (
                    session_id, workflow_run_id, workflow_attempt, session_date_eat,
                    scheduled_cron, job_id, status, session_number
                ) VALUES (
                    %s, %s, %s, (NOW() AT TIME ZONE 'Africa/Nairobi')::date,
                    %s, %s, 'accepted',
                    CASE %s
                        WHEN '0 2 * * *' THEN 1 WHEN '33 3 * * *' THEN 2
                        WHEN '7 5 * * *' THEN 3 WHEN '40 6 * * *' THEN 4
                        WHEN '13 8 * * *' THEN 5 WHEN '47 9 * * *' THEN 6
                        WHEN '20 11 * * *' THEN 7 WHEN '53 12 * * *' THEN 8
                        WHEN '27 14 * * *' THEN 9 WHEN '0 16 * * *' THEN 10
                        ELSE NULL END
                )
                ON CONFLICT (workflow_run_id, workflow_attempt) DO UPDATE
                SET job_id=EXCLUDED.job_id, status=EXCLUDED.status
            """, (session_id, run_id, run_attempt, schedule_cron,
                  job_id, schedule_cron))
    logger.info("RESEARCH_QUEUE stage=job_queued job_id=%s timeframe=%s pages=%s", job_id, timeframe, pages)
    return {
        "job_id": job_id, "status": "queued", "timeframe": timeframe,
        "pages": pages, "symbols": list(MAJOR_PAIRS),
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False,
    }


@app.get("/research/sessions/daily")
def get_research_sessions_daily(
    session_date: date | None = Query(default=None),
    x_start_key: str | None = Header(default=None),
):
    """Auditable EAT daily accounting; monitor-only starts never count as work."""
    _require_start_key(x_start_key)
    with _connect() as conn:
        rows = conn.execute("""
            SELECT status, COUNT(*),
                   COALESCE(SUM(work_seconds + CASE
                       WHEN status='running' AND work_started_at IS NOT NULL
                       THEN GREATEST(0, EXTRACT(EPOCH FROM (NOW() - work_started_at)))
                       ELSE 0 END), 0),
                   COUNT(*) FILTER (WHERE work_seconds > 0 OR
                       (status='running' AND work_started_at IS NOT NULL))
            FROM research_tournament_sessions
            WHERE session_date_eat=COALESCE(
                %s, (NOW() AT TIME ZONE 'Africa/Nairobi')::date
            )
            GROUP BY status
        """, (session_date if isinstance(session_date, date) else None,)).fetchall()
        details = conn.execute("""
            SELECT session_id, workflow_run_id, workflow_attempt, session_number,
                   scheduled_cron, job_id, status, requested_at, work_started_at,
                   work_finished_at,
                   work_seconds + CASE
                       WHEN status='running' AND work_started_at IS NOT NULL
                       THEN GREATEST(0, EXTRACT(EPOCH FROM (NOW() - work_started_at)))
                       ELSE 0 END,
                   progress_started_json, progress_snapshot_json, checkpoint_delta_json,
                   error_code
            FROM research_tournament_sessions
            WHERE session_date_eat=COALESCE(
                %s, (NOW() AT TIME ZONE 'Africa/Nairobi')::date
            )
            ORDER BY requested_at
        """, (session_date if isinstance(session_date, date) else None,)).fetchall()
    totals = {str(row[0]): {"sessions": int(row[1]), "work_seconds": float(row[2]),
                            "sessions_with_work": int(row[3])} for row in rows}
    # A queued/resume handoff counts only after measurable worker time accrued.
    # This prevents M1-blocked or monitor-only workflow starts consuming quota.
    work_sessions = sum(item["sessions_with_work"] for item in totals.values())
    return {
        "session_date_eat": ((session_date if isinstance(session_date, date) else None) or (datetime.now(timezone.utc) + timedelta(hours=3)).date()).isoformat(),
        "daily_quota": 10, "sessions_with_actual_work": work_sessions,
        "quota_remaining": max(0, 10 - work_sessions),
        "totals_by_status": totals,
        "sessions": [{
            "session_id": row[0], "workflow_run_id": row[1],
            "workflow_attempt": row[2], "session_number": row[3],
            "scheduled_cron": row[4], "job_id": row[5], "status": row[6],
            "requested_at": row[7].isoformat() if row[7] else None,
            "work_started_at": row[8].isoformat() if row[8] else None,
            "work_finished_at": row[9].isoformat() if row[9] else None,
            "work_seconds": float(row[10] or 0),
            "progress_started": row[11] or {},
            "progress_finished": row[12] or {},
            "checkpoint_delta": row[13] or {},
            "error_code": row[14],
        } for row in details],
        "research_only": True, "execution_enabled": False, "orders_submitted": False,
    }


@app.get("/research/tournament/{job_id}")
def get_research_tournament_job(
    job_id: str, x_start_key: str | None = Header(default=None),
):
    """Read the persisted summary of a read-only DEMO research run."""
    _require_start_key(x_start_key)
    with _connect() as conn:
        # The durable queue worker owns stale-job recovery; polling must not
        # race recovery by marking a retryable job terminal.
        row = conn.execute("""
            SELECT status,timeframe,pages,created_at,updated_at,result_json,error_code,
                   progress_stage,heartbeat_at,history_checkpoint_json,spread_checkpoint_json,
                   market_data_released_at,attempts,interruptions
            FROM research_tournament_jobs WHERE job_id=%s
        """, (job_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Research job was not found.")
    (status,timeframe,pages,created_at,updated_at,result_json,error_code,
     progress_stage,heartbeat_at,history_checkpoint_json,spread_checkpoint_json,
     market_data_released_at,attempts,interruptions) = row
    if status == "completed":
        # Surface persisted safety claims verbatim; do not mask unsafe or absent flags.
        persisted_flags = result_json if isinstance(result_json, dict) else {}
        research_only = persisted_flags.get("research_only")
        execution_enabled = persisted_flags.get("execution_enabled")
        orders_submitted = persisted_flags.get("orders_submitted")
    else:
        research_only, execution_enabled, orders_submitted = True, False, False
    history_state = history_checkpoint_json if isinstance(history_checkpoint_json, dict) else {}
    spread_state = spread_checkpoint_json if isinstance(spread_checkpoint_json, dict) else {}
    history_by_symbol = {}
    for symbol, checkpoint in history_state.items():
        checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
        candles = checkpoint.get("candles") or []
        metadata = checkpoint.get("metadata") or {}
        history_by_symbol[symbol] = {
            "pages_fetched": int(checkpoint.get("pages_fetched") or 0),
            "candles_saved": len(candles),
            "complete": bool(checkpoint.get("complete")),
            "cursor": checkpoint.get("cursor"),
            "coverage_ratio": metadata.get("coverage_ratio"),
            "missing_bar_count": metadata.get("missing_bar_count"),
        }
    spread_by_symbol = {}
    for symbol, checkpoint in spread_state.items():
        checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
        quote_state = checkpoint.get("quote_state") or {}
        spread_by_symbol[symbol] = {
            "complete": bool(checkpoint.get("complete")),
            "pages_fetched": int(quote_state.get("total_pages") or quote_state.get("page_count") or 0),
            "paired_quote_count": int(checkpoint.get("paired_quote_count") or 0),
        }
    progress = {
        "stage": progress_stage or status,
        "history_symbols_completed": sum(1 for item in history_by_symbol.values() if item["complete"]),
        "history_symbols_total": len(MAJOR_PAIRS),
        "history_pages_fetched": sum(item["pages_fetched"] for item in history_by_symbol.values()),
        "history_page_limit": int(pages) * len(MAJOR_PAIRS),
        "history_candles_saved": sum(item["candles_saved"] for item in history_by_symbol.values()),
        "history_by_symbol": history_by_symbol,
        "spread_symbols_completed": sum(1 for item in spread_by_symbol.values() if item["complete"]),
        "spread_symbols_started": len(spread_by_symbol),
        "spread_by_symbol": spread_by_symbol,
        "market_data_released": market_data_released_at is not None,
        "attempts": int(attempts or 0),
        "interruptions": int(interruptions or 0),
        "heartbeat_at": heartbeat_at.isoformat() if heartbeat_at else None,
    }
    return {
        "job_id": job_id, "status": status, "timeframe": timeframe,
        "pages": pages, "created_at": created_at.isoformat(),
        "updated_at": updated_at.isoformat(),
        "progress": progress,
        "result": result_json, "error_code": error_code,
        "research_only": research_only,
        "execution_enabled": execution_enabled,
        "orders_submitted": orders_submitted,
    }


@app.get("/research/tournament/{job_id}/samples")
def get_research_tournament_samples(
    job_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=1000000),
    x_start_key: str | None = Header(default=None),
):
    """Read a bounded page of persisted, decision-time supervised research samples."""
    _require_start_key(x_start_key)
    with _connect() as conn:
        job = conn.execute(
            "SELECT status FROM research_tournament_jobs WHERE job_id=%s",
            (job_id,),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Research job was not found.")
        total = conn.execute(
            "SELECT COUNT(*) FROM research_supervised_samples WHERE job_id=%s",
            (job_id,),
        ).fetchone()[0]
        rows = conn.execute("""
            SELECT sample_index,symbol,strategy,regime,direction,
                   entry_timestamp,label_end_timestamp,independence_group,
                   features_json,target,net_pips,net_r,cluster_sample_weight
            FROM research_supervised_samples
            WHERE job_id=%s
            ORDER BY entry_timestamp,symbol,direction,strategy,sample_index
            LIMIT %s OFFSET %s
        """, (job_id, limit, offset)).fetchall()
    fields = (
        "sample_index", "symbol", "strategy", "regime", "direction",
        "entry_timestamp", "label_end_timestamp", "independence_group",
        "features", "target", "net_pips", "net_r", "cluster_sample_weight",
    )
    return {
        "job_id": job_id,
        "job_status": job[0],
        "total_samples": total,
        "limit": limit,
        "offset": offset,
        "samples": [
            {
                **dict(zip(fields, row)),
                # Keep the public API key stable across database row factories.
                "features": (
                    row[8] if not isinstance(row, dict)
                    else row.get("features", row.get("features_json", {}))
                ),
            }
            for row in rows
        ],
        "research_only": True,
        "orders_submitted": False,
    }


@app.get("/oauth/start")
def oauth_start(x_start_key: str | None = Header(default=None)):
    _require_start_key(x_start_key)
    redirect_uri = validate_redirect_uri(_required("CTRADER_REDIRECT_URI"))
    state = generate_oauth_state()
    _init_schema()
    with _connect() as conn:
        conn.execute("DELETE FROM oauth_pending_states WHERE expires_at < NOW()")
        conn.execute(
            "INSERT INTO oauth_pending_states (state_hash, expires_at) VALUES (%s, %s)",
            (_state_hash(state), datetime.now(timezone.utc) + timedelta(minutes=10)),
        )
    query = urlencode({
        "client_id": _required("CTRADER_CLIENT_ID"),
        "redirect_uri": redirect_uri,
        "scope": "trading",
        "product": "web",
        "state": state,
    })
    return RedirectResponse("https://id.ctrader.com/my/settings/openapi/grantingaccess/?" + query, status_code=302)


@app.get("/oauth/callback", response_class=HTMLResponse)
def oauth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    errorCode: str | None = Query(default=None),
):
    if error or errorCode:
        raise HTTPException(status_code=400, detail="cTrader authorization was not completed.")
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing OAuth callback parameters.")
    redirect_uri = validate_redirect_uri(_required("CTRADER_REDIRECT_URI"))
    _init_schema()
    with _connect() as conn:
        row = conn.execute(
            "DELETE FROM oauth_pending_states WHERE state_hash = %s AND expires_at > NOW() RETURNING state_hash",
            (_state_hash(state),),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="OAuth state expired or already used.")
    try:
        tokens = exchange_authorization_code(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            code=code,
            redirect_uri=redirect_uri,
        )
        cipher = _cipher()
        access_enc = cipher.encrypt(tokens.access_token.encode()).decode()
        refresh_enc = cipher.encrypt(tokens.refresh_token.encode()).decode()
        expiry = datetime.now(timezone.utc) + timedelta(seconds=tokens.expires_in)
        with _connect() as conn:
            conn.execute("""
                INSERT INTO ctrader_credentials
                    (id, access_token_enc, refresh_token_enc, token_type, expires_at, updated_at)
                VALUES (1, %s, %s, %s, %s, NOW())
                ON CONFLICT (id) DO UPDATE SET
                    access_token_enc = EXCLUDED.access_token_enc,
                    refresh_token_enc = EXCLUDED.refresh_token_enc,
                    token_type = EXCLUDED.token_type,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = NOW()
            """, (access_enc, refresh_enc, tokens.token_type, expiry))
    except (CTraderAuthError, RuntimeError, InvalidToken) as exc:
        raise HTTPException(status_code=502, detail="Secure cTrader token exchange or storage failed.") from exc
    return HTMLResponse(
        "<h2>cTrader authorization received</h2><p>Encrypted credentials stored. "
        "This service is in DEMO-only mode. You may close this page.</p>",
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@app.get("/ctrader/account-state")
def ctrader_demo_account_state(
    account_id: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Return a read-only DEMO balance, equity and open-position snapshot."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        from ctrader_account_state import fetch_demo_account_state
        return fetch_demo_account_state(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            access_token=access_token,
            account_id=account_id,
        )
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Read-only cTrader DEMO account-state retrieval failed.") from exc


@app.get("/ctrader/conversion-quotes")
def ctrader_demo_conversion_quotes(
    account_id: int = Query(..., gt=0),
    source_asset_id: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Return fresh broker conversion quotes into the verified account deposit currency."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        common = {
            "client_id": _required("CTRADER_CLIENT_ID"),
            "client_secret": _required("CTRADER_CLIENT_SECRET"),
            "access_token": access_token,
            "account_id": account_id,
        }
        account = fetch_demo_account_state(**common)
        if not account.get("account_classification_confirmed") or account.get("mode") != "DEMO":
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        deposit_asset_id = account.get("deposit_asset_id")
        if not isinstance(deposit_asset_id, int) or deposit_asset_id <= 0:
            raise HTTPException(status_code=409, detail="Account deposit currency is unavailable.")
        return fetch_demo_conversion_quotes(
            **common, source_asset_id=source_asset_id,
            deposit_asset_id=deposit_asset_id,
        )
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Read-only DEMO conversion quote retrieval failed.") from exc


@app.get("/ctrader/deal-history")
def ctrader_demo_deal_history(
    account_id: int = Query(..., gt=0),
    from_timestamp: int = Query(..., gt=0),
    to_timestamp: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Read-only broker deal history for reconciliation; never submits or cancels orders."""
    _require_start_key(x_start_key)
    if to_timestamp <= from_timestamp or to_timestamp - from_timestamp > 604800000:
        raise HTTPException(status_code=400, detail="History window must be positive and no longer than seven days.")
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        common = {
            "client_id": _required("CTRADER_CLIENT_ID"),
            "client_secret": _required("CTRADER_CLIENT_SECRET"),
            "access_token": access_token,
            "account_id": account_id,
        }
        account = fetch_demo_account_state(**common)
        if account.get("mode") != "DEMO" or account.get("account_id") != account_id or not account.get("account_classification_confirmed"):
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        history = fetch_demo_daily_history(
            **common, from_timestamp=from_timestamp, to_timestamp=to_timestamp,
        )
        from google.protobuf.json_format import MessageToDict
        deals_response = history["deals"]
        deals = [
            MessageToDict(deal, preserving_proto_field_name=True)
            for deal in deals_response.deal
        ]
        return {
            "mode": "DEMO",
            "account_id": account_id,
            "read_only": True,
            "orders_submitted": False,
            "history_complete": not bool(getattr(deals_response, "hasMore", False)),
            "has_more": bool(getattr(deals_response, "hasMore", False)),
            "deal_count": len(deals),
            "deals": deals,
        }
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError, KeyError) as exc:
        logger.exception("Read-only DEMO deal-history retrieval failed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Read-only DEMO deal-history retrieval failed.") from exc


@app.get("/ctrader/order-history")
def ctrader_demo_order_history(
    account_id: int = Query(..., gt=0),
    from_timestamp: int = Query(..., gt=0),
    to_timestamp: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Read-only broker order history for DEMO order reconciliation."""
    _require_start_key(x_start_key)
    if to_timestamp <= from_timestamp or to_timestamp - from_timestamp > 604800000:
        raise HTTPException(status_code=400, detail="Order-history window must be positive and no longer than seven days.")
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        common = {
            "client_id": _required("CTRADER_CLIENT_ID"),
            "client_secret": _required("CTRADER_CLIENT_SECRET"),
            "access_token": access_token,
            "account_id": account_id,
        }
        account = fetch_demo_account_state(**common)
        if account.get("mode") != "DEMO" or account.get("account_id") != account_id or not account.get("account_classification_confirmed"):
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        response = fetch_demo_order_history(
            **common, from_timestamp=from_timestamp, to_timestamp=to_timestamp,
        )
        from google.protobuf.json_format import MessageToDict
        orders = [
            MessageToDict(order, preserving_proto_field_name=True)
            for order in response.order
        ]
        has_more = bool(getattr(response, "hasMore", False))
        return {
            "mode": "DEMO",
            "account_id": account_id,
            "read_only": True,
            "orders_submitted": False,
            "from_timestamp": from_timestamp,
            "to_timestamp": to_timestamp,
            "history_complete": not has_more,
            "has_more": has_more,
            "order_count": len(orders),
            "orders": orders,
        }
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError, KeyError) as exc:
        logger.exception("Read-only DEMO order-history retrieval failed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Read-only DEMO order-history retrieval failed.") from exc


@app.get("/ctrader/daily-loss")
def ctrader_demo_daily_loss(
    account_id: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Reconstruct Nairobi-calendar-day drawdown from broker deals, cashflows and current equity."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        common = {
            "client_id": _required("CTRADER_CLIENT_ID"),
            "client_secret": _required("CTRADER_CLIENT_SECRET"),
            "access_token": access_token,
            "account_id": account_id,
        }
        account_before = fetch_demo_account_state(**common)
        if account_before.get("mode") != "DEMO" or not account_before.get("account_classification_confirmed"):
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        if account_before.get("balance_version") is None:
            raise HTTPException(status_code=409, detail="Broker balance version is unavailable; daily risk cannot be reconciled.")
        now = datetime.now(timezone.utc)
        from_ms, to_ms = nairobi_daily_history_window(now)
        history = fetch_demo_daily_history(
            **common, from_timestamp=from_ms, to_timestamp=to_ms,
        )
        account_after = fetch_demo_account_state(**common)
        if (
            account_after.get("balance_version") != account_before.get("balance_version")
            or account_after.get("balance") != account_before.get("balance")
        ):
            raise HTTPException(status_code=409, detail="Account balance changed during daily-history reconciliation; retry after a fresh snapshot.")
        if account_after.get("mode") != "DEMO" or not account_after.get("account_classification_confirmed"):
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        daily = summarise_daily_loss(
            account_id=account_id,
            deals_response=history["deals"],
            cashflow_response=history["cashflows"],
            current_balance=account_after["balance"],
            current_equity=account_after["equity"],
            net_unrealized_pnl=account_after["net_unrealized_pnl"],
            money_digits=account_after["money_digits"],
            bonus_balances={
                "manager_bonus": account_after["manager_bonus"],
                "ib_bonus": account_after["ib_bonus"],
                "non_withdrawable_bonus": account_after["non_withdrawable_bonus"],
            },
            from_timestamp=from_ms,
            to_timestamp=to_ms,
        )
        broker_currency = account_after.get("deposit_asset_code")
        objective_currency = broker_currency or USER_CONFIRMED_DEMO_DEPOSIT_CURRENCY
        objective_currency_source = "BROKER_VERIFIED" if broker_currency else "USER_CONFIRMED"
        daily["daily_profit_objective"] = evaluate_daily_profit_objective(
            daily_net_pnl=daily.get("daily_pnl"),
            currency=objective_currency,
            currency_source=objective_currency_source,
            verified=daily.get("daily_loss_status") == "VERIFIED" and daily.get("risk_ready") is True,
        )
        daily["deposit_currency_source"] = objective_currency_source
        daily["as_of_utc"] = datetime.now(timezone.utc).isoformat()
        return {"mode": "DEMO", "account_id": account_id, **account_after, **daily, "token_trade_permission_confirmed": history.get("trade_permission_confirmed"), "token_permission_scope": history.get("permission_scope")}
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Daily loss is unverified; trading must remain disabled.") from exc


@app.get("/ctrader/contracts")
def ctrader_demo_contract(
    account_id: int = Query(..., gt=0),
    symbol: str = Query(..., min_length=6, max_length=12),
    x_start_key: str | None = Header(default=None),
):
    """Return validated read-only broker contract metadata for a DEMO FX major."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        return fetch_demo_symbol_contract(
            client_id=_required("CTRADER_CLIENT_ID"),
            client_secret=_required("CTRADER_CLIENT_SECRET"),
            access_token=access_token, account_id=account_id, symbol=symbol,
        )
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="DEMO broker contract metadata could not be verified.") from exc


@app.get("/ctrader/candidate")
def ctrader_demo_candidate(
    account_id: int = Query(..., gt=0),
    symbol: str = Query(..., min_length=6, max_length=12),
    research_only: bool = Query(default=False),
    x_start_key: str | None = Header(default=None),
):
    """Run a read-only DEMO data/risk pipeline and return a sized candidate, never an order."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        common = {
            "client_id": _required("CTRADER_CLIENT_ID"),
            "client_secret": _required("CTRADER_CLIENT_SECRET"),
            "access_token": access_token,
            "account_id": account_id,
        }
        account_before = fetch_demo_account_state(**common)
        if account_before.get("mode") != "DEMO" or not account_before.get("account_classification_confirmed"):
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        now = datetime.now(timezone.utc)
        if not research_only:
            if account_before.get("balance_version") is None:
                raise HTTPException(status_code=409, detail="Broker balance version is unavailable; daily risk cannot be reconciled.")
            from_ms, to_ms = nairobi_daily_history_window(now)
            history = fetch_demo_daily_history(
                **common, from_timestamp=from_ms, to_timestamp=to_ms,
            )
            account_after = fetch_demo_account_state(**common)
            if (
                account_after.get("balance_version") != account_before.get("balance_version")
                or account_after.get("balance") != account_before.get("balance")
            ):
                raise HTTPException(status_code=409, detail="Account balance changed during daily-history reconciliation; retry with a fresh candidate.")
            if account_after.get("mode") != "DEMO" or not account_after.get("account_classification_confirmed"):
                raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
            daily = summarise_daily_loss(
                account_id=account_id,
                deals_response=history["deals"],
                cashflow_response=history["cashflows"],
                current_balance=account_after["balance"],
                current_equity=account_after["equity"],
                net_unrealized_pnl=account_after["net_unrealized_pnl"],
                money_digits=account_after["money_digits"],
                bonus_balances={
                    "manager_bonus": account_after["manager_bonus"],
                    "ib_bonus": account_after["ib_bonus"],
                    "non_withdrawable_bonus": account_after["non_withdrawable_bonus"],
                },
                from_timestamp=from_ms,
                to_timestamp=to_ms,
            )
            daily["as_of_utc"] = datetime.now(timezone.utc).isoformat()
            verified_account = {
                **account_after, **daily,
                "token_trade_permission_confirmed": history.get("trade_permission_confirmed"),
                "token_permission_scope": history.get("permission_scope"),
            }
        else:
            # Directional research remains available during risk pauses. This
            # branch is read-only and deliberately does not size or authorize orders.
            account_after = fetch_demo_account_state(**common)
            if account_after.get("mode") != "DEMO" or not account_after.get("account_classification_confirmed"):
                raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
            daily = {"status": "SKIPPED_RESEARCH_ONLY"}
            verified_account = {
                **account_after,
                "token_trade_permission_confirmed": False,
                "research_only": True,
            }
        contract_response = fetch_demo_symbol_contract(
            **common, symbol=symbol,
        )
        feature_sets = {}
        for timeframe in ("H4", "H1", "M15"):
            history_response = fetch_demo_historical_candles(
                **common, symbol=symbol, period=timeframe, count=250,
            )
            feature_sets[timeframe] = calculate_features(history_response["candles"])

        # A stale M15 bar can be a transient broker-history response or a closed/
        # stalled feed. Refresh it once, but never relax the 30-minute freshness
        # gate or reuse the stale candle to produce a candidate.
        m15_now = datetime.now(timezone.utc).timestamp()
        m15_age = completed_candle_age_seconds(feature_sets["M15"], "M15", m15_now)
        if m15_age > TIMEFRAME_FRESHNESS_LIMITS["M15"]:
            logger.warning(
                "DEMO candidate M15 history is stale for %s; refreshing once age_seconds=%.1f",
                symbol, m15_age,
            )
            refreshed_m15 = fetch_demo_historical_candles(
                **common, symbol=symbol, period="M15", count=250,
            )
            feature_sets["M15"] = calculate_features(refreshed_m15["candles"])
            m15_now = datetime.now(timezone.utc).timestamp()
            m15_age = completed_candle_age_seconds(feature_sets["M15"], "M15", m15_now)
            if m15_age > TIMEFRAME_FRESHNESS_LIMITS["M15"]:
                stamp = feature_sets["M15"]["last_timestamp"]
                close_timestamp = float(stamp) + TIMEFRAME_SECONDS["M15"]
                return {
                    "mode": "DEMO",
                    "status": "WAIT_M15_STALE",
                    "candidate": False,
                    "signal": "WAIT",
                    "score": 0,
                    "classification": "DATA_STALE",
                    "reason": (
                        "M15 completed candle remains stale after one broker refresh; "
                        "the market may be closed or the broker history feed may be stalled. "
                        "No candidate or order is permitted until a fresh completed M15 bar arrives."
                    ),
                    "data_quality": {
                        "timeframe": "M15",
                        "age_seconds": round(m15_age, 1),
                        "max_age_seconds": TIMEFRAME_FRESHNESS_LIMITS["M15"],
                        "last_timestamp": stamp,
                        "close_timestamp": close_timestamp,
                        "market_state": "CLOSED_OR_FEED_STALLED",
                        "refresh_attempts": 1,
                    },
                    "research_only": bool(research_only),
                    "execution_enabled": False,
                    "orders_submitted": False,
                }

        # Fetch executable and conversion quotes only after the slower candle
        # requests. If either quote chain is stale, retry the read-only market
        # data once; never relax the timestamp limits or reuse stale prices.
        for quote_attempt in range(2):
            try:
                spot_snapshot = fetch_demo_spot_prices(**common, symbols=(symbol,))
                conversion = None if research_only else fetch_demo_conversion_quotes(
                    **common,
                    source_asset_id=contract_response["contract"]["quote_asset_id"],
                    deposit_asset_id=account_after["deposit_asset_id"],
                )
                candidate_now = datetime.now(timezone.utc)
                candidate = build_demo_candidate(
                    symbol=symbol,
                    features_by_timeframe=feature_sets,
                    quote_snapshot=spot_snapshot,
                    contract_response=contract_response,
                    conversion_snapshot=conversion,
                    account_state=verified_account,
                    now_timestamp=candidate_now.timestamp(),
                    research_only=research_only,
                )
                break
            except (CandidateError, CTraderAuthError) as exc:
                retryable_quote_error = str(exc) in {
                    "Broker bid or ask quote is stale or timestamp is invalid.",
                    "A complete broker bid/ask quote is unavailable.",
                    "Account-currency conversion quotes became stale before evaluation.",
                    "A conversion quote is stale or has an invalid broker timestamp.",
                    "DEMO conversion quote request timed out.",
                }
                if quote_attempt == 0 and retryable_quote_error:
                    logger.warning(
                        "DEMO candidate quote data was stale for %s; refreshing market data once.",
                        symbol,
                    )
                    continue
                raise
        # Journal independent strategy signals for DEMO research only. This
        # writes observations, never order intents or broker commands.
        quote_row = next(
            row for row in spot_snapshot.get("prices", [])
            if "".join(ch for ch in str(row.get("symbol", "")).upper() if ch.isalpha())
            == "".join(ch for ch in str(symbol).upper() if ch.isalpha())
            and row.get("status") == "available"
        )
        with _connect() as conn:
            ensure_strategy_observation_schema(conn)
            # Resolve earlier independent strategy signals at executable quote
            # sides before recording this scan's fresh signals.
            resolved_outcomes = resolve_strategy_observations(
                conn, account_id=account_id, symbol=symbol,
                bid=quote_row["bid"], ask=quote_row["ask"], now=candidate_now,
            )
            record_strategy_observations(
                conn, account_id=account_id, symbol=symbol,
                strategy_research=candidate.get("strategy_research", {}),
                m15_timestamp=feature_sets["M15"]["last_timestamp"],
                bid=quote_row["bid"], ask=quote_row["ask"],
                observed_at=candidate_now,
                pip_position=int(contract_response["contract"]["pip_position"]),
            )
        # Record paired MTF BUY/SELL forward outcomes independently of
        # candidate eligibility. A journal failure must never block this
        # read-only candidate or its separately guarded DEMO execution path.
        try:
            with _connect() as journal_conn:
                mtf_journal = record_mtf_candidate_observation(
                    journal_conn, account_id=account_id, symbol=symbol,
                    candidate=candidate,
                    features_by_timeframe=feature_sets,
                    bid=quote_row["bid"], ask=quote_row["ask"],
                    pip_position=int(contract_response["contract"]["pip_position"]),
                    observed_at=candidate_now,
                )
            logger.info(
                "MTF_DIRECTIONAL_JOURNAL symbol=%s inserted=%s signal=%s timestamp=%s",
                symbol, mtf_journal.get("inserted"), mtf_journal.get("engine_signal"),
                mtf_journal.get("candle_timestamp"),
            )
        except Exception:
            logger.exception(
                "MTF directional outcome capture failed; candidate evaluation remains unchanged."
            )
        return {
            "mode": "DEMO",
            "account_id": account_id,
            "read_only": True,
            "orders_submitted": False,
            "candidate": candidate,
            "verified_account": verified_account,
            "daily_risk": daily,
            "strategy_execution_enabled": False,
        }
    except HTTPException:
        raise
    except (CTraderAuthError, CandidateError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        logger.exception("DEMO candidate verification failed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="DEMO candidate could not pass complete data and risk verification.") from exc



@app.get("/ctrader/strategy-research")
def ctrader_strategy_research_summary(
    account_id: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Summarise observed research signals; no trading or performance claims."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            ensure_strategy_observation_schema(conn)
            rows = get_strategy_observation_summary(conn, account_id=account_id)
        return {
            "mode": "DEMO",
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "performance_status": "FORWARD_MARKOUTS_TRACKED_NET_OF_ENTRY_AND_EXIT_SPREAD",
            "minimum_sample_warning": "Do not promote a strategy from a small sample; compare all horizons and symbols.",
            "markout_cost_model": "Executable bid/ask sides include spread; commissions, slippage and swaps are not modelled.",
            "strategies": rows,
        }
    except (RuntimeError, ValueError) as exc:
        logger.exception("Strategy research summary unavailable; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Strategy research summary is temporarily unavailable.") from exc


@app.get("/strategy/lifecycle")
def strategy_lifecycle_readout(
    limit: int = Query(default=100, ge=1, le=500),
    x_start_key: str | None = Header(default=None),
):
    """Read-only inventory and immutable lifecycle decision history."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            ensure_strategy_lifecycle_schema(conn)
            inventory = list_strategy_lifecycle_inventory(conn)
            events = list_strategy_lifecycle_events(conn, limit=limit)
        return {
            "mode": "DEMO",
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
            "inventory": inventory,
            "events": events,
        }
    except (RuntimeError, ValueError) as exc:
        logger.exception("Strategy lifecycle readout unavailable; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Strategy lifecycle readout is temporarily unavailable.") from exc


@app.get("/ctrader/gold-analysis")
def ctrader_demo_gold_analysis(
    account_id: int = Query(..., gt=0),
    x_start_key: str | None = Header(default=None),
):
    """Read-only XAUUSD DEMO analysis. Gold is deliberately not order-enabled."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        common = {
            "client_id": _required("CTRADER_CLIENT_ID"),
            "client_secret": _required("CTRADER_CLIENT_SECRET"),
            "access_token": access_token,
            "account_id": account_id,
        }
        authorised = discover_authorized_accounts(
            client_id=common["client_id"],
            client_secret=common["client_secret"],
            access_token=access_token,
        )
        select_demo_account(authorised.get("accounts", []), account_id)
        demo = [
            item for item in authorised.get("accounts", [])
            if int(item.get("ctidTraderAccountId", 0)) == account_id
            and item.get("classification_confirmed")
            and item.get("isLive") is False
        ]
        if len(demo) != 1:
            raise HTTPException(status_code=403, detail="A verified DEMO account is required.")
        feature_sets = {}
        candle_counts = {}
        for timeframe in ("H4", "H1", "M15"):
            history_response = fetch_demo_historical_candles(
                **common, symbol="XAUUSD", period=timeframe, count=250,
            )
            candle_counts[timeframe] = history_response["returned_count"]
            if history_response["returned_count"] < 200:
                raise HTTPException(status_code=503, detail=f"Insufficient completed XAUUSD {timeframe} candles.")
            feature_sets[timeframe] = calculate_features(history_response["candles"])
        spot = fetch_demo_spot_prices(**common, symbols=("XAUUSD",))
        quote = next((item for item in spot.get("prices", [])
                      if item.get("symbol") == "XAUUSD"), None)
        if not quote or quote.get("status") != "available":
            raise HTTPException(status_code=503, detail="A fresh XAUUSD DEMO bid/ask quote is unavailable.")
        analysis = score_multi_timeframe_setup(feature_sets)
        return {
            "mode": "DEMO",
            "symbol": "XAUUSD",
            "account_classification_confirmed": True,
            "read_only": True,
            "orders_submitted": False,
            "execution_enabled": False,
            "status": "RESEARCH_CANDIDATE" if analysis["ready_for_risk_review"] else "WAIT",
            "analysis": analysis,
            "candles": candle_counts,
            "quote": {
                "bid": quote["bid"], "ask": quote["ask"],
                "spread": quote.get("spread"),
                "bid_timestamp": quote["bid_timestamp"],
                "ask_timestamp": quote["ask_timestamp"],
                "digits": quote.get("digits"),
            },
            "retrieved_at": spot.get("retrieved_at"),
        }
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        logger.exception("Read-only XAUUSD DEMO analysis failed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="XAUUSD DEMO analysis could not verify complete market data.") from exc


def _record_preintent_block(*, account_id, symbol, status, reason, reason_code, stage, identity=None, candidate=None, details=None):
    """Write one idempotent, append-only event for a blocked pre-intent decision."""
    candidate = candidate if isinstance(candidate, dict) else {}
    context = dict(details or {})
    # Capture only non-secret cohort and candle/price identity fields. If the
    # caller has no signal key, the same market candidate still deduplicates,
    # while a genuinely new candle/price setup receives a distinct event key.
    identity_fields = (
        "signal_key", "timestamp", "candle_timestamp", "m15_timestamp",
        "h1_timestamp", "h4_timestamp", "side", "strategy_name",
        "strategy_version", "entry_price", "stop_loss", "take_profit",
    )
    candidate_identity = {
        key: candidate.get(key) for key in identity_fields
        if candidate.get(key) is not None
    }
    stable_identity = identity if identity is not None else candidate_identity
    for source, target in (
        ("strategy_name", "strategy_name"),
        ("strategy", "strategy_name"),
        ("strategy_version", "strategy_version"),
        ("side", "side"),
        ("signal", "side"),
        ("market_regime", "market_regime"),
        ("regime", "market_regime"),
        ("timestamp", "candle_timestamp"),
        ("candle_timestamp", "candle_timestamp"),
        ("m15_timestamp", "candle_timestamp"),
    ):
        if target not in context and candidate.get(source) is not None:
            context[target] = candidate[source]
    key_material = json.dumps(
        [account_id, symbol.upper(), status, reason_code, stage, stable_identity],
        sort_keys=True, separators=(",", ":"), default=str,
    )
    dedupe_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
    with _connect() as conn:
        return record_preintent_decision_event(
            conn, account_id=account_id, symbol=symbol, status=status,
            reason=reason, reason_code=reason_code, rejection_stage=stage,
            dedupe_key=dedupe_key, details=context,
        )


@app.post("/ctrader/execute-candidate")
def ctrader_execute_demo_candidate(
    account_id: int = Query(..., gt=0),
    symbol: str = Query(..., min_length=6, max_length=12),
    x_start_key: str | None = Header(default=None),
):
    """Evaluate and, only when explicitly enabled, submit one idempotent DEMO candidate."""
    _require_start_key(x_start_key)
    if (os.getenv("CANDLE_ENGINE_PRIMARY", "false").strip().lower() == "true"
            and os.getenv("ENABLE_MTF_DEMO_FALLBACK", "false").strip().lower() != "true"):
        raise HTTPException(status_code=409, detail="Legacy MTF entries are disabled; the M1 candle engine is primary.")
    if os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() != "true":
        raise HTTPException(status_code=409, detail="Autonomous DEMO execution is disabled.")
    try:
        evaluated = ctrader_demo_candidate(
            account_id=account_id, symbol=symbol, x_start_key=x_start_key,
        )
        candidate = evaluated.get("candidate")
        # Stale-feed and other fail-closed responses may intentionally return
        # candidate=False rather than a candidate detail object. Normalize that
        # API shape here so the MTF fallback records WAIT/NO_TRADE instead of
        # raising AttributeError and losing the actual data-quality reason.
        if not isinstance(candidate, dict):
            candidate = {
                "candidate": False,
                "signal": evaluated.get("signal") or "WAIT",
                "score": evaluated.get("score", 0),
                "classification": evaluated.get("classification") or "NOT_ELIGIBLE",
                "reason": evaluated.get("reason") or evaluated.get("status") or "candidate_payload_not_available",
            }
        if not candidate.get("candidate"):
            candidate_decision = candidate.get("decision")
            candidate_reason = (
                candidate_decision.get("reason")
                if isinstance(candidate_decision, dict) else None
            ) or candidate.get("reason")
            if not candidate_reason and isinstance(candidate.get("reasons"), list):
                candidate_reason = "; ".join(str(item) for item in candidate["reasons"][:4])
            blocked_status = "WAIT_M15_STALE" if evaluated.get("status") == "WAIT_M15_STALE" else "NO_TRADE"
            blocked_reason = str(candidate_reason or "MTF candidate checks did not produce an eligible setup.")[:240]
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate, status=blocked_status,
                reason=blocked_reason, reason_code="CANDIDATE_NOT_ELIGIBLE",
                stage="candidate_evaluation",
                identity=evaluated.get("candle_timestamp") or candidate.get("candle_timestamp") or candidate.get("timestamp") or evaluated.get("last_timestamp") or evaluated.get("status"),
                details={"classification": candidate.get("classification"), "signal": candidate.get("signal"), "strategy_name": candidate.get("strategy_name") or candidate.get("strategy"), "strategy_version": candidate.get("strategy_version"), "side": candidate.get("side") or candidate.get("signal"), "market_regime": candidate.get("market_regime")},
            )
            return {
                "mode": "DEMO", "status": blocked_status, "symbol": symbol,
                "reason": blocked_reason,
                "orders_submitted": False, "candidate": candidate,
            }
        account_state = evaluated["verified_account"]
        with _connect() as conn:
            if has_unresolved_order_intent_for_symbol(
                conn, account_id=account_id, symbol=symbol,
            ):
                blocked_reason = "A prior submission for this symbol still requires broker reconciliation."
                _record_preintent_block(
                    account_id=account_id, symbol=symbol, candidate=candidate,
                    status="BLOCKED_UNRESOLVED_SYMBOL_INTENT", reason=blocked_reason,
                    reason_code="UNRESOLVED_SYMBOL_INTENT", stage="intent_reconciliation",
                    identity=candidate.get("signal_key"),
                    details={"strategy_name": candidate.get("strategy_name") or candidate.get("strategy"), "strategy_version": candidate.get("strategy_version"), "side": candidate.get("side"), "market_regime": candidate.get("market_regime")},
                )
                return {
                    "mode": "DEMO", "status": "BLOCKED_UNRESOLVED_SYMBOL_INTENT",
                    "symbol": symbol, "orders_submitted": False, "reason": blocked_reason,
                }
        try:
            _preflight(candidate=candidate, account_state=account_state, account_id=account_id)
        except HTTPException as exc:
            blocked_reason = str(exc.detail or "Risk preflight rejected the candidate.")[:240]
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_RISK_PREFLIGHT", reason=blocked_reason,
                reason_code="RISK_PREFLIGHT_BLOCKED", stage="risk_preflight",
                identity=candidate.get("signal_key"),
                details={"strategy_name": candidate.get("strategy_name") or candidate.get("strategy"), "strategy_version": candidate.get("strategy_version"), "side": candidate.get("side"), "market_regime": candidate.get("market_regime")},
            )
            raise
        with _connect() as conn:
            token_row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not token_row:
            blocked_reason = "cTrader DEMO authorization is unavailable before intent reservation."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_CREDENTIALS_UNAVAILABLE", reason=blocked_reason,
                reason_code="CTRADER_CREDENTIALS_UNAVAILABLE",
                stage="credentials_preflight", identity=candidate.get("signal_key"),
            )
            raise DemoExecutionError(blocked_reason)
        access_enc, expires_at = token_row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            blocked_reason = "cTrader DEMO access token expired before intent reservation."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_CREDENTIALS_EXPIRED", reason=blocked_reason,
                reason_code="CTRADER_ACCESS_TOKEN_EXPIRED",
                stage="credentials_preflight", identity=candidate.get("signal_key"),
            )
            raise DemoExecutionError(blocked_reason)
        try:
            access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
            client_id = _required("CTRADER_CLIENT_ID")
            client_secret = _required("CTRADER_CLIENT_SECRET")
        except (InvalidToken, UnicodeError, RuntimeError) as exc:
            blocked_reason = f"cTrader DEMO credentials could not be verified before intent reservation ({type(exc).__name__})."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_CREDENTIALS_INVALID", reason=blocked_reason,
                reason_code="CTRADER_CREDENTIALS_INVALID",
                stage="credentials_preflight", identity=candidate.get("signal_key"),
            )
            raise DemoExecutionError(blocked_reason) from exc

        # Broker-calculated margin caps MTF volume before any order intent is sent.
        try:
            contract_response = fetch_demo_symbol_contract(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id, symbol=symbol,
            )
        except (CTraderAuthError, RuntimeError, ValueError, TimeoutError) as exc:
            blocked_reason = f"Broker contract lookup failed before intent reservation ({type(exc).__name__})."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_BROKER_CONTRACT_UNAVAILABLE", reason=blocked_reason,
                reason_code="BROKER_CONTRACT_FETCH_FAILED",
                stage="broker_contract_preflight", identity=candidate.get("signal_key"),
            )
            raise
        contract = contract_response.get("contract", {})
        if int(account_state.get("pending_orders_count", 0)) > 0:
            blocked_reason = "Existing pending orders make available margin uncertain."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate, status="BLOCKED_PENDING_ORDER_MARGIN",
                reason=blocked_reason, reason_code="PENDING_ORDER_MARGIN_UNCERTAIN",
                stage="broker_margin_preflight", identity=candidate.get("signal_key"),
                details={"strategy_name": candidate.get("strategy_name") or candidate.get("strategy"), "strategy_version": candidate.get("strategy_version"), "side": candidate.get("side"), "market_regime": candidate.get("market_regime")},
            )
            return {
                "mode": "DEMO", "status": "BLOCKED_PENDING_ORDER_MARGIN",
                "symbol": symbol, "orders_submitted": False, "reason": blocked_reason,
            }
        free_margin = account_state.get("free_margin")
        try:
            free_margin_value = float(free_margin)
        except (TypeError, ValueError, OverflowError):
            free_margin_value = float("nan")
        if (contract_response.get("mode") != "DEMO"
                or contract_response.get("account_id") != account_id
                or not account_state.get("used_margin_verified")
                or not isfinite(free_margin_value) or free_margin_value <= 0):
            blocked_reason = "Broker contract or available margin could not be verified."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate, status="BLOCKED_MARGIN_UNVERIFIED",
                reason=blocked_reason, reason_code="BROKER_MARGIN_UNVERIFIED",
                stage="broker_margin_preflight", identity=candidate.get("signal_key"),
            )
            return {
                "mode": "DEMO", "status": "BLOCKED_MARGIN_UNVERIFIED",
                "symbol": symbol, "orders_submitted": False, "reason": blocked_reason,
            }
        trial_volumes = candidate_margin_volumes(
            int(candidate["volume_protocol_units"]),
            int(contract["min_volume"]), int(contract["step_volume"]),
        )
        try:
            margin_snapshot = fetch_demo_expected_margin(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
                symbol_id=int(candidate["symbol_id"]), volumes=trial_volumes,
                fallback_money_digits=int(account_state["money_digits"]),
            )
        except (CTraderAuthError, RuntimeError, ValueError, TimeoutError) as exc:
            blocked_reason = f"Broker expected-margin lookup failed before intent reservation ({type(exc).__name__})."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_EXPECTED_MARGIN_UNAVAILABLE", reason=blocked_reason,
                reason_code="EXPECTED_MARGIN_FETCH_FAILED",
                stage="broker_margin_preflight", identity=candidate.get("signal_key"),
            )
            raise
        if (margin_snapshot.get("mode") != "DEMO"
                or margin_snapshot.get("account_id") != account_id
                or margin_snapshot.get("symbol_id") != int(candidate["symbol_id"])
                or margin_snapshot.get("orders_submitted") is not False):
            blocked_reason = "Broker expected-margin response failed account/symbol verification."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate, status="BLOCKED_MARGIN_UNVERIFIED",
                reason=blocked_reason, reason_code="EXPECTED_MARGIN_RESPONSE_INVALID",
                stage="broker_margin_preflight", identity=candidate.get("signal_key"),
            )
            return {
                "mode": "DEMO", "status": "BLOCKED_MARGIN_UNVERIFIED",
                "symbol": symbol, "orders_submitted": False, "reason": blocked_reason,
            }
        margin_choice = select_margin_compatible_volume(
            margins=margin_snapshot["margins"], side=candidate["side"],
            free_margin=free_margin_value, reserve_fraction=0.50,
        )
        if margin_choice is None:
            blocked_reason = "Broker minimum volume exceeds the reserved free-margin limit."
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate, status="BLOCKED_INSUFFICIENT_MARGIN",
                reason=blocked_reason, reason_code="INSUFFICIENT_FREE_MARGIN",
                stage="broker_margin_preflight", identity=candidate.get("signal_key"),
                details={"free_margin": free_margin_value},
            )
            return {
                "mode": "DEMO", "status": "BLOCKED_INSUFFICIENT_MARGIN",
                "symbol": symbol, "orders_submitted": False,
                "reason": blocked_reason, "free_margin": free_margin_value,
            }
        original_volume = int(candidate["volume_protocol_units"])
        selected_volume = int(margin_choice["volume"])
        if selected_volume > original_volume:
            raise DemoExecutionError("Broker margin selector exceeded risk-sized volume.")
        scale = selected_volume / original_volume
        candidate["expected_margin"] = float(margin_choice["required_margin"])
        candidate["margin_reserve_fraction"] = 0.50
        candidate["volume_protocol_units"] = selected_volume
        candidate["volume_underlying_units"] = selected_volume / 100
        if candidate.get("risk_budget") is not None:
            candidate["risk_budget"] = float(candidate["risk_budget"]) * scale
        if candidate.get("estimated_stop_loss") is not None:
            candidate["estimated_stop_loss"] = float(candidate["estimated_stop_loss"]) * scale
        margin_sizing = {
            **margin_choice, "original_risk_sized_volume": original_volume,
            "selected_volume": selected_volume,
            "volume_reduced_for_margin": selected_volume < original_volume,
            "broker_expected_margin_verified": True,
        }
        try:
            _preflight(candidate=candidate, account_state=account_state, account_id=account_id)
        except HTTPException as exc:
            blocked_reason = str(exc.detail or "Risk preflight rejected the candidate.")[:240]
            _record_preintent_block(
                account_id=account_id, symbol=symbol, candidate=candidate,
                status="BLOCKED_RISK_PREFLIGHT", reason=blocked_reason,
                reason_code="RISK_PREFLIGHT_BLOCKED", stage="risk_preflight",
                identity=candidate.get("signal_key"),
                details={"strategy_name": candidate.get("strategy_name") or candidate.get("strategy"), "strategy_version": candidate.get("strategy_version"), "side": candidate.get("side"), "market_regime": candidate.get("market_regime")},
            )
            raise
        request = build_demo_market_order_request(
            account_id=account_id, symbol_id=int(candidate["symbol_id"]),
            side=candidate["side"], volume=selected_volume,
            entry_price=candidate["entry_price"], stop_loss=candidate["stop_loss"],
            take_profit=candidate["take_profit"],
            client_order_id=candidate["client_order_id"],
        )
        fingerprint = order_fingerprint(
            account_id=account_id, symbol_id=int(candidate["symbol_id"]),
            side=candidate["side"], volume=selected_volume,
            relative_stop_loss=int(request.relativeStopLoss),
            relative_take_profit=int(request.relativeTakeProfit),
            client_order_id=candidate["client_order_id"],
        )
        with _connect() as conn:
            reservation = reserve_order_intent(
                conn, account_id=account_id,
                signal_key=candidate["signal_key"],
                client_order_id=candidate["client_order_id"],
                request_fingerprint=fingerprint,
            )
            if not reservation["created"]:
                return {
                    "mode": "DEMO", "status": "DUPLICATE_INTENT_NOT_RESENT",
                    "orders_submitted": reservation["state"] not in ("PREPARED", "ABORTED"),
                    "ledger_state": reservation["state"],
                    "client_order_id": reservation["client_order_id"],
                    "retry_allowed": False,
                }
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="SENT",
                details={"symbol": candidate["symbol"], "side": candidate["side"]},
            )

        try:
            result = execute_reserved_demo_market_order(
                client_id=client_id,
                client_secret=client_secret,
                access_token=access_token,
                account_id=account_id,
                candidate=candidate,
                account_state=account_state,
                intent_state="SENT",
            )
        except DemoExecutionNotSentError as exc:
            reason = str(exc)[:240] or type(exc).__name__
            with _connect() as conn:
                transition_order_intent(
                    conn, account_id=account_id,
                    client_order_id=candidate["client_order_id"],
                    target_state="ABORTED",
                    details={
                        "error": type(exc).__name__, "reason": reason,
                        "orders_submitted": False, "submission_state": "NOT_SENT",
                        "retry_allowed": True,
                    },
                )
            return {
                "mode": "DEMO", "status": "NOT_SENT",
                "orders_submitted": False,
                "client_order_id": candidate["client_order_id"],
                "block_reason": reason, "retry_allowed": True,
            }
        except (DemoExecutionError, CTraderAuthError, RuntimeError, ValueError) as exc:
            # Any exception not explicitly classified as pre-send may have
            # happened after transmission. Preserve ambiguity; never auto-retry.
            reason = str(exc)[:240] or type(exc).__name__
            logger.warning("DEMO execution outcome unresolved for %s: %s", candidate.get("symbol"), reason)
            with _connect() as conn:
                transition_order_intent(
                    conn, account_id=account_id,
                    client_order_id=candidate["client_order_id"],
                    target_state="UNKNOWN",
                    details={
                        "error": type(exc).__name__, "reason": reason,
                        "orders_submitted": None, "submission_state": "UNKNOWN",
                        "retry_allowed": False,
                    },
                )
            return {
                "mode": "DEMO", "status": "UNKNOWN",
                "orders_submitted": None,
                "client_order_id": candidate["client_order_id"],
                "block_reason": reason, "retry_allowed": False,
            }

        status = result.get("status")
        if status == "FILLED_AND_PROTECTED":
            transitions = ("FILLED_UNVERIFIED", "PROTECTED")
        elif status == "REJECTED":
            transitions = ("REJECTED",)
        elif status == "NOT_SENT":
            transitions = ("ABORTED",)
        elif status == "EMERGENCY_CLOSED":
            transitions = ("PARTIAL", "CLOSED")
        elif status == "FILLED_POSITION_NOT_OPEN":
            transitions = ("FILLED_UNVERIFIED", "UNKNOWN")
        elif status == "EMERGENCY_CLOSE_UNCONFIRMED":
            transitions = ("PARTIAL", "UNKNOWN")
        else:
            transitions = ("UNKNOWN",)
        with _connect() as conn:
            for state in transitions:
                transition_order_intent(
                    conn, account_id=account_id,
                    client_order_id=candidate["client_order_id"],
                    target_state=state, details=result,
                )
        return {
            "mode": "DEMO",
            "status": status,
            "orders_submitted": bool(result.get("orders_submitted")),
            "client_order_id": candidate["client_order_id"],
            "ledger_state": transitions[-1],
            "result": result,
            "margin_sizing": margin_sizing,
            "retry_allowed": False,
        }
    except HTTPException:
        raise
    except (DemoExecutionError, OrderLedgerError, CTraderAuthError,
            InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="DEMO execution was blocked by a safety check.") from exc


def _run_scheduled_m1_demo_scan(x_start_key):
    """Run the primary M1 scanner with its guarded DEMO execution path armed."""
    return _run_ctrader_candle_shadow_scan(
        x_start_key, "M1", force_research_only=False,
    )


@app.post("/ctrader/scheduled-deep-scan")
@app.post("/ctrader/profit-manager-tick")
@app.post("/ctrader/autonomous-tick")
def ctrader_autonomous_demo_tick(request: Request, x_start_key: str | None = Header(default=None)):
    """Run profit protection, then a scheduled full-universe or rotating DEMO scan."""
    _require_start_key(x_start_key)
    scheduled_deep_scan = request.url.path == "/ctrader/scheduled-deep-scan"
    if os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false").strip().lower() != "true":
        return {
            "mode": "DEMO", "status": "DISABLED",
            "orders_submitted": False, "live_trading_enabled": False,
        }
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials
                WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        client_id = _required("CTRADER_CLIENT_ID")
        client_secret = _required("CTRADER_CLIENT_SECRET")
        authorised = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token,
        )
        if not authorised.get("trade_permission_confirmed"):
            raise HTTPException(status_code=403, detail="cTrader token trade scope is not confirmed.")
        demos = [
            item for item in authorised.get("accounts", [])
            if item.get("classification_confirmed") and item.get("isLive") is False
        ]
        if len(demos) != 1:
            raise HTTPException(status_code=409, detail="Exactly one explicitly classified DEMO account is required.")
        account_id = int(demos[0]["ctidTraderAccountId"])
        select_demo_account(authorised["accounts"], account_id)

        # Profit manager runs before scanning for new entries. It can protect
        # an individually profitable position on a confirmed negative PnL trend,
        # or rotate the weaker position once combined profit reaches $7+.
        account_snapshot = fetch_demo_account_state(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
        )
        if (account_snapshot.get("mode") != "DEMO"
                or not account_snapshot.get("account_classification_confirmed")
                or account_snapshot.get("account_id") != account_id
                or not account_snapshot.get("trading_permission_confirmed")):
            raise HTTPException(status_code=403, detail="Profit manager requires a verified DEMO account snapshot.")
        # Exit decisions must be restricted to positions carrying our exact
        # broker label; manual/third-party positions remain outside this manager.
        manager_snapshot = managed_position_snapshot(account_snapshot)
        manager_now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        with _connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS profit_exit_pnl_samples (
                    account_id BIGINT NOT NULL,
                    position_id BIGINT NOT NULL,
                    captured_at_ms BIGINT NOT NULL,
                    net_pnl DOUBLE PRECISION NOT NULL,
                    PRIMARY KEY (account_id, position_id, captured_at_ms)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS profit_exit_peak_pnl (
                    account_id BIGINT NOT NULL,
                    position_id BIGINT NOT NULL,
                    peak_net_pnl DOUBLE PRECISION NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (account_id, position_id)
                )
            """)
            for position in manager_snapshot.get("open_positions", []):
                if position.get("net_unrealized_pnl") is None:
                    raise HTTPException(status_code=503, detail="Individual position PnL is unavailable.")
                conn.execute("""
                    INSERT INTO profit_exit_peak_pnl (account_id, position_id, peak_net_pnl, updated_at)
                    VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (account_id, position_id) DO UPDATE SET
                        peak_net_pnl = GREATEST(profit_exit_peak_pnl.peak_net_pnl, EXCLUDED.peak_net_pnl),
                        updated_at = NOW()
                """, (account_id, int(position["position_id"]), float(position["net_unrealized_pnl"])))
                conn.execute("""
                    INSERT INTO profit_exit_pnl_samples
                        (account_id, position_id, captured_at_ms, net_pnl)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                """, (account_id, int(position["position_id"]), manager_now_ms,
                      float(position["net_unrealized_pnl"])))
            conn.execute("""
                DELETE FROM profit_exit_pnl_samples
                WHERE account_id = %s AND captured_at_ms < %s
            """, (account_id, manager_now_ms - PROFIT_EXIT_SAMPLE_RETENTION_MS))
            peak_rows = conn.execute("""
                SELECT position_id, peak_net_pnl FROM profit_exit_peak_pnl WHERE account_id = %s
            """, (account_id,)).fetchall()
            conn.execute("DELETE FROM profit_exit_peak_pnl WHERE account_id = %s AND updated_at < NOW() - INTERVAL '30 days'", (account_id,))
            rows = conn.execute("""
                SELECT position_id, captured_at_ms, net_pnl
                FROM profit_exit_pnl_samples
                WHERE account_id = %s AND captured_at_ms >= %s
                ORDER BY position_id, captured_at_ms DESC
            """, (account_id, manager_now_ms - 3900000)).fetchall()
        pnl_history = {}
        for position_id, captured_at_ms, net_pnl in rows:
            pnl_history.setdefault(int(position_id), []).append(
                (int(captured_at_ms), float(net_pnl))
            )
        for position_id in pnl_history:
            pnl_history[position_id].reverse()
        peak_pnl = {int(position_id): float(value) for position_id, value in peak_rows}
        decision = choose_weaker_position(manager_snapshot, pnl_history, manager_now_ms, peak_pnl)
        logger.info(
            "DEMO profit manager decision action=%s reason=%s trigger=%s positions=%s combined_pnl=%.4f",
            decision.get("action"), decision.get("reason"), decision.get("exit_trigger"),
            manager_snapshot.get("open_positions_count"),
            float(manager_snapshot.get("net_unrealized_pnl", 0.0)),
        )
        if decision.get("action") == "PROTECTION_INTERVENTION_REQUIRED":
            return {
                "mode": "DEMO", "status": "PROTECTION_INTERVENTION_REQUIRED",
                "account_id": account_id,
                "reason": decision.get("reason"),
                "unprotected_position_ids": decision.get("unprotected_position_ids", []),
                "orders_submitted": False, "live_trading_enabled": False,
                "new_entries_allowed": False,
            }
        if decision.get("action") == "CLOSE_WEAKER":
            by_id = {int(p["position_id"]): p for p in manager_snapshot["open_positions"]}
            target = by_id.get(int(decision["position_id"]))
            keeper = by_id.get(int(decision["keep_position_id"])) if decision.get("keep_position_id") is not None else None
            if (not target or (decision.get("keep_position_id") is not None and not keeper)
                    or not target.get("volume_protocol_units")
                    or (keeper is not None and not _position_has_verified_protection(keeper))):
                return {
                    "mode": "DEMO", "status": "PROFIT_EXIT_HELD", "account_id": account_id,
                    "reason": "position_volume_or_retained_protection_unverified",
                    "decision": decision, "orders_submitted": False,
                    "live_trading_enabled": False,
                }
            fresh = fetch_demo_account_state(
                client_id=client_id, client_secret=client_secret,
                access_token=access_token, account_id=account_id,
            )
            fresh_manager_snapshot = managed_position_snapshot(fresh)
            fresh_by_id = {int(p["position_id"]): p for p in fresh_manager_snapshot["open_positions"]}
            fresh_target = fresh_by_id.get(int(decision["position_id"]))
            fresh_keeper = fresh_by_id.get(int(decision["keep_position_id"])) if decision.get("keep_position_id") is not None else None
            combined = float(fresh_manager_snapshot.get("net_unrealized_pnl", 0))
            fresh_target_pnl = float((fresh_target or {}).get("net_unrealized_pnl", 0))
            profit_gate_failed = not fresh_exit_still_valid(
                decision,
                fresh_target_pnl=fresh_target_pnl,
                fresh_combined_pnl=combined,
            )
            protection_gate_failed = (
                decision.get("exit_trigger") == "MISSING_BROKER_STOP_LOSS"
                and not _position_has_verified_stop_loss(fresh_target)
            )
            expected_keeper_id = decision.get("keep_position_id")
            keeper_state_invalid = (
                (expected_keeper_id is None and len(fresh_by_id) != 1)
                or (expected_keeper_id is not None and (
                    fresh_keeper is None or len(fresh_by_id) != 2
                    or not _position_has_verified_protection(fresh_keeper)
                    or fresh_keeper.get("stop_loss") != keeper["stop_loss"]
                    or fresh_keeper.get("take_profit") != keeper["take_profit"]
                ))
            )
            if (fresh.get("mode") != "DEMO"
                    or not fresh.get("account_classification_confirmed")
                    or not fresh.get("trading_permission_confirmed")
                    or fresh.get("account_id") != account_id
                    or profit_gate_failed or protection_gate_failed or len(fresh_by_id) not in (1, 2)
                    or not fresh_target or keeper_state_invalid
                    or int(fresh_target.get("volume_protocol_units", 0)) != int(target["volume_protocol_units"])):
                return {
                    "mode": "DEMO", "status": "PROFIT_EXIT_HELD", "account_id": account_id,
                    "reason": "fresh_broker_recheck_changed_or_left_profit_zone",
                    "orders_submitted": False, "live_trading_enabled": False,
                }
            # Durable one-shot close intent: if broker outcome is ambiguous,
            # never resend this close automatically on a later tick.
            with _connect() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS profit_exit_intents (
                        account_id BIGINT NOT NULL,
                        position_id BIGINT NOT NULL,
                        keep_position_id BIGINT,
                        state TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        result JSONB,
                        PRIMARY KEY (account_id, position_id)
                    )
                """)
                conn.execute("ALTER TABLE profit_exit_intents ALTER COLUMN keep_position_id DROP NOT NULL")
                reserved = conn.execute("""
                    INSERT INTO profit_exit_intents
                        (account_id, position_id, keep_position_id, state)
                    VALUES (%s, %s, %s, 'SENT')
                    ON CONFLICT (account_id, position_id) DO NOTHING
                    RETURNING position_id
                """, (account_id, int(fresh_target["position_id"]),
                      int(fresh_keeper["position_id"]) if fresh_keeper else None)).fetchone()
            if not reserved:
                # A normal profit-exit intent must not starve independent
                # entry opportunities. An unprotected position is different:
                # if it is still in the broker snapshot, keep the entry gate
                # closed until a human resolves the one-shot close outcome.
                if decision.get("exit_trigger") == "MISSING_BROKER_STOP_LOSS":
                    logger.error(
                        "DEMO unprotected position still open after prior close attempt; blocking entries position_id=%s",
                        int(fresh_target["position_id"]),
                    )
                    return {
                        "mode": "DEMO", "status": "PROTECTION_INTERVENTION_REQUIRED",
                        "account_id": account_id,
                        "reason": "unprotected_position_close_already_attempted_and_position_still_open",
                        "unprotected_position_ids": [int(fresh_target["position_id"])],
                        "requires_manual_intervention": True,
                        "new_entries_allowed": False, "orders_submitted": False,
                        "retry_allowed": False, "live_trading_enabled": False,
                    }
                logger.info(
                    "DEMO profit close already attempted position_id=%s; continuing entry scan without retry",
                    int(fresh_target["position_id"]),
                )
                decision = {
                    **decision,
                    "action": "HOLD_ALREADY_ATTEMPTED",
                    "hold_reason": "durable_profit_exit_intent_exists",
                }
            else:
                logger.warning(
                    "DEMO profit manager submitting protected close position_id=%s trigger=%s pnl=%.4f",
                    int(fresh_target["position_id"]), decision.get("exit_trigger"),
                    fresh_target_pnl,
                )
                exit_result = close_demo_position_for_profit(
                    client_id=client_id, client_secret=client_secret,
                    access_token=access_token, account_id=account_id,
                    target_position_id=int(fresh_target["position_id"]),
                    target_volume=int(fresh_target["volume_protocol_units"]),
                    keep_position_id=int(fresh_keeper["position_id"]) if fresh_keeper else None,
                    expected_stop_loss=fresh_keeper["stop_loss"] if fresh_keeper else None,
                    expected_take_profit=fresh_keeper["take_profit"] if fresh_keeper else None,
                )
                with _connect() as conn:
                    conn.execute("""
                        UPDATE profit_exit_intents
                        SET state = %s, result = %s::jsonb
                        WHERE account_id = %s AND position_id = %s
                    """, (str(exit_result.get("status", "UNKNOWN")),
                          json.dumps(exit_result, default=str),
                          account_id, int(fresh_target["position_id"])))
                if (decision.get("exit_trigger") == "MISSING_BROKER_STOP_LOSS"
                        and exit_result.get("status") != "RISK_EXIT_CONFIRMED"):
                    return {
                        "mode": "DEMO", "status": "PROTECTION_INTERVENTION_REQUIRED",
                        "account_id": account_id,
                        "reason": "unprotected_position_close_not_confirmed",
                        "unprotected_position_ids": [int(fresh_target["position_id"])],
                        "requires_manual_intervention": True,
                        "new_entries_allowed": False,
                        "profit_manager": decision, "result": exit_result,
                        "orders_submitted": bool(exit_result.get("orders_submitted")),
                        "live_trading_enabled": False, "retry_allowed": False,
                    }
                return {
                    "mode": "DEMO", "status": exit_result.get("status"), "account_id": account_id,
                    "profit_manager": decision, "result": exit_result,
                    "orders_submitted": bool(exit_result.get("orders_submitted")),
                    "live_trading_enabled": False, "retry_allowed": False,
                }


        # The dedicated manager-only route never opens trades. The unified
        # scheduler calls /autonomous-tick every five minutes; protection above
        # always completes before the rotating entry scan below.
        if request.url.path == "/ctrader/profit-manager-tick":
            return {
                "mode": "DEMO", "status": "PROFIT_MANAGER_MONITORED",
                "account_id": account_id,
                "open_positions_count": manager_snapshot.get("open_positions_count"),
                "profit_manager": decision,
                "orders_submitted": False, "live_trading_enabled": False,
            }

        # M1 cutover: after profit protection passes, the scheduled primary
        # scanner may submit only through the existing guarded DEMO callback.
        # The hybrid candle+structure decision remains research-only.
        if os.getenv("CANDLE_ENGINE_PRIMARY", "false").strip().lower() == "true":
            m1_scan = _run_scheduled_m1_demo_scan(x_start_key)
            logger.info(
                "Autonomous DEMO M1 shadow scan completed evaluated=%s signals=%s hybrid_evaluated=%s hybrid_signals=%s",
                m1_scan.get("evaluated_symbols"), m1_scan.get("signals"),
                len(m1_scan.get("hybrid_decisions", [])),
                m1_scan.get("hybrid_signals"),
            )
            return {
                "mode": "DEMO", "status": "CANDLE_ENGINE_PRIMARY_ACTIVE",
                "entry_engine": "single-candle-m1",
                "legacy_mtf_entries_enabled": False,
                "account_id": account_id,
                "open_positions_count": manager_snapshot.get("open_positions_count"),
                "profit_manager": decision,
                "m1_shadow_scan": m1_scan,
                "orders_submitted": False, "live_trading_enabled": False,
            }

        # Scheduled deep scans evaluate every approved FX major in one run.
        # Manual/legacy autonomous ticks retain the five-minute rotating scan.
        tick_number = int(datetime.now(timezone.utc).timestamp() // 300)
        symbols = EXECUTION_SYMBOLS if scheduled_deep_scan else (execution_symbol_for_tick(tick_number),)
        scan_results = []
        for symbol in symbols:
            logger.info(
                "Autonomous DEMO %s evaluating symbol=%s account_classification=DEMO",
                "deep-scan" if scheduled_deep_scan else "tick", symbol,
            )
            try:
                result = ctrader_execute_demo_candidate(
                    account_id=account_id, symbol=symbol, x_start_key=x_start_key,
                )
                scan_result = {
                    "symbol": symbol,
                    "status": result.get("status", "CANDIDATE_EVALUATED"),
                    "orders_submitted": bool(result.get("orders_submitted", False)),
                    "result": result,
                }
            except HTTPException as exc:
                scan_result = {
                    "symbol": symbol, "status": "BLOCKED",
                    "http_status": exc.status_code,
                    "reason": str(exc.detail)[:240],
                    "orders_submitted": False,
                }
                logger.warning(
                    "Autonomous DEMO scan blocked symbol=%s status=%s reason=%s",
                    symbol, exc.status_code, str(exc.detail)[:240],
                )
            scan_results.append(scan_result)
            logger.info(
                "Autonomous DEMO scan finished symbol=%s status=%s orders_submitted=%s",
                symbol, scan_result["status"], scan_result["orders_submitted"],
            )
        if scheduled_deep_scan:
            return {
                "mode": "DEMO", "status": "DEEP_SCAN_COMPLETED",
                "scan_interval_minutes": 15,
                "symbols_scanned": [item["symbol"] for item in scan_results],
                "scan_results": scan_results,
                "account_id": account_id,
                "live_trading_enabled": False,
                "orders_submitted": any(item["orders_submitted"] for item in scan_results),
                "profit_manager": decision,
            }
        result = scan_results[0]["result"] if "result" in scan_results[0] else scan_results[0]
        return {
            "mode": "DEMO", "tick_number": tick_number,
            "symbol_scanned": symbols[0], "account_id": account_id,
            "live_trading_enabled": False, "profit_manager": decision,
            **result,
        }
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        logger.exception("Autonomous DEMO tick failed closed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Autonomous DEMO tick failed closed.") from exc


@app.get("/dashboard", response_class=HTMLResponse)
def trade_dashboard():
    """Serve a read-only browser dashboard; account data still requires the start key."""
    return HTMLResponse(r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Forex Signal Engine — Trades</title>
<style>
:root{color-scheme:dark;font-family:system-ui,sans-serif;background:#101722;color:#edf2f7}
body{margin:0;padding:20px;max-width:1050px;margin:auto}h1{font-size:24px}small,.muted{color:#aab7c6}
.panel{background:#1b2735;border:1px solid #344255;border-radius:12px;padding:16px;margin:14px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px}
.metric{background:#111c29;padding:12px;border-radius:9px}.metric b{display:block;font-size:20px;margin-top:5px}
input,button{font:inherit;padding:11px;border-radius:8px;border:1px solid #52647a;background:#111c29;color:#fff}
button{background:#2563eb;border:0;cursor:pointer;margin-left:6px}
table{width:100%;border-collapse:collapse;min-width:650px}th,td{text-align:left;padding:10px;border-bottom:1px solid #344255}
.tablewrap{overflow-x:auto}.positive{color:#5ee0a0}.negative{color:#ff8888}.status{font-weight:700}
</style></head><body>
<h1>Forex Signal Engine</h1><div class="muted">Broker-sourced DEMO trades · Read only · Live trading disabled</div>
<div class="panel"><label for="key">Dashboard access key</label><br><input id="key" type="password" autocomplete="off" placeholder="Enter your OAUTH_START_KEY" style="width:min(520px,90%)"><button id="load">Load trades</button><p id="status" class="muted">Enter your access key to securely load the broker snapshot.</p></div>
<div id="account" class="panel" hidden><div class="grid">
<div class="metric">Balance<b id="balance">—</b></div><div class="metric">Equity<b id="equity">—</b></div>
<div class="metric">Floating P/L<b id="floating">—</b></div><div class="metric">Open positions<b id="count">—</b></div>
<div class="metric">Today's P/L<b id="daily">—</b></div><div class="metric">Daily minimum target<b id="target">UNVERIFIED</b></div><div class="metric">Daily loss %<b id="lossPct">—</b></div><div class="metric">Realized P/L<b id="realized">—</b></div><div class="metric">Unrealized P/L<b id="unrealized">—</b></div><div class="metric">Day-start balance<b id="dayStart">—</b></div><div class="metric">Risk verification<b id="riskStatus">NOT ESTABLISHED</b></div><div class="metric">Account mode<b>DEMO</b></div>
</div></div>
<div class="panel"><h2>Open trades</h2><div class="tablewrap"><table><thead><tr><th>Position</th><th>Symbol ID</th><th>Side</th><th>Volume</th><th>Entry</th><th>Stop loss</th><th>Take profit</th><th>Floating P/L</th></tr></thead><tbody id="positions"><tr><td colspan="8" class="muted">No account data loaded.</td></tr></tbody></table></div></div>
<div class="panel"><h2>Trade visibility</h2><p id="history" class="muted">Closed-trade history is not yet included in this dashboard. The figures above come directly from the broker's current open-position snapshot.</p><small id="updated"></small></div>
<script>
const $=id=>document.getElementById(id);
const fmt=v=>v===null||v===undefined?"—":Number(v).toFixed(2);
function esc(v){return String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
async function load(){
 const key=$("key").value.trim(); if(!key){$("status").textContent="Enter the access key first.";return;}
 $("status").textContent="Contacting cTrader DEMO account…"; $("load").disabled=true;
 try{
  const r=await fetch("/ctrader/dashboard-data",{headers:{"X-Start-Key":key},cache:"no-store"});
  const data=await r.json(); if(!r.ok)throw new Error(data.detail||"Could not load broker data.");
  $("account").hidden=false;
  $("balance").textContent=fmt(data.balance); $("equity").textContent=fmt(data.equity);
  $("floating").textContent=fmt(data.net_unrealized_pnl);
  $("count").textContent=String(data.open_positions_count);
  $("daily").textContent=data.daily_pnl===null?"Not available":fmt(data.daily_pnl);
  const target=data.daily_profit_objective||{};
  $("target").textContent=target.status==="TARGET_MET"?"MET · "+fmt(target.daily_net_pnl)+" "+target.target_currency:
    target.status==="BELOW_TARGET"?"BELOW · "+fmt(target.remaining_to_target)+" "+target.target_currency+" TO GO":
    "UNVERIFIED · "+fmt(target.target_amount)+" "+(target.target_currency||"USD")+" TARGET";
  const verified=data.daily_loss_status==="VERIFIED" && data.risk_ready===true && data.history_complete===true;
  $("lossPct").textContent=verified?fmt(data.daily_loss_pct)+"%":"Not verified";
  $("realized").textContent=verified?fmt(data.realized_pnl):"Not verified";
  $("unrealized").textContent=verified?fmt(data.unrealized_pnl):"Not verified";
  $("dayStart").textContent=verified?fmt(data.day_start_balance):"Not verified";
  $("riskStatus").textContent=verified?"VERIFIED · READY":"NOT VERIFIED · RISK BLOCKED";
  const rows=data.open_positions||[];
  $("positions").innerHTML=rows.length?rows.map(p=>'<tr><td>'+esc(p.position_id)+'</td><td>'+esc(p.symbol_id)+'</td><td>'+esc(p.side)+'</td><td>'+esc(p.volume_units)+'</td><td>'+fmt(p.entry_price)+'</td><td>'+fmt(p.stop_loss)+'</td><td>'+fmt(p.take_profit)+'</td><td class="'+(Number(p.net_unrealized_pnl)>=0?"positive":"negative")+'">'+fmt(p.net_unrealized_pnl)+'</td></tr>').join(''):'<tr><td colspan="8">No open positions at the broker right now.</td></tr>';
  const currency=data.deposit_asset_code||"UNRESOLVED";
   const currencySource=data.deposit_currency_source||"UNRESOLVED";
  const assetDiag=data.deposit_asset_diagnostic||{};
  const dailyDiag=data.daily_reconciliation_diagnostic||{};
  const diagnosticText="Deposit currency: "+currency+" ("+currencySource+"); broker asset matches: "+String(assetDiag.matching_asset_count??"unknown")+"/"+String(assetDiag.asset_count??"unknown")+". Daily reconciliation: "+String(dailyDiag.status||data.daily_loss_status||"UNKNOWN")+(dailyDiag.reason? " ("+String(dailyDiag.reason).slice(0,180)+")":"")+".";
  $("history").textContent=(verified?"Daily risk figures reconciled from broker history. History complete; risk checks ready.":"Broker confirms "+rows.length+" open position(s), but daily risk is not verified. Risk-dependent actions must remain blocked until reconciliation succeeds.")+" "+diagnosticText;
  $("updated").textContent="Broker snapshot: "+new Date(data.as_of_utc).toLocaleString();
  $("status").textContent="Connected · DEMO account verified · read-only snapshot";
 }catch(e){$("status").textContent="Unable to load trades: "+e.message;}
 finally{$("load").disabled=false;}
}
$("load").addEventListener("click",load);
</script></body></html>""", headers={"Cache-Control":"no-store"})


@app.get("/ctrader/dashboard-data")
def ctrader_dashboard_data(x_start_key: str | None = Header(default=None)):
    """Return broker-confirmed DEMO positions for the protected read-only dashboard."""
    _require_start_key(x_start_key)
    try:
        with _connect() as conn:
            row = conn.execute("""
                SELECT access_token_enc, expires_at
                FROM ctrader_credentials WHERE id = 1
            """).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="cTrader authorization is not connected.")
        access_enc, expires_at = row
        expiry = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="cTrader access token expired; reauthorization is required.")
        access_token = _cipher().decrypt(access_enc.encode("ascii")).decode("utf-8")
        client_id = _required("CTRADER_CLIENT_ID")
        client_secret = _required("CTRADER_CLIENT_SECRET")
        authorised = discover_authorized_accounts(
            client_id=client_id, client_secret=client_secret, access_token=access_token,
        )
        demos = [
            item for item in authorised.get("accounts", [])
            if item.get("classification_confirmed") and item.get("isLive") is False
        ]
        if len(demos) != 1:
            raise HTTPException(status_code=409, detail="Exactly one explicitly classified DEMO account is required.")
        account_id = int(demos[0]["ctidTraderAccountId"])
        snapshot = fetch_demo_account_state(
            client_id=client_id, client_secret=client_secret,
            access_token=access_token, account_id=account_id,
        )
        if (snapshot.get("mode") != "DEMO"
                or not snapshot.get("account_classification_confirmed")
                or snapshot.get("account_id") != account_id):
            raise HTTPException(status_code=403, detail="A verified DEMO account snapshot is required.")
        result = {
            "mode": "DEMO", "read_only": True, "live_trading_enabled": False,
            **snapshot, "as_of_utc": datetime.now(timezone.utc).isoformat(),
            "daily_pnl": None,
            "deposit_currency_source": "BROKER_VERIFIED" if snapshot.get("deposit_asset_code") else "USER_CONFIRMED",
            "deposit_asset_code": snapshot.get("deposit_asset_code") or USER_CONFIRMED_DEMO_DEPOSIT_CURRENCY,
            "daily_profit_objective": evaluate_daily_profit_objective(
                daily_net_pnl=None,
                currency=snapshot.get("deposit_asset_code") or USER_CONFIRMED_DEMO_DEPOSIT_CURRENCY,
                currency_source="BROKER_VERIFIED" if snapshot.get("deposit_asset_code") else "USER_CONFIRMED",
                verified=False,
            ),
            "daily_reconciliation_diagnostic": {
                "status": "NOT_ATTEMPTED", "reason": "Daily history reconciliation has not completed.",
            },
        }
        try:
            daily = ctrader_demo_daily_loss(account_id=account_id, x_start_key=x_start_key)
            if daily.get("daily_loss_status") == "VERIFIED" and daily.get("risk_ready") is True:
                for field in (
                    "daily_pnl", "daily_loss_pct", "daily_loss_status", "risk_ready",
                    "day_start_balance", "realized_pnl", "unrealized_pnl",
                    "cashflow_adjustment", "day_start_utc", "history_complete",
                    "deposit_asset_code",
                ):
                    result[field] = daily.get(field)
                broker_currency = daily.get("deposit_asset_code") or snapshot.get("deposit_asset_code")
                currency = broker_currency or USER_CONFIRMED_DEMO_DEPOSIT_CURRENCY
                currency_source = "BROKER_VERIFIED" if broker_currency else "USER_CONFIRMED"
                result["deposit_asset_code"] = currency
                result["deposit_currency_source"] = currency_source
                result["daily_profit_objective"] = evaluate_daily_profit_objective(
                    daily_net_pnl=daily.get("daily_pnl"), currency=currency,
                    currency_source=currency_source, verified=True,
                )
                result["daily_reconciliation_diagnostic"] = {
                    "status": "VERIFIED", "reason": None,
                }
            else:
                result.update({
                    "daily_loss_status": daily.get("daily_loss_status", "NOT_ESTABLISHED"),
                    "risk_ready": False,
                    "daily_loss_pct": None,
                    "daily_reconciliation_diagnostic": {
                        "status": str(daily.get("daily_loss_status", "NOT_ESTABLISHED")),
                        "reason": "Broker daily history did not pass reconciliation checks.",
                    },
                })
        except HTTPException as exc:
            result.update({
                "daily_loss_status": "NOT_ESTABLISHED",
                "risk_ready": False,
                "daily_loss_pct": None,
                "daily_reconciliation_diagnostic": {
                    "status": "UNAVAILABLE",
                    "reason": str(exc.detail)[:180],
                },
            })
            logger.info("Dashboard daily risk unavailable; status=%s; reason=%s", exc.status_code, str(exc.detail)[:180])
        return result
    except HTTPException:
        raise
    except (CTraderAuthError, InvalidToken, UnicodeError, RuntimeError, ValueError) as exc:
        logger.exception("Read-only dashboard snapshot failed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="DEMO broker trade snapshot could not be verified.") from exc


@app.get("/strategy/performance/daily")
def strategy_performance_daily(
    start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    x_start_key: str | None = Header(default=None),
):
    """Read-only per-strategy daily DEMO executions, realized PnL, and rejection reasons."""
    _require_start_key(x_start_key)
    nairobi = timezone(timedelta(hours=3))
    today = datetime.now(nairobi).date()
    try:
        report_start = date.fromisoformat(start_date) if start_date else today - timedelta(days=29)
        report_end = date.fromisoformat(end_date) if end_date else today
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Dates must use YYYY-MM-DD.") from exc
    if report_start > report_end:
        raise HTTPException(status_code=422, detail="start_date must be on or before end_date.")
    if (report_end - report_start).days > 365:
        raise HTTPException(status_code=422, detail="The report range cannot exceed 366 calendar days.")
    try:
        with _connect() as conn:
            accounts = conn.execute(
                "SELECT DISTINCT account_id FROM demo_order_intents ORDER BY account_id"
            ).fetchall()
            if not accounts:
                return build_daily_strategy_performance(
                    [], start_date=report_start, end_date=report_end,
                )
            if len(accounts) != 1:
                raise HTTPException(
                    status_code=409,
                    detail="Multiple account ledgers exist; account attribution must be resolved before reporting.",
                )
            account_id = int(accounts[0][0])
            return get_daily_strategy_performance(
                conn, account_id=account_id,
                start_date=report_start, end_date=report_end,
            )
    except HTTPException:
        raise
    except (RuntimeError, ValueError, TypeError) as exc:
        logger.exception("Daily strategy performance report failed; exception_type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Daily strategy performance report is unavailable.") from exc
