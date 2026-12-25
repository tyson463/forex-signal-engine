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
