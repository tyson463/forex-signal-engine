import app
from app import (
    _persist_research_supervised_samples,
    _rollback_and_cleanup_research_archive,
)


class FakeCursor:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def executemany(self, sql, rows):
        self.calls.append((sql, list(rows)))


class FakeConnection:
    def __init__(self):
        self.created_cursors = []
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))

    def cursor(self):
        cursor = FakeCursor()
        self.created_cursors.append(cursor)
        return cursor


def sample():
    return {
        "symbol": "EURUSD",
        "strategy": "trend_following",
        "regime": "TREND",
        "direction": "BUY",
        "entry_timestamp": 1766420100,
        "label_end_timestamp": 1766421000,
        "independence_group": "EURUSD-1766420100",
        "features": {"atr_ratio": 1.2, "directional_efficiency": 0.7},
        "target": 1,
        "net_pips": 8.5,
        "net_r": 0.85,
        "cluster_sample_weight": 1.0,
    }


def test_research_supervised_rows_are_bulk_inserted_through_cursor():
    conn = FakeConnection()

    inserted = _persist_research_supervised_samples(conn, "job-123", [sample()])

    assert inserted == 1
    assert len(conn.created_cursors) == 1
    sql, rows = conn.created_cursors[0].calls[0]
    assert "INSERT INTO research_supervised_samples" in sql
    assert len(rows) == 1
    assert rows[0][0:6] == (
        "job-123", 0, "EURUSD", "trend_following", "TREND", "BUY"
    )
    assert rows[0][9] == '{"atr_ratio": 1.2, "directional_efficiency": 0.7}'


def test_empty_research_dataset_does_not_open_cursor():
    conn = FakeConnection()

    assert _persist_research_supervised_samples(conn, "job-empty", []) == 0
    assert conn.created_cursors == []



def test_archive_persistence_returns_uploaded_keys_for_transaction_cleanup(monkeypatch):
    conn = FakeConnection()
    uploaded = [{
        "object_key": "research/job/chunk-0.upload-a",
        "chunk_index": 0,
        "start_offset": 0,
        "row_count": 1,
        "uncompressed_bytes": 128,
        "compressed_bytes": 96,
        "sha256": "a" * 64,
    }]
    monkeypatch.setattr(app, "archive_writes_enabled", lambda: True)
    monkeypatch.setattr(
        app, "upload_research_sample_chunks",
        lambda job_id, rows: uploaded,
    )
    keys = []

    inserted = _persist_research_supervised_samples(
        conn, "job-archive", [sample()], uploaded_object_keys=keys,
    )

    assert inserted == 1
    assert keys == [uploaded[0]["object_key"]]
    assert any("INSERT INTO research_supervised_sample_archive_chunks" in call[0]
               for call in conn.calls)


class RollbackConnection:
    def __init__(self, fail=False):
        self.fail = fail
        self.events = []

    def rollback(self):
        self.events.append("rollback")
        if self.fail:
            raise RuntimeError("rollback outcome uncertain")


def test_archive_cleanup_happens_only_after_confirmed_rollback(monkeypatch):
    conn = RollbackConnection()
    deleted = []
    monkeypatch.setattr(app, "delete_archive_objects", lambda keys: deleted.extend(keys) or [])

    assert _rollback_and_cleanup_research_archive(conn, ["key-a", "key-b"]) is True
    assert conn.events == ["rollback"]
    assert deleted == ["key-a", "key-b"]


def test_archive_objects_are_left_for_reconciliation_when_rollback_uncertain(monkeypatch):
    conn = RollbackConnection(fail=True)
    deleted = []
    monkeypatch.setattr(app, "delete_archive_objects", lambda keys: deleted.extend(keys) or [])

    assert _rollback_and_cleanup_research_archive(conn, ["key-a"]) is False
    assert conn.events == ["rollback"]
    assert deleted == []
