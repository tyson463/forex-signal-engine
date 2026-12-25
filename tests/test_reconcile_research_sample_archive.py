from datetime import datetime, timedelta, timezone

import pytest

from scripts.reconcile_research_sample_archive import reconcile_objects, PREFIX


class FakePaginator:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def paginate(self, **kwargs):
        self.calls.append(kwargs)
        return iter(self.pages)


class FakeS3:
    def __init__(self, pages):
        self.paginator = FakePaginator(pages)
        self.deleted = []

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return self.paginator

    def delete_object(self, *, Bucket, Key):
        self.deleted.append((Bucket, Key))


def test_reconcile_dry_run_only_reports_old_unreferenced_objects():
    old = datetime.now(timezone.utc) - timedelta(days=3)
    recent = datetime.now(timezone.utc) - timedelta(hours=1)
    s3 = FakeS3([{"Contents": [
        {"Key": PREFIX + "job-a/old.gz", "LastModified": old, "Size": 100},
        {"Key": PREFIX + "job-a/referenced.gz", "LastModified": old, "Size": 200},
        {"Key": PREFIX + "job-b/recent.gz", "LastModified": recent, "Size": 300},
    ]}])

    result = reconcile_objects(
        s3, bucket="archive", referenced={PREFIX + "job-a/referenced.gz"},
        grace_hours=24, apply=False,
    )

    assert result["objects_scanned"] == 3
    assert result["orphan_candidates"] == 1
    assert result["candidate_bytes"] == 100
    assert result["deleted"] == 0
    assert s3.deleted == []
    assert s3.paginator.calls == [{"Bucket": "archive", "Prefix": PREFIX}]


def test_reconcile_apply_deletes_only_old_unreferenced_objects():
    old = datetime.now(timezone.utc) - timedelta(days=2)
    s3 = FakeS3([{"Contents": [
        {"Key": PREFIX + "orphan.gz", "LastModified": old, "Size": 42},
    ]}])

    result = reconcile_objects(
        s3, bucket="archive", referenced=set(), grace_hours=24, apply=True,
    )

    assert result["deleted"] == 1
    assert s3.deleted == [("archive", PREFIX + "orphan.gz")]


def test_reconcile_rejects_short_grace_period():
    s3 = FakeS3([])

    with pytest.raises(ValueError, match="at least 1 hour"):
        reconcile_objects(s3, bucket="archive", referenced=set(),
                          grace_hours=0.5, apply=True)


class FakeManifestConnection:
    def __init__(self, *, tables, chunk_keys=(), legacy_keys=()):
        self.tables = tables
        self.chunk_keys = chunk_keys
        self.legacy_keys = legacy_keys
        self.queries = []

    def execute(self, query):
        self.queries.append(" ".join(query.split()))
        if "to_regclass" in query:
            return FakeQueryResult([self.tables])
        if "research_supervised_sample_archive_chunks" in query:
            return FakeQueryResult([(key,) for key in self.chunk_keys])
        if "research_supervised_sample_archives" in query:
            return FakeQueryResult([(key,) for key in self.legacy_keys])
        raise AssertionError(f"Unexpected query: {query}")


class FakeQueryResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def test_manifest_allowlist_includes_chunk_and_legacy_archive_objects():
    from scripts.reconcile_research_sample_archive import load_referenced_object_keys

    chunk_key = PREFIX + "job-a/chunk.gz"
    legacy_key = PREFIX + "job-b/legacy.gz"
    conn = FakeManifestConnection(
        tables=("research_supervised_sample_archive_chunks",
                "research_supervised_sample_archives"),
        chunk_keys=[chunk_key],
        legacy_keys=[legacy_key],
    )

    assert load_referenced_object_keys(conn) == {chunk_key, legacy_key}
    assert any("research_supervised_sample_archive_chunks" in q for q in conn.queries)
    assert any("research_supervised_sample_archives" in q for q in conn.queries)


@pytest.mark.parametrize("tables", [
    (None, "research_supervised_sample_archives"),
    ("research_supervised_sample_archive_chunks", None),
    (None, None),
])
def test_manifest_allowlist_fails_closed_if_either_table_is_missing(tables):
    from scripts.reconcile_research_sample_archive import load_referenced_object_keys

    conn = FakeManifestConnection(tables=tables)
    with pytest.raises(RuntimeError, match="manifest tables are missing"):
        load_referenced_object_keys(conn)

