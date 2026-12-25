"""Archive existing supervised research samples to R2 without deleting PostgreSQL rows.

Default mode is a read-only size estimate. Pass --apply to upload, verify and
record manifests. Source rows are intentionally retained as the rollback copy.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from research_sample_archive import (
    archive_configured,
    build_archive_payload,
    upload_samples,
)


MANIFEST_DDL = """
CREATE TABLE IF NOT EXISTS research_supervised_sample_archives (
    job_id TEXT PRIMARY KEY REFERENCES research_tournament_jobs(job_id) ON DELETE CASCADE,
    object_key TEXT NOT NULL UNIQUE,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    uncompressed_bytes BIGINT NOT NULL CHECK (uncompressed_bytes >= 0),
    compressed_bytes BIGINT NOT NULL CHECK (compressed_bytes >= 0),
    sha256 TEXT NOT NULL,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="upload and verify archives; source rows remain untouched")
    parser.add_argument("--limit", type=int, default=None, help="maximum number of jobs to process")
    args = parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        parser.error("DATABASE_URL is required.")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive.")
    if args.apply and not archive_configured():
        parser.error("All R2 environment variables must be configured before --apply.")

    with psycopg.connect(database_url, autocommit=True) as conn:
        manifest_exists = conn.execute(
            "SELECT to_regclass('public.research_supervised_sample_archives')"
        ).fetchone()[0] is not None
        if args.apply:
            conn.execute(MANIFEST_DDL)
            manifest_exists = True
        if manifest_exists:
            query = """
                SELECT samples.job_id
                FROM research_supervised_samples AS samples
                LEFT JOIN research_supervised_sample_archives AS archives
                  ON archives.job_id=samples.job_id
                WHERE archives.job_id IS NULL
                GROUP BY samples.job_id
                ORDER BY samples.job_id
            """
        else:
            query = """
                SELECT DISTINCT job_id
                FROM research_supervised_samples
                ORDER BY job_id
            """
        if args.limit is not None:
            query += " LIMIT %s"
            jobs = conn.execute(query, (args.limit,)).fetchall()
        else:
            jobs = conn.execute(query).fetchall()

        totals = {"jobs": 0, "rows": 0, "compressed_bytes_estimate": 0}
        for (job_id,) in jobs:
            db_rows = conn.execute("""
                SELECT sample_index,symbol,strategy,regime,direction,
                       entry_timestamp,label_end_timestamp,independence_group,
                       features_json,target,net_pips,net_r,cluster_sample_weight
                FROM research_supervised_samples
                WHERE job_id=%s
                ORDER BY entry_timestamp,symbol,direction,strategy,sample_index
            """, (job_id,)).fetchall()
            samples = [
                {
                    "sample_index": row[0], "symbol": row[1], "strategy": row[2],
                    "regime": row[3], "direction": row[4],
                    "entry_timestamp": row[5], "label_end_timestamp": row[6],
                    "independence_group": row[7], "features": row[8],
                    "target": row[9], "net_pips": row[10], "net_r": row[11],
                    "cluster_sample_weight": row[12],
                }
                for row in db_rows
            ]
            payload = build_archive_payload(str(job_id), samples)
            totals["jobs"] += 1
            totals["rows"] += len(samples)
            totals["compressed_bytes_estimate"] += payload["compressed_bytes"]

            if args.apply:
                manifest = upload_samples(str(job_id), samples)
                with conn.transaction():
                    conn.execute("""
                        INSERT INTO research_supervised_sample_archives (
                            job_id,object_key,row_count,uncompressed_bytes,
                            compressed_bytes,sha256,archived_at
                        ) VALUES (%s,%s,%s,%s,%s,%s,NOW())
                        ON CONFLICT (job_id) DO UPDATE SET
                            object_key=EXCLUDED.object_key,
                            row_count=EXCLUDED.row_count,
                            uncompressed_bytes=EXCLUDED.uncompressed_bytes,
                            compressed_bytes=EXCLUDED.compressed_bytes,
                            sha256=EXCLUDED.sha256,
                            archived_at=NOW()
                    """, (
                        job_id, manifest["object_key"], manifest["row_count"],
                        manifest["uncompressed_bytes"], manifest["compressed_bytes"],
                        manifest["sha256"],
                    ))
                print(json.dumps({
                    "job_id": job_id, "status": "archived_and_verified",
                    "rows": len(samples), "compressed_bytes": manifest["compressed_bytes"],
                }))
            else:
                print(json.dumps({
                    "job_id": job_id, "status": "dry_run",
                    "rows": len(samples), "compressed_bytes_estimate": payload["compressed_bytes"],
                }))

    print(json.dumps({
        "status": "complete",
        "mode": "apply" if args.apply else "dry_run",
        **totals,
        "source_rows_deleted": 0,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
