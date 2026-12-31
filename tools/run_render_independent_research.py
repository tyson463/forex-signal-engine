#!/usr/bin/env python3
"""Run the Render-isolated independent M15 strategy research tournament.

The Recovery URL comes from DATABASE_URL or the private local config file.
A --one-shot run requires the global research switch to remain OFF; a normal
run requires it to be ON. This runner never imports cTrader credentials,
broker APIs, order execution, or live-trading controls.
"""
from __future__ import annotations

import json
import math
import os
import queue
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

# When invoked as `python tools/run_render_independent_research.py`, Python places
# tools/ (not the repository root) at sys.path[0]. Add the checkout root so
# root-level research modules and the tools namespace resolve consistently.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import psycopg

from research_independent_history import load_independent_history
from research_pipeline import run_research_tournament
from tools.research_database_config import load_database_url
from render_independent_satan_outcomes import (ensure_render_satan_outcome_schema,
                                     persist_render_independent_satan_outcomes)

def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


REPORT_KEYS = (
    "symbols", "trade_count", "tournament", "directional_tournament",
    "full_ecosystem_report", "global_portfolio_risk_report",
    "daily_performance", "rejected_candidate_count", "rejected_candidates",
    "specialist_discovery", "specialist_rankings", "specialist_rolling_oos",
    "specialist_promotion_gate", "specialist_validation",
    "conditional_strategy_switching_replay", "specialist_partition_counts", "cost_sensitivity",
    "directional_cost_sensitivity", "cost_model", "totals",
    "supervised_dataset_summary", "supervised_model_evaluation",
    "independence_grouping_diagnostics", "rejection_diagnostics",
    "daily_rejection_performance",
)


def _persist_samples(conn, job_id: str, rows: list[dict]) -> int:
    if not rows:
        return 0
    values = (
        (
            job_id, index, row["symbol"], row["strategy"], row["regime"],
            row["direction"], row["entry_timestamp"], row["label_end_timestamp"],
            row["independence_group"], json.dumps(_json_safe(row["features"]), allow_nan=False),
            row["target"], row["net_pips"], row["net_r"],
            row["cluster_sample_weight"],
        )
        for index, row in enumerate(rows)
    )
    with conn.cursor() as cursor:
        cursor.executemany("""
            INSERT INTO render_independent_research_samples (
                job_id,sample_index,symbol,strategy,regime,direction,
                entry_timestamp,label_end_timestamp,independence_group,
                features_json,target,net_pips,net_r,cluster_sample_weight
            ) VALUES (
                %s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s
            )
        """, values)
    return len(rows)


def _persist_completed_result(
    database_url: str, *, job_id: str, result: dict,
    trades: list[dict], samples: list[dict], max_attempts: int = 8,
) -> int:
    """Commit all final research outputs, reconnecting after transient DB loss.

    Every write is inside one transaction. SATAN rows are upserted and samples
    are replaced by job_id, so retrying after an ambiguous connection failure
    is safe: a committed first attempt is idempotently replayed.
    """
    delay = 1.0
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            with psycopg.connect(database_url, connect_timeout=10) as conn:
                ensure_render_satan_outcome_schema(conn)
                satan_count = persist_render_independent_satan_outcomes(
                    conn, job_id=job_id, trades=trades
                )
                result["satan_outcome_persisted_count"] = satan_count
                conn.execute(
                    "DELETE FROM render_independent_research_samples WHERE job_id=%s",
                    (job_id,),
                )
                _persist_samples(conn, job_id, samples)
                updated = conn.execute("""
                    UPDATE render_independent_research_jobs
                    SET status='completed',result_json=%s::jsonb,
                        progress_stage='completed',error_code=NULL,
                        heartbeat_at=NULL,updated_at=NOW()
                    WHERE job_id=%s AND status='running'
                """, (json.dumps(result, allow_nan=False), job_id))
                if updated.rowcount != 1:
                    existing = conn.execute("""
                        SELECT status,(result_json IS NOT NULL)
                        FROM render_independent_research_jobs WHERE job_id=%s
                    """, (job_id,)).fetchone()
                    # The server may have committed successfully but the client
                    # lost the commit acknowledgement. Treat that ambiguous
                    # outcome as success rather than changing a completed job
                    # to failed during the retry.
                    if existing and existing[0] == "completed" and existing[1]:
                        return satan_count
                    raise RuntimeError(
                        f"research_job_not_running_during_final_persistence:{job_id}"
                    )
            return satan_count
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            last_error = exc
            if attempt >= max_attempts:
                break
            print(
                f"WARNING: final result persistence connection failed; "
                f"reconnecting ({attempt}/{max_attempts - 1}): "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr, flush=True,
            )
            time.sleep(delay)
            delay = min(15.0, delay * 2.0)
    raise RuntimeError(
        f"research_result_persistence_failed_after_{max_attempts}_attempts"
    ) from last_error


def _heartbeat_connection(database_url: str):
    """Bound heartbeat connection latency so telemetry cannot stall research."""
    # Neon transaction poolers reject statement_timeout/lock_timeout when
    # sent through libpq startup options. Keep connection establishment bounded,
    # but do not send session GUCs in the startup packet; heartbeat UPDATEs are
    # short and independently retried.
    return psycopg.connect(
        database_url,
        connect_timeout=8,
        autocommit=True,
    )


def _record_loading_heartbeat(
    database_url: str, job_id: str, rows_read: int, elapsed_seconds: float
) -> None:
    """Persist batch progress without allowing telemetry to stop data loading."""
    # progress_stage is already the job's durable, user-visible stage field.
    # Keep the payload short and bounded while exposing both throughput inputs.
    stage = (
        f"independent_data_loading rows={int(rows_read)} "
        f"elapsed_s={max(0.0, float(elapsed_seconds)):.1f}"
    )[:80]
    try:
        with _heartbeat_connection(database_url) as heartbeat_conn:
            heartbeat_conn.execute("""
                UPDATE render_independent_research_jobs
                SET heartbeat_at=NOW(),updated_at=NOW(),
                    progress_stage=%s,error_code=NULL
                WHERE job_id=%s AND status='running'
            """, (stage, job_id))
    except psycopg.Error:
        # Connection failures and server-side query/lock cancellations are
        # telemetry failures, not reasons to abort the main research run.
        return


def _start_tournament_heartbeat_worker(database_url: str, job_id: str):
    """Return nonblocking progress and stop callbacks with periodic DB heartbeats.

    Progress callbacks only update an in-memory size-one queue. The worker
    refreshes the durable heartbeat every three seconds even if the loader or
    tournament is between checkpoints. Failed connections are retried with
    bounded backoff instead of silently dropping all later progress.
    """
    pending = queue.Queue(maxsize=1)
    stopping = threading.Event()
    latest_stage = ["independent_data_loading starting"]
    last_success = [0.0]
    last_warning = [0.0]

    def publish(stage: str) -> None:
        value = str(stage)[:80]
        latest_stage[0] = value
        try:
            pending.put_nowait(value)
        except queue.Full:
            try:
                pending.get_nowait()
            except queue.Empty:
                pass
            try:
                pending.put_nowait(value)
            except queue.Full:
                pass

    def deliver() -> None:
        connection = None
        retry_delay = 1.0
        while not stopping.is_set():
            try:
                stage = pending.get(timeout=1.0)
            except queue.Empty:
                stage = latest_stage[0]

            now = time.monotonic()
            # Refresh the durable heartbeat every three seconds,
            # even when no new progress callback arrives.
            if stage == latest_stage[0] and now - last_success[0] < 3.0:
                continue

            try:
                if connection is None or connection.closed:
                    connection = _heartbeat_connection(database_url)
                cursor = connection.execute("""
                    UPDATE render_independent_research_jobs
                    SET heartbeat_at=NOW(),updated_at=NOW(),progress_stage=%s,
                        error_code=NULL
                    WHERE job_id=%s AND status='running'
                """, (stage, job_id))
                if cursor.rowcount == 0:
                    print(
                        f"WARNING: research heartbeat found no running job: {job_id}",
                        file=sys.stderr, flush=True,
                    )
                    break
                last_success[0] = time.monotonic()
                retry_delay = 1.0
            except psycopg.Error as exc:
                if connection is not None:
                    try:
                        connection.close()
                    except psycopg.Error:
                        pass
                connection = None
                now = time.monotonic()
                if now - last_warning[0] >= 15.0:
                    print(
                        f"WARNING: research heartbeat delivery failed; retrying: "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr, flush=True,
                    )
                    last_warning[0] = now
                stopping.wait(retry_delay)
                retry_delay = min(15.0, retry_delay * 2.0)

        if connection is not None:
            try:
                connection.close()
            except psycopg.Error:
                pass

    worker = threading.Thread(
        target=deliver, name="research-heartbeat", daemon=True
    )
    worker.start()

    def stop() -> None:
        stopping.set()
        worker.join(timeout=10.0)
        if worker.is_alive():
            print(
                f"WARNING: research heartbeat worker did not stop cleanly: {job_id}",
                file=sys.stderr, flush=True,
            )

    return publish, stop

def _run_without_one_shot_lock(
    database_url: str, *, one_shot: bool = False,
    claimed_job_id: str | None = None,
) -> dict:
    job_id = claimed_job_id or uuid4().hex
    with psycopg.connect(database_url) as conn:
        control = conn.execute(
            "SELECT enabled FROM research_runtime_control WHERE id=1"
        ).fetchone()
        if one_shot:
            if not control or control[0] is not False:
                raise RuntimeError("one_shot_requires_global_research_runtime_to_remain_disabled")
            active_jobs = conn.execute("""
                SELECT job_id FROM render_independent_research_jobs
                WHERE status IN ('starting','running') AND job_id <> %s
                ORDER BY created_at
            """, (job_id,)).fetchall()
            if active_jobs:
                active_ids = ",".join(row[0] for row in active_jobs)
                raise RuntimeError(
                    "one_shot_blocked_by_active_research_jobs:" + active_ids
                )
            coverage = conn.execute("""
                SELECT symbol,count(*) AS candles,count(spread_pips) AS spread_rows,
                       count(*) FILTER (WHERE source_name='dukascopy_m1_bid_ask_aggregated') AS source_rows,
                       count(*) FILTER (
                           WHERE source_batch_id IS NOT NULL AND EXISTS (
                               SELECT 1 FROM research_market_data_batches b
                               WHERE b.batch_id=research_market_candles.source_batch_id
                                 AND b.timeframe='M15'
                                 AND b.source_name=research_market_candles.source_name
                           )
                       ) AS provenance_rows,
                       min(candle_at),max(candle_at),
                       (max(candle_at) >= NOW() - INTERVAL '96 hours') AS fresh
                FROM research_market_candles
                WHERE timeframe='M15'
                  AND candle_at >= '2026-03-26 00:00:00+00'::timestamptz
                  AND candle_at < NOW() + INTERVAL '15 minutes'
                GROUP BY symbol ORDER BY symbol
            """).fetchall()
            expected = {"EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD",
                        "NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"}
            if {row[0] for row in coverage} != expected:
                raise RuntimeError("one_shot_requires_all_11_validated_fx_pairs")
            for symbol, candles, spread_rows, source_rows, provenance_rows, first, last, fresh in coverage:
                if (candles <= 0 or candles != spread_rows or candles != source_rows
                        or candles != provenance_rows):
                    raise RuntimeError(f"one_shot_data_quality_or_provenance_gate_failed:{symbol}")
                if first is None or last is None or first.date().isoformat() > "2026-03-27":
                    raise RuntimeError(f"one_shot_history_window_gate_failed:{symbol}")
                # A fixed historical end date can silently admit stale data.
                # Require each pair to have a recent candle as well as the full
                # history/spread/provenance checks. 96h tolerates weekends but
                # fails closed after a prolonged market-data outage.
                if not fresh:
                    raise RuntimeError(
                        f"one_shot_market_data_stale_over_96h:{symbol}:{last.isoformat()}"
                    )
            # The loader consumes every M15 row, not only the coverage window.
            # Gate the complete loaded inventory so out-of-window rows cannot
            # bypass source, spread, or batch-provenance validation.
            inventory = conn.execute("""
                SELECT count(*) AS candles,
                       count(spread_pips) AS spread_rows,
                       count(*) FILTER (
                           WHERE source_name='dukascopy_m1_bid_ask_aggregated'
                       ) AS source_rows,
                       count(*) FILTER (
                           WHERE source_batch_id IS NOT NULL AND EXISTS (
                               SELECT 1 FROM research_market_data_batches b
                               WHERE b.batch_id=research_market_candles.source_batch_id
                                 AND b.timeframe='M15'
                                 AND b.source_name=research_market_candles.source_name
                           )
                       ) AS provenance_rows
                FROM research_market_candles
                WHERE timeframe='M15'
            """).fetchone()
            if not inventory or not inventory[0] or any(
                    count != inventory[0] for count in inventory[1:]):
                raise RuntimeError("one_shot_full_inventory_quality_or_provenance_gate_failed")
        elif not control or control[0] is not True:
            raise RuntimeError("research_runtime_switch_is_paused; enable research explicitly before running")
        if claimed_job_id:
            claimed = conn.execute("""
                UPDATE render_independent_research_jobs
                SET status='running', progress_stage='independent_data_loading',
                    error_code=NULL, heartbeat_at=NOW(), updated_at=NOW()
                WHERE job_id=%s AND status='starting' AND timeframe='M15I'
                RETURNING job_id
            """, (job_id,)).fetchone()
            if not claimed:
                raise RuntimeError("render_independent_job_not_claimed:" + job_id)
        else:
            conn.execute("""
                INSERT INTO render_independent_research_jobs
                    (job_id,status,timeframe,pages,progress_stage,heartbeat_at)
                VALUES (%s,'running','M15',0,'independent_data_loading',NOW())
            """, (job_id,))

    publish_heartbeat, stop_heartbeat = _start_tournament_heartbeat_worker(
        database_url, job_id
    )
    try:
        loading_started = time.monotonic()
        with psycopg.connect(database_url) as conn:
            history, pip_sizes, spreads, hourly, quality = load_independent_history(
                conn, batch_size=20000,
                progress_callback=lambda rows_read: publish_heartbeat(
                    f"independent_data_loading rows={rows_read} "
                    f"elapsed_s={time.monotonic() - loading_started:.1f}"
                ),
            )
            # Report only batches that actually back M15 candle rows loaded
            # by this runner. Keep unlinked imports visible in a separate
            # inventory; never silently mix them into the active data manifest.
            batch_manifest = conn.execute("""
                SELECT b.batch_id,b.source_name,b.source_reference,b.rows_inserted,
                       b.first_candle_at,b.last_candle_at
                FROM research_market_data_batches b
                WHERE b.timeframe='M15'
                  AND EXISTS (
                      SELECT 1 FROM research_market_candles c
                      WHERE c.timeframe='M15'
                        AND c.source_batch_id=b.batch_id
                  )
                ORDER BY b.imported_at,b.batch_id
            """).fetchall()
            unlinked_batch_manifest = conn.execute("""
                SELECT b.batch_id,b.source_name,b.source_reference,b.rows_inserted,
                       b.first_candle_at,b.last_candle_at
                FROM research_market_data_batches b
                WHERE b.timeframe='M15'
                  AND NOT EXISTS (
                      SELECT 1 FROM research_market_candles c
                      WHERE c.timeframe='M15'
                        AND c.source_batch_id=b.batch_id
                  )
                ORDER BY b.imported_at,b.batch_id
            """).fetchall()
            unattributed_candle_count = conn.execute("""
                SELECT count(*) FROM research_market_candles
                WHERE timeframe='M15' AND source_batch_id IS NULL
            """).fetchone()[0]

        last_checkpoint_at = [0.0]

        def record_tournament_checkpoint(stage: str) -> None:
            now = time.monotonic()
            if now - last_checkpoint_at[0] >= 5.0 or stage in {
                "before_symbol", "before_global_validation"
            }:
                # Queue-only callback: never performs network or database I/O.
                publish_heartbeat(stage)
                last_checkpoint_at[0] = now

        tournament = run_research_tournament(
            history, pip_sizes=pip_sizes, spreads_pips=spreads,
            spreads_pips_by_utc_hour=hourly,
            checkpoint=record_tournament_checkpoint,
        )
        publish_heartbeat("finalizing_result_persistence")
        missing = [key for key in REPORT_KEYS if key not in tournament]
        if missing:
            raise ValueError("incomplete research result: " + ",".join(missing))
        summary = {key: tournament[key] for key in REPORT_KEYS}
        samples = tournament.get("supervised_dataset", {}).get("rows", [])
        result = {
            "result_schema_version": 4,
            "job_id": job_id,
            "code_revision": os.getenv("GIT_COMMIT_SHA") or os.getenv("GITHUB_SHA"),
            "timeframe": "M15",
            "data_source": "independent_research_market_candles",
            "market_data_quality": quality,
            "market_data_batches": [
                {
                    "batch_id": row[0], "source_name": row[1],
                    "source_reference": row[2], "rows_inserted": row[3],
                    "first_candle_at": row[4].isoformat() if row[4] else None,
                    "last_candle_at": row[5].isoformat() if row[5] else None,
                } for row in batch_manifest
            ],
            "unlinked_market_data_batches": [
                {
                    "batch_id": row[0], "source_name": row[1],
                    "source_reference": row[2], "rows_inserted": row[3],
                    "first_candle_at": row[4].isoformat() if row[4] else None,
                    "last_candle_at": row[5].isoformat() if row[5] else None,
                } for row in unlinked_batch_manifest
            ],
            "unattributed_m15_candle_count": unattributed_candle_count,
            "spread_cost_source": "independent per-candle spread observations; empirical p90 by UTC entry hour",
            "cost_warning": (
                "Spread-only historical proxy from imported independent data. "
                "Commission, slippage, swap/financing and account-currency conversion "
                "are not included and must not be treated as verified."
            ),
            "tournament": summary,
            "research_only": True, "execution_enabled": False,
            "orders_submitted": False,
        }
        result = _json_safe(result)
        satan_outcome_persisted_count = _persist_completed_result(
            database_url, job_id=job_id, result=result,
            trades=tournament.get("trades", []), samples=samples,
        )
        stop_heartbeat()
        return {"job_id": job_id, "status": "completed",
                "trade_count": tournament["trade_count"],
                "rejected_candidate_count": tournament["rejected_candidate_count"],
                "supervised_sample_count": len(samples),
                "research_only": True, "orders_submitted": False}
    except BaseException as exc:
        # Stop the shared progress worker even if loading is interrupted.
        stop_heartbeat()
        # KeyboardInterrupt (SIGINT) inherits from BaseException, not Exception.
        # Record an interrupted one-shot instead of leaving a false 'running' job.
        interrupted = isinstance(exc, KeyboardInterrupt)
        stage = "interrupted" if interrupted else "failed"
        try:
            with psycopg.connect(database_url) as conn:
                conn.execute("""
                    UPDATE render_independent_research_jobs
                    SET status='failed',error_code=%s,progress_stage=%s,
                        heartbeat_at=NULL,updated_at=NOW()
                    WHERE job_id=%s
                """, (type(exc).__name__[:80], stage, job_id))
        except Exception as reporting_exc:
            print(
                f"WARNING: could not persist research failure status: "
                f"{type(reporting_exc).__name__}: {reporting_exc}",
                flush=True,
            )
        raise


# A Render-specific session lock serializes only Render independent one-shot invocations.
# The active-job guard below separately prevents overlap with any other runner.
ONE_SHOT_ADVISORY_LOCK_KEY = 5065786268250031172


def run(
    database_url: str, *, one_shot: bool = False,
    claimed_job_id: str | None = None,
) -> dict:
    if claimed_job_id and not one_shot:
        raise ValueError("claimed_independent_job_requires_one_shot_mode")
    if not one_shot:
        return _run_without_one_shot_lock(database_url, one_shot=False)

    with psycopg.connect(database_url, autocommit=True) as lock_conn:
        acquired = lock_conn.execute(
            "SELECT pg_try_advisory_lock(%s)", (ONE_SHOT_ADVISORY_LOCK_KEY,)
        ).fetchone()[0]
        if not acquired:
            raise RuntimeError("one_shot_research_runner_already_active")
        try:
            return _run_without_one_shot_lock(
                database_url, one_shot=True, claimed_job_id=claimed_job_id
            )
        finally:
            # A dropped PostgreSQL session releases its session advisory lock
            # server-side. Do not mask the original research error if the
            # connection is already broken while attempting explicit unlock.
            try:
                lock_conn.execute(
                    "SELECT pg_advisory_unlock(%s)", (ONE_SHOT_ADVISORY_LOCK_KEY,)
                )
            except (psycopg.OperationalError, psycopg.InterfaceError):
                try:
                    lock_conn.close()
                except psycopg.Error:
                    pass


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--one-shot", action="store_true",
                        help="run one authorized research-only tournament while the global runtime switch remains OFF")
    args = parser.parse_args()
    database_url = load_database_url()
    print(json.dumps(run(database_url, one_shot=args.one_shot), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())