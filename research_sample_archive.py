"""Verified, chunked gzip JSONL archive for supervised research samples."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import uuid
from typing import Any, Iterable

DEFAULT_CHUNK_SIZE = 5000

class ArchiveUploadError(RuntimeError):
    """Upload failure carrying object keys that cleanup could not remove."""

    def __init__(self, message: str, orphan_object_keys: Iterable[str] = ()):
        super().__init__(message)
        self.orphan_object_keys = list(dict.fromkeys(str(key) for key in orphan_object_keys))


_REQUIRED_ENV = ("R2_ENDPOINT_URL", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET_NAME")


def archive_writes_enabled() -> bool:
    """Return true only when R2 writes are explicitly enabled and fully configured.

    Credentials alone must never switch research persistence away from PostgreSQL.
    Set RESEARCH_SAMPLE_R2_ARCHIVE_ENABLED=true to opt in after verification.
    """
    enabled = os.getenv("RESEARCH_SAMPLE_R2_ARCHIVE_ENABLED", "false").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return False
    return archive_configured()


def archive_configured() -> bool:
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
    return boto3.client("s3", endpoint_url=os.environ["R2_ENDPOINT_URL"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name=os.getenv("R2_REGION", "auto"))


def _delete_object_quietly(s3, bucket: str, key: str) -> bool:
    """Best-effort cleanup; return False when the object may remain orphaned."""
    try:
        s3.delete_object(Bucket=bucket, Key=key)
        return True
    except Exception:
        # Cleanup failure must not hide the original archive failure.
        return False


def delete_archive_objects(object_keys: Iterable[str], *, client=None) -> list[str]:
    """Best-effort removal; return keys that may remain orphaned after failure."""
    if client is None and not archive_configured():
        raise RuntimeError("R2 archive is not configured.")
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    if not bucket and client is None:
        raise RuntimeError("R2_BUCKET_NAME is required.")
    s3 = _s3_client(client)
    failed = []
    for key in dict.fromkeys(str(key) for key in object_keys):
        if not _delete_object_quietly(s3, bucket, key):
            failed.append(key)
    return failed


def _normalise_sample(sample: dict[str, Any], index: int) -> dict[str, Any]:
    return {
        "sample_index": int(sample.get("sample_index", index)),
        "symbol": str(sample["symbol"]), "strategy": str(sample["strategy"]),
        "regime": str(sample["regime"]), "direction": str(sample["direction"]),
        "entry_timestamp": int(sample["entry_timestamp"]),
        "label_end_timestamp": int(sample["label_end_timestamp"]),
        "independence_group": str(sample["independence_group"]),
        "features": sample["features"], "target": int(sample["target"]),
        "net_pips": float(sample["net_pips"]), "net_r": float(sample["net_r"]),
        "cluster_sample_weight": float(sample["cluster_sample_weight"]),
    }


def _encode_rows(job_id: str, samples: list[dict[str, Any]], *, chunk_index: int = 0,
                 start_offset: int = 0) -> dict[str, Any]:
    if not isinstance(job_id, str) or not job_id.strip():
        raise ValueError("job_id is required.")
    samples = sorted(samples, key=lambda row: (
        int(row.get("entry_timestamp", 0)), str(row.get("symbol", "")),
        str(row.get("direction", "")), str(row.get("strategy", "")),
        int(row.get("sample_index", 0)),
    ))
    records = [_normalise_sample(sample, start_offset + i) for i, sample in enumerate(samples)]
    raw = b"".join((json.dumps(row, separators=(",", ":"), sort_keys=True, allow_nan=False) + "\n").encode()
                   for row in records)
    compressed = gzip.compress(raw, compresslevel=6, mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()
    key = f"research-supervised-samples/{job_id}/chunk-{chunk_index:06d}-{digest}.jsonl.gz"
    return {"job_id": job_id, "chunk_index": chunk_index, "start_offset": start_offset,
        "object_key": key, "row_count": len(records), "uncompressed_bytes": len(raw),
        "compressed_bytes": len(compressed), "sha256": digest, "body": compressed}


def build_archive_payload(job_id: str, samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Legacy single-object builder retained for backwards compatibility."""
    payload = _encode_rows(job_id, samples)
    payload["object_key"] = f"research-supervised-samples/{job_id}/{payload['sha256']}.jsonl.gz"
    return payload


def _upload_payload(payload: dict[str, Any], *, client=None) -> dict[str, Any]:
    if client is None and not archive_configured():
        raise RuntimeError("R2 archive is not configured.")
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    if not bucket and client is None:
        raise RuntimeError("R2_BUCKET_NAME is required.")
    s3 = _s3_client(client)
    # Never reuse a prior upload's object key. A retry gets a fresh immutable
    # key so an orphan reconciler cannot mistake a newly written object for an
    # old unreferenced object that it observed before the upload began.
    upload_payload = dict(payload)
    upload_payload["object_key"] = (
        f'{payload["object_key"]}.upload-{uuid.uuid4().hex}'
    )
    try:
        s3.put_object(Bucket=bucket, Key=upload_payload["object_key"], Body=upload_payload["body"],
            ContentType="application/x-ndjson", ContentEncoding="gzip",
            Metadata={"sha256": upload_payload["sha256"], "row-count": str(upload_payload["row_count"])})
        stored = s3.get_object(Bucket=bucket, Key=upload_payload["object_key"])["Body"].read()
        if hashlib.sha256(stored).hexdigest() != upload_payload["sha256"]:
            raise RuntimeError("R2 archive read-back checksum did not match the uploaded payload.")
        rows = _decode_payload(stored, upload_payload)
        if len(rows) != upload_payload["row_count"]:
            raise RuntimeError("R2 archive read-back row count did not match the uploaded payload.")
    except Exception as exc:
        orphaned = []
        if not _delete_object_quietly(s3, bucket, upload_payload["object_key"]):
            orphaned.append(upload_payload["object_key"])
        raise ArchiveUploadError(str(exc), orphaned) from exc
    return {key: value for key, value in upload_payload.items() if key != "body"}


def _decode_payload(compressed: bytes, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    if hashlib.sha256(compressed).hexdigest() != manifest["sha256"]:
        raise RuntimeError("R2 archive checksum verification failed.")
    try:
        rows = [json.loads(line) for line in gzip.decompress(compressed).splitlines() if line]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("R2 archive could not be decoded.") from exc
    if len(rows) != int(manifest["row_count"]):
        raise RuntimeError("R2 archive row count does not match its manifest.")
    return rows


def upload_samples(job_id: str, samples: list[dict[str, Any]], *, client=None) -> dict[str, Any]:
    return _upload_payload(build_archive_payload(job_id, samples), client=client)


def upload_sample_chunks(job_id: str, samples: list[dict[str, Any]], *, client=None,
                         chunk_size: int = DEFAULT_CHUNK_SIZE, start_chunk_index: int = 0,
                         start_offset: int = 0) -> list[dict[str, Any]]:
    """Upload bounded chunks and verify every object before returning its manifest."""
    if chunk_size < 1:
        raise ValueError("chunk_size must be positive.")
    samples = sorted(samples, key=lambda row: (
        int(row["entry_timestamp"]), str(row["symbol"]), str(row["direction"]),
        str(row["strategy"]), int(row.get("sample_index", 0)),
    ))
    manifests = []
    s3 = _s3_client(client)
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    try:
        for local_index, start in enumerate(range(0, len(samples), chunk_size)):
            chunk_index = start_chunk_index + local_index
            payload = _encode_rows(job_id, samples[start:start + chunk_size],
                                   chunk_index=chunk_index, start_offset=start_offset + start)
            manifests.append(_upload_payload(payload, client=s3))
        return manifests
    except Exception as exc:
        # Remove earlier verified chunks from this call: no manifest was returned
        # to the caller, so these objects are unreferenced and safe to clean up.
        orphaned = list(getattr(exc, "orphan_object_keys", []))
        for manifest in manifests:
            key = manifest["object_key"]
            if not _delete_object_quietly(s3, bucket, key):
                orphaned.append(key)
        raise ArchiveUploadError(str(exc), orphaned) from exc


def load_samples(manifest: dict[str, Any], *, client=None) -> list[dict[str, Any]]:
    """Load a legacy one-object manifest."""
    if client is None and not archive_configured():
        raise RuntimeError("R2 archive is not configured.")
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    if not bucket and client is None:
        raise RuntimeError("R2_BUCKET_NAME is required.")
    response = _s3_client(client).get_object(Bucket=bucket, Key=manifest["object_key"])
    return _decode_payload(response["Body"].read(), manifest)


def load_sample_page(chunks: list[dict[str, Any]], *, offset: int, limit: int,
                     client=None) -> list[dict[str, Any]]:
    """Fetch only chunk objects intersecting [offset, offset+limit)."""
    if offset < 0 or limit < 1:
        raise ValueError("offset must be non-negative and limit positive.")
    end = offset + limit
    ordered = sorted(chunks, key=lambda c: int(c["start_offset"]))
    expected_manifest_offset = 0
    for chunk in ordered:
        start_offset = int(chunk["start_offset"])
        row_count = int(chunk["row_count"])
        if row_count < 1 or start_offset != expected_manifest_offset:
            raise RuntimeError("Research archive chunk manifest has an overlap, gap, or invalid row count.")
        expected_manifest_offset += row_count
    selected = [c for c in ordered
        if int(c["start_offset"]) < end
        and int(c["start_offset"]) + int(c["row_count"]) > offset]
    expected = offset
    page: list[dict[str, Any]] = []
    if client is None and not archive_configured():
        raise RuntimeError("R2 archive is not configured.")
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    if not bucket and client is None:
        raise RuntimeError("R2_BUCKET_NAME is required.")
    s3 = _s3_client(client)
    for manifest in selected:
        start = int(manifest["start_offset"])
        if start > expected:
            raise RuntimeError("Research archive chunk manifest has a gap.")
        response = s3.get_object(Bucket=bucket, Key=manifest["object_key"])
        rows = _decode_payload(response["Body"].read(), manifest)
        lo = max(0, offset - start)
        hi = min(len(rows), end - start)
        if hi > lo:
            page.extend(rows[lo:hi])
            expected = start + hi
    if len(page) != max(0, min(limit, sum(int(c["row_count"]) for c in chunks) - offset)):
        if offset < sum(int(c["row_count"]) for c in chunks):
            raise RuntimeError("Research archive page is incomplete.")
    return page
