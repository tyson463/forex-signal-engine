
import pytest

from research_sample_archive import (
    build_archive_payload,
    delete_archive_objects,
    load_samples,
    upload_samples,
    upload_sample_chunks,
    load_sample_page,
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


def test_retries_use_distinct_object_keys_to_protect_reconciliation(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    samples = [_sample(1, 100)]

    first = upload_samples("job-retry", samples, client=client)
    second = upload_samples("job-retry", samples, client=client)

    assert first["sha256"] == second["sha256"]
    assert first["object_key"] != second["object_key"]
    assert ("forex-research", first["object_key"]) in client.objects
    assert ("forex-research", second["object_key"]) in client.objects
    assert load_samples(first, client=client) == load_samples(second, client=client)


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



def test_chunked_page_fetches_across_chunk_boundary(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    samples = [_sample(i, i * 100) for i in range(1, 6)]
    chunks = upload_sample_chunks("job-chunked", samples, client=client, chunk_size=2)
    assert [c["start_offset"] for c in chunks] == [0, 2, 4]
    assert [c["row_count"] for c in chunks] == [2, 2, 1]
    page = load_sample_page(chunks, offset=1, limit=3, client=client)
    assert [row["sample_index"] for row in page] == [2, 3, 4]


def test_chunked_page_does_not_fetch_unrelated_objects(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    class CountingS3(FakeS3):
        def __init__(self):
            super().__init__()
            self.reads = []
        def get_object(self, *, Bucket, Key):
            self.reads.append(Key)
            return super().get_object(Bucket=Bucket, Key=Key)
    client = CountingS3()
    chunks = upload_sample_chunks("job-selective", [_sample(i, i) for i in range(6)],
                                  client=client, chunk_size=2)
    client.reads.clear()
    page = load_sample_page(chunks, offset=2, limit=2, client=client)
    assert [row["sample_index"] for row in page] == [2, 3]
    assert client.reads == [chunks[1]["object_key"]]


def test_chunked_page_rejects_missing_or_corrupt_chunk(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    chunks = upload_sample_chunks("job-corrupt", [_sample(i, i) for i in range(4)],
                                  client=client, chunk_size=2)
    client.objects[("forex-research", chunks[1]["object_key"])] = b"corrupt"
    with pytest.raises(RuntimeError, match="checksum"):
        load_sample_page(chunks, offset=2, limit=1, client=client)


def test_chunked_upload_preserves_streamed_global_offsets(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    chunks = upload_sample_chunks("job-offset", [_sample(3, 3), _sample(4, 4)],
        client=client, chunk_size=2, start_chunk_index=7, start_offset=14000)
    assert chunks[0]["chunk_index"] == 7
    assert chunks[0]["start_offset"] == 14000



def test_chunked_page_rejects_manifest_gap_before_fetch(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    chunks = upload_sample_chunks("job-gap", [_sample(i, i) for i in range(4)],
                                  client=client, chunk_size=2)
    chunks[1]["start_offset"] = 3
    with pytest.raises(RuntimeError, match="overlap, gap"):
        load_sample_page(chunks, offset=0, limit=2, client=client)


def test_chunked_page_rejects_overlapping_manifest_before_fetch(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")
    client = FakeS3()
    chunks = upload_sample_chunks("job-overlap", [_sample(i, i) for i in range(4)],
                                  client=client, chunk_size=2)
    chunks[1]["start_offset"] = 1
    with pytest.raises(RuntimeError, match="overlap, gap"):
        load_sample_page(chunks, offset=0, limit=2, client=client)



def test_archive_writes_require_explicit_opt_in(monkeypatch):
    from research_sample_archive import archive_writes_enabled

    monkeypatch.setenv("R2_ENDPOINT_URL", "https://s3.example.invalid")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("R2_BUCKET_NAME", "research")

    monkeypatch.delenv("RESEARCH_SAMPLE_R2_ARCHIVE_ENABLED", raising=False)
    assert archive_writes_enabled() is False

    monkeypatch.setenv("RESEARCH_SAMPLE_R2_ARCHIVE_ENABLED", "false")
    assert archive_writes_enabled() is False

    monkeypatch.setenv("RESEARCH_SAMPLE_R2_ARCHIVE_ENABLED", "true")
    assert archive_writes_enabled() is True


def test_archive_opt_in_requires_complete_credentials(monkeypatch):
    from research_sample_archive import archive_writes_enabled

    monkeypatch.setenv("RESEARCH_SAMPLE_R2_ARCHIVE_ENABLED", "true")
    monkeypatch.setenv("R2_ENDPOINT_URL", "https://s3.example.invalid")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "secret")
    monkeypatch.delenv("R2_BUCKET_NAME", raising=False)
    with pytest.raises(RuntimeError, match="configuration is incomplete"):
        archive_writes_enabled()



def test_chunk_upload_failure_cleans_unreferenced_objects(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")

    class FailingSecondReadback(FakeS3):
        def __init__(self):
            super().__init__()
            self.puts = 0
            self.deleted = []
        def put_object(self, **kwargs):
            self.puts += 1
            super().put_object(**kwargs)
        def get_object(self, **kwargs):
            if self.puts == 2:
                raise RuntimeError("simulated read-back outage")
            return super().get_object(**kwargs)
        def delete_object(self, *, Bucket, Key):
            self.deleted.append(Key)
            self.objects.pop((Bucket, Key), None)

    client = FailingSecondReadback()
    with pytest.raises(RuntimeError, match="simulated read-back outage"):
        upload_sample_chunks(
            "job-cleanup", [_sample(i, i) for i in range(1, 5)],
            client=client, chunk_size=2,
        )
    assert client.objects == {}
    assert len(client.deleted) == 2



def test_delete_archive_objects_attempts_all_keys_even_when_one_delete_fails(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")

    class PartiallyFailingDelete(FakeS3):
        def __init__(self):
            super().__init__()
            self.attempted = []
        def delete_object(self, *, Bucket, Key):
            self.attempted.append(Key)
            if Key == "bad-key":
                raise RuntimeError("simulated delete failure")
            self.objects.pop((Bucket, Key), None)

    client = PartiallyFailingDelete()
    client.objects[("forex-research", "bad-key")] = b"x"
    client.objects[("forex-research", "good-key")] = b"y"
    delete_archive_objects(["bad-key", "good-key", "good-key"], client=client)
    assert client.attempted == ["bad-key", "good-key"]
    assert ("forex-research", "good-key") not in client.objects
    assert ("forex-research", "bad-key") in client.objects
    assert delete_archive_objects(["bad-key", "good-key"], client=client) == ["bad-key"]


def test_chunk_upload_reports_objects_when_cleanup_also_fails(monkeypatch):
    monkeypatch.setenv("R2_BUCKET_NAME", "forex-research")

    class FailingReadbackAndDelete(FakeS3):
        def __init__(self):
            super().__init__()
            self.puts = 0
        def put_object(self, **kwargs):
            self.puts += 1
            super().put_object(**kwargs)
        def get_object(self, **kwargs):
            if self.puts == 2:
                raise RuntimeError("simulated read-back outage")
            return super().get_object(**kwargs)
        def delete_object(self, *, Bucket, Key):
            raise RuntimeError("simulated delete outage")

    client = FailingReadbackAndDelete()
    with pytest.raises(RuntimeError, match="simulated read-back outage") as caught:
        upload_sample_chunks(
            "job-orphan-report", [_sample(i, i) for i in range(1, 5)],
            client=client, chunk_size=2,
        )

    orphan_keys = caught.value.orphan_object_keys
    assert len(orphan_keys) == 2
    assert len(set(orphan_keys)) == 2
    assert all(key.startswith("research-supervised-samples/job-orphan-report/") for key in orphan_keys)



def test_backfill_cleanup_requires_confirmed_database_rollback(monkeypatch):
    from scripts import archive_research_samples_to_r2 as backfill

    deleted = []
    monkeypatch.setattr(backfill, "delete_archive_objects",
                        lambda keys: deleted.extend(keys) or [])

    class RollbackSucceeds:
        def rollback(self):
            pass

    class RollbackFails:
        def rollback(self):
            raise RuntimeError("connection lost during rollback")

    keys = ["uploaded-a", "uploaded-b"]
    assert backfill._rollback_and_cleanup_uploaded_objects(
        RollbackSucceeds(), keys
    ) == []
    assert deleted == keys

    deleted.clear()
    assert backfill._rollback_and_cleanup_uploaded_objects(
        RollbackFails(), keys
    ) == keys
    assert deleted == []
