"""Durable, compressed Cloudflare R2 archive for supervised research samples.

The PostgreSQL table remains the fallback and historical source until each archive
has been uploaded and read-back verified. No source rows are deleted by this module.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
from typing import Any

_REQUIRED_ENV = (
    "R2_ENDPOINT_URL",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "R2_BUCKET_NAME",
)


def archive_configured() -> bool:
    """Return whether R2 is fully configured; reject partial configuration."""
    present = [bool(os.getenv(name, "").strip()) for name in _REQUIRED_ENV]
    if any(present) and not all(present):
        missing = [name for name, ok in zip(_REQUIRED_ENV, present) if not ok]
        raise RuntimeError("R2 archive configuration is incomplete; missing: " + ", ".join(missing))
    return all(present)


def _s3_client(client=None):
    if client is not None:
        return client
    if not archive_configured():
        raise RuntimeError("R2 archive is not configured.")
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError("Install boto3 to use the R2 research archive.") from exc
    return boto3.client(
        "s3",
        endpoint_url=os.environ["R2_ENDPOINT_URL"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name=os.getenv("R2_REGION", "auto"),
    )


def _normalise_sample(sample: dict[str, Any], index: int) -> dict[str, Any]:
    """Keep the exact API sample fields while making JSON serialization strict."""
    return {
        "sample_index": int(sample.get("sample_index", index)),
        "symbol": str(sample["symbol"]),
        "strategy": str(sample["strategy"]),
        "regime": str(sample["regime"]),
        "direction": str(sample["direction"]),
        "entry_timestamp": int(sample["entry_timestamp"]),
        "label_end_timestamp": int(sample["label_end_timestamp"]),
        "independence_group": str(sample["independence_group"]),
        "features": sample["features"],
        "target": int(sample["target"]),
        "net_pips": float(sample["net_pips"]),
        "net_r": float(sample["net_r"]),
        "cluster_sample_weight": float(sample["cluster_sample_weight"]),
    }


def build_archive_payload(job_id: str, samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Build deterministic gzip JSONL bytes and a content-addressed object key."""
    if not isinstance(job_id, str) or not job_id.strip():
        raise ValueError("job_id is required.")
    records = [_normalise_sample(sample, index) for index, sample in enumerate(samples)]
    records.sort(key=lambda row: (
        row["entry_timestamp"], row["symbol"], row["direction"],
        row["strategy"], row["sample_index"],
    ))
    raw = b"".join(
        (json.dumps(row, separators=(",", ":"), sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        for row in records
    )
    compressed = gzip.compress(raw, compresslevel=6, mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()
    return {
        "job_id": job_id,
        "object_key": f"research-supervised-samples/{job_id}/{digest}.jsonl.gz",
        "row_count": len(records),
        "uncompressed_bytes": len(raw),
        "compressed_bytes": len(compressed),
        "sha256": digest,
        "body": compressed,
    }


def upload_samples(job_id: str, samples: list[dict[str, Any]], *, client=None) -> dict[str, Any]:
    """Upload one job archive and verify it by reading the exact object back."""
    if not archive_configured() and client is None:
        raise RuntimeError("R2 archive is not configured.")
    payload = build_archive_payload(job_id, samples)
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    if not bucket and client is None:
        raise RuntimeError("R2_BUCKET_NAME is required.")
    s3 = _s3_client(client)
    s3.put_object(
        Bucket=bucket,
        Key=payload["object_key"],
        Body=payload["body"],
        ContentType="application/x-ndjson",
        ContentEncoding="gzip",
        Metadata={
            "sha256": payload["sha256"],
            "row-count": str(payload["row_count"]),
        },
    )
    response = s3.get_object(Bucket=bucket, Key=payload["object_key"])
    stored = response["Body"].read()
    actual = hashlib.sha256(stored).hexdigest()
    if actual != payload["sha256"]:
        raise RuntimeError("R2 archive read-back checksum did not match the uploaded payload.")
    decoded = gzip.decompress(stored)
    if len([line for line in decoded.splitlines() if line]) != payload["row_count"]:
        raise RuntimeError("R2 archive read-back row count did not match the uploaded payload.")
    return {key: value for key, value in payload.items() if key != "body"}


def load_samples(manifest: dict[str, Any], *, client=None) -> list[dict[str, Any]]:
    """Read, checksum-verify and decode an archive manifest into ordered API records."""
    if not archive_configured() and client is None:
        raise RuntimeError("R2 archive is not configured.")
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    if not bucket and client is None:
        raise RuntimeError("R2_BUCKET_NAME is required.")
    s3 = _s3_client(client)
    response = s3.get_object(Bucket=bucket, Key=manifest["object_key"])
    compressed = response["Body"].read()
    digest = hashlib.sha256(compressed).hexdigest()
    if digest != manifest["sha256"]:
        raise RuntimeError("R2 archive checksum verification failed.")
    try:
        raw = gzip.decompress(compressed)
        rows = [json.loads(line) for line in raw.splitlines() if line]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("R2 archive could not be decoded.") from exc
    if len(rows) != int(manifest["row_count"]):
        raise RuntimeError("R2 archive row count does not match its manifest.")
    return rows
