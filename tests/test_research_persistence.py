from app import _persist_research_supervised_samples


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
