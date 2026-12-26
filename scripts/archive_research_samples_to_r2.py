"""Stream supervised samples into verified 5,000-row R2 chunks; never delete source rows."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from research_sample_archive import (
    archive_configured, upload_sample_chunks, delete_archive_objects, DEFAULT_CHUNK_SIZE,
)

CHUNK_DDL = """
CREATE TABLE IF NOT EXISTS research_supervised_sample_archive_chunks (
    job_id TEXT NOT NULL REFERENCES research_tournament_jobs(job_id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    start_offset BIGINT NOT NULL CHECK (start_offset >= 0),
    object_key TEXT NOT NULL UNIQUE,
    row_count INTEGER NOT NULL CHECK (row_count > 0),
    uncompressed_bytes BIGINT NOT NULL CHECK (uncompressed_bytes >= 0),
    compressed_bytes BIGINT NOT NULL CHECK (compressed_bytes >= 0),
    sha256 TEXT NOT NULL,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (job_id, chunk_index)
)
"""

SELECT_SQL = """
SELECT sample_index,symbol,strategy,regime,direction,entry_timestamp,label_end_timestamp,
       independence_group,features_json,target,net_pips,net_r,cluster_sample_weight
FROM research_supervised_samples WHERE job_id=%s
ORDER BY entry_timestamp,symbol,direction,strategy,sample_index
"""


def _sample(row):
    return {"sample_index": row[0], "symbol": row[1], "strategy": row[2],
        "regime": row[3], "direction": row[4], "entry_timestamp": row[5],
        "label_end_timestamp": row[6], "independence_group": row[7],
        "features": row[8], "target": row[9], "net_pips": row[10],
        "net_r": row[11], "cluster_sample_weight": row[12]}


def _rollback_and_cleanup_uploaded_objects(conn, object_keys: list[str]) -> list[str]:
    """Return possible orphans; never delete objects unless rollback is confirmed."""
    try:
        conn.rollback()
    except Exception:
        return list(dict.fromkeys(object_keys))
    try:
        return delete_archive_objects(object_keys)
    except Exception:
        return list(dict.fromkeys(object_keys))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
        help="upload, verify and record chunks; PostgreSQL source rows remain untouched")
    parser.add_argument("--limit", type=int, default=None, help="maximum jobs to process")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    args = parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        parser.error("DATABASE_URL is required.")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive.")
    if args.chunk_size < 1:
        parser.error("--chunk-size must be positive.")
    if args.apply and not archive_configured():
        parser.error("All R2 environment variables must be configured before --apply.")

    totals = {"jobs": 0, "rows": 0, "chunks": 0,
              "uncompressed_bytes_estimate": 0, "compressed_bytes_estimate": 0}
    uploaded_object_keys = []
    conn = None
    transaction_body_completed = False
    try:
      with psycopg.connect(database_url) as conn:
          # Use one stable snapshot for counts and streamed rows. Dry-run is strictly read-only.
          if args.apply:
              conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
          else:
              conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
          exists = conn.execute(
              "SELECT to_regclass('public.research_supervised_sample_archive_chunks')"
          ).fetchone()[0] is not None
          if args.apply:
              conn.execute(CHUNK_DDL)
              exists = True
          if exists:
              query = """
                  SELECT s.job_id
                  FROM research_supervised_samples s
                  GROUP BY s.job_id
                  HAVING COUNT(*) <> COALESCE((
                      SELECT SUM(c.row_count)
                      FROM research_supervised_sample_archive_chunks c
                      WHERE c.job_id=s.job_id
                  ), 0)
                  OR COALESCE((
                      SELECT MIN(c.start_offset)
                      FROM research_supervised_sample_archive_chunks c
                      WHERE c.job_id=s.job_id
                  ), -1) <> 0
                  OR COALESCE((
                      SELECT MAX(c.start_offset + c.row_count)
                      FROM research_supervised_sample_archive_chunks c
                      WHERE c.job_id=s.job_id
                  ), -1) <> COUNT(*)
                  OR EXISTS (
                      SELECT 1 FROM (
                          SELECT start_offset,
                                 LAG(start_offset + row_count) OVER (ORDER BY start_offset) AS previous_end
                          FROM research_supervised_sample_archive_chunks
                          WHERE job_id=s.job_id
                      ) manifest_order
                      WHERE previous_end IS NOT NULL AND start_offset <> previous_end
                  )
                  ORDER BY s.job_id
              """
          else:
              query = "SELECT DISTINCT job_id FROM research_supervised_samples ORDER BY job_id"
          if args.limit is not None:
              query += " LIMIT %s"
              jobs = conn.execute(query, (args.limit,)).fetchall()
          else:
              jobs = conn.execute(query).fetchall()

          for (job_id,) in jobs:
              # Rebuild only incomplete jobs from offset zero. The transaction keeps
              # the previous manifest intact if any upload or verification fails.
              if args.apply:
                  conn.execute(
                      "DELETE FROM research_supervised_sample_archive_chunks WHERE job_id=%s",
                      (job_id,),
                  )
              total_rows = conn.execute(
                  "SELECT COUNT(*) FROM research_supervised_samples WHERE job_id=%s", (job_id,)
              ).fetchone()[0]
              job_chunks = 0
              job_bytes = 0
              job_uncompressed_bytes = 0
              with conn.cursor(name=f"archive_{str(job_id)[:24]}") as cursor:
                  cursor.execute(SELECT_SQL, (job_id,))
                  chunk_index = 0
                  offset = 0
                  while True:
                      batch = cursor.fetchmany(args.chunk_size)
                      if not batch:
                          break
                      samples = [_sample(row) for row in batch]
                      if args.apply:
                          manifests = upload_sample_chunks(
                              str(job_id), samples, chunk_size=args.chunk_size,
                              start_chunk_index=chunk_index, start_offset=offset,
                          )
                          uploaded_object_keys.extend(m["object_key"] for m in manifests)
                          manifest = manifests[0]
                          conn.execute("""
                              INSERT INTO research_supervised_sample_archive_chunks
                              (job_id,chunk_index,start_offset,object_key,row_count,
                               uncompressed_bytes,compressed_bytes,sha256,archived_at)
                              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NOW())
                              ON CONFLICT (job_id,chunk_index) DO UPDATE SET
                                start_offset=EXCLUDED.start_offset, object_key=EXCLUDED.object_key,
                                row_count=EXCLUDED.row_count, uncompressed_bytes=EXCLUDED.uncompressed_bytes,
                                compressed_bytes=EXCLUDED.compressed_bytes, sha256=EXCLUDED.sha256,
                                archived_at=NOW()
                          """, (job_id, chunk_index, offset, manifest["object_key"],
                                manifest["row_count"], manifest["uncompressed_bytes"],
                                manifest["compressed_bytes"], manifest["sha256"]))
                          size = manifest["compressed_bytes"]
                          raw_size = manifest["uncompressed_bytes"]
                      else:
                          # The dry-run estimate uses the same deterministic encoder without provider writes.
                          from research_sample_archive import _encode_rows
                          encoded = _encode_rows(str(job_id), samples, chunk_index=chunk_index,
                                                 start_offset=offset)
                          size = encoded["compressed_bytes"]
                          raw_size = encoded["uncompressed_bytes"]
                      job_bytes += size
                      job_uncompressed_bytes += raw_size
                      job_chunks += 1
                      offset += len(samples)
                      chunk_index += 1
              if offset != total_rows:
                  raise RuntimeError(f"Source row count changed while archiving job {job_id}: {offset} != {total_rows}")
              if args.apply:
                  stored = conn.execute("""
                      SELECT COALESCE(SUM(row_count),0), COUNT(*)
                      FROM research_supervised_sample_archive_chunks WHERE job_id=%s
                  """, (job_id,)).fetchone()
                  expected_chunks = (int(total_rows) + args.chunk_size - 1) // args.chunk_size
                  if int(stored[0]) != int(total_rows) or int(stored[1]) != expected_chunks:
                      raise RuntimeError(f"Chunk manifest verification failed for job {job_id}")
              totals["jobs"] += 1
              totals["rows"] += total_rows
              totals["chunks"] += job_chunks
              totals["compressed_bytes_estimate"] += job_bytes
              totals["uncompressed_bytes_estimate"] += job_uncompressed_bytes
              print(json.dumps({"job_id": str(job_id),
                  "status": "archived_and_verified" if args.apply else "dry_run",
                  "rows": total_rows, "chunks": job_chunks,
                  "uncompressed_bytes": job_uncompressed_bytes, "compressed_bytes": job_bytes,
                  "compression_ratio": round(job_uncompressed_bytes / job_bytes, 3) if job_bytes else None}))

          # If context-manager commit fails after this point, its outcome is
          # uncertain. Never delete objects that a committed manifest may reference.
          transaction_body_completed = True

    except Exception as original_error:
        if args.apply:
            orphaned = list(getattr(original_error, "orphan_object_keys", []))
            if uploaded_object_keys:
                if transaction_body_completed:
                    # The exception may have occurred during COMMIT. Keep every
                    # uploaded object; the age-gated reconciler will inspect manifests.
                    orphaned.extend(uploaded_object_keys)
                    print(
                        "Archive transaction outcome is uncertain; leaving uploaded "
                        "objects untouched for reconciliation.",
                        file=sys.stderr,
                    )
                elif conn is not None:
                    # The failure occurred in the transaction body. Only clean R2
                    # after PostgreSQL explicitly confirms rollback.
                    rollback_candidates = list(dict.fromkeys(uploaded_object_keys + orphaned))
                    possible_orphans = _rollback_and_cleanup_uploaded_objects(conn, rollback_candidates)
                    orphaned.extend(possible_orphans)
                    if possible_orphans:
                        print(
                            "Rollback or cleanup was not fully confirmed; remaining "
                            "objects are left for reconciliation.",
                            file=sys.stderr,
                        )
                else:
                    # Connection establishment failed before a transaction existed.
                    orphaned.extend(uploaded_object_keys)
            orphaned = list(dict.fromkeys(orphaned))
            if orphaned:
                print(json.dumps({
                    "status": "cleanup_incomplete_or_outcome_uncertain",
                    "orphan_object_keys": orphaned,
                    "original_error": str(original_error),
                    "reconciliation_command": "python scripts/reconcile_research_sample_archive.py",
                }), file=sys.stderr)
        raise

    print(json.dumps({"status": "complete", "mode": "apply" if args.apply else "dry_run",
        **totals, "source_rows_deleted": 0}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
