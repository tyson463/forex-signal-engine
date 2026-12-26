"""Reconcile orphaned supervised-sample archive objects against PostgreSQL manifests.

Default mode is read-only. --apply deletes only unreferenced objects older than
the configured grace period; source rows and manifest rows are never changed.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

import boto3
import psycopg

PREFIX = "research-supervised-samples/"


def reconcile_objects(s3, *, bucket: str, referenced: set[str],
                      grace_hours: float, apply: bool = False) -> dict:
    if grace_hours < 1:
        raise ValueError("grace_hours must be at least 1 hour")
    cutoff = datetime.now(timezone.utc) - timedelta(hours=grace_hours)
    scanned = 0
    candidates = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=PREFIX):
        for item in page.get("Contents", []):
            scanned += 1
            key = item["Key"]
            if key not in referenced and item["LastModified"] < cutoff:
                candidates.append({"key": key, "size": int(item.get("Size", 0)),
                                   "last_modified": item["LastModified"].isoformat()})
    deleted = 0
    if apply:
        for item in candidates:
            s3.delete_object(Bucket=bucket, Key=item["key"])
            deleted += 1
    return {
        "objects_scanned": scanned,
        "referenced_objects": len(referenced),
        "orphan_candidates": len(candidates),
        "deleted": deleted,
        "candidate_bytes": sum(item["size"] for item in candidates),
        "candidates": candidates,
    }


def load_referenced_object_keys(conn) -> set[str]:
    """Load every supported manifest format; fail closed if either table is absent."""
    tables = conn.execute("""
        SELECT
            to_regclass('public.research_supervised_sample_archive_chunks'),
            to_regclass('public.research_supervised_sample_archives')
    """).fetchone()
    if not tables or any(table is None for table in tables):
        raise RuntimeError(
            "One or more archive manifest tables are missing; refusing orphan cleanup."
        )

    referenced = {
        row[0] for row in conn.execute(
            "SELECT object_key FROM research_supervised_sample_archive_chunks"
        ).fetchall()
    }
    referenced.update(
        row[0] for row in conn.execute(
            "SELECT object_key FROM research_supervised_sample_archives"
        ).fetchall()
    )
    return referenced


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="delete eligible orphan objects (default: report only)")
    parser.add_argument("--grace-hours", type=float, default=24.0,
                        help="ignore objects newer than this many hours (default: 24)")
    args = parser.parse_args()
    if args.grace_hours < 1:
        parser.error("--grace-hours must be at least 1 hour")
    required = ("DATABASE_URL", "R2_ENDPOINT_URL", "R2_ACCESS_KEY_ID",
                "R2_SECRET_ACCESS_KEY", "R2_BUCKET_NAME")
    missing = [name for name in required if not os.getenv(name, "").strip()]
    if missing:
        parser.error("Missing required environment variables: " + ", ".join(missing))

    bucket = os.environ["R2_BUCKET_NAME"].strip()
    s3 = boto3.client(
        "s3", endpoint_url=os.environ["R2_ENDPOINT_URL"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name=os.getenv("R2_REGION", "auto"),
    )

    # A missing manifest table must never be interpreted as an empty allowlist.
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        referenced = load_referenced_object_keys(conn)

    result = reconcile_objects(
        s3, bucket=bucket, referenced=referenced,
        grace_hours=args.grace_hours, apply=args.apply,
    )
    print(json.dumps({
        "status": "complete",
        "mode": "apply" if args.apply else "dry_run",
        "bucket": bucket,
        "prefix": PREFIX,
        "grace_hours": args.grace_hours,
        **result,
        "source_rows_deleted": 0,
        "manifest_rows_changed": 0,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
