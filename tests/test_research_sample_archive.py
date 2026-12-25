import io

import pytest

from research_sample_archive import (
    build_archive_payload,
    load_samples,
    upload_samples,
)


class _Body:
    def __init__(self, value):
        self._value = value

    def read(self):
        return self._value


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        self.objects[(Bucket, Key)] = bytes(Body)

    def get_object(self, *, Bucket, Key):
        return {"Body": _Body(self.objects[(Bucket, Key)])}


def _sample(index, timestamp):
    return {
        "sample_index": index,
        "symbol": "EURUSD",
        "strategy": "test_strategy",
        "regime": "trend",
        "direction": "BUY",
        "entry_timestamp": timestamp,
        "label_end_timestamp": timestamp + 900,
        "independence_group": f"group-{index}",
        "features": {"ema_slope": 0.12, "rsi": 54.0},
        "target": 1,
        "net_pips": 4.2,
        "net_r": 0.8,
        "cluster_sample_weight": 1.0,
    }


def test_payload_is_deterministic_and_sorted():
    first = build_archive_payload("job-1", [_sample(2, 200), _sample(1, 100)])
    second = build_archive_payload("job-1", [_sample(1, 100), _sample(2, 200)])
    assert first["sha256"] == second["sha256"]
    assert first["object_key"] == second["object_key"]
    assert first["row_count"] == 2


def test_upload_readback_and_load_preserve_sample_fields(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    manifest = upload_samples("job-2", [_sample(2, 200), _sample(1, 100)], client=client)
    rows = load_samples(manifest, client=client)
    assert [row["sample_index"] for row in rows] == [1, 2]
    assert rows[0]["features"] == {"ema_slope": 0.12, "rsi": 54.0}
    assert manifest["row_count"] == 2
    assert manifest["compressed_bytes"] > 0


def test_load_rejects_corrupt_archive(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    manifest = upload_samples("job-3", [_sample(1, 100)], client=client)
    client.objects[("forex-research", manifest["object_key"])] = b"corrupt"
    with pytest.raises(RuntimeError, match="checksum"):
        load_samples(manifest, client=client)


def test_non_finite_feature_values_are_rejected():
    sample = _sample(1, 100)
    sample["features"] = {"bad": float("nan")}
    with pytest.raises(ValueError):
        build_archive_payload("job-4", [sample])
