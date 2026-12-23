import app


class _Cursor:
    def __init__(self, row=None, rowcount=1):
        self._row = row
        self.rowcount = rowcount

    def fetchone(self):
        return self._row


class _Connection:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        response = self.responses.pop(0) if self.responses else ("owner",)
        return _Cursor(response)


def test_market_data_lease_acquire_uses_atomic_expiring_upsert(monkeypatch):
    connection = _Connection(responses=[("worker-a",)])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._acquire_market_data_lease("worker-a", wait_seconds=0) is True
    sql, params = connection.calls[0]
    assert "INSERT INTO market_data_scan_leases" in sql
    assert "ON CONFLICT (lock_key) DO UPDATE" in sql
    assert "WHERE market_data_scan_leases.lease_until <= NOW()" in sql
    assert "RETURNING owner_id" in sql
    assert params[0] == app.MARKET_DATA_SCAN_LOCK_KEY
    assert params[1] == "worker-a"


def test_market_data_lease_acquire_returns_false_when_another_worker_owns_it(monkeypatch):
    connection = _Connection(responses=[None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._acquire_market_data_lease("worker-b", wait_seconds=0) is False


def test_market_data_lease_renew_and_release_are_owner_scoped(monkeypatch):
    connection = _Connection(responses=[("worker-a",), None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._renew_market_data_lease("worker-a") is True
    assert app._renew_market_data_lease("worker-b") is False
    app._release_market_data_lease("worker-a")

    assert "owner_id=%s" in connection.calls[0][0]
    assert "owner_id=%s" in connection.calls[1][0]
    assert "DELETE FROM market_data_scan_leases" in connection.calls[2][0]



def test_m1_lease_acquisition_yields_atomically_when_research_is_queued(monkeypatch):
    connection = _Connection(responses=[None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._acquire_market_data_lease(
        "m1-worker", wait_seconds=0, yield_to_research=True
    ) is False
    sql, params = connection.calls[0]
    assert "INSERT INTO market_data_scan_leases" in sql
    assert "SELECT %s, %s" in sql
    assert "NOT EXISTS" in sql
    assert "research_tournament_jobs" in sql
    assert "status IN ('queued','starting')" in sql
    assert params[0] == app.MARKET_DATA_SCAN_LOCK_KEY


def test_market_data_lease_assertion_yields_when_research_is_queued(monkeypatch):
    connection = _Connection(responses=[(True,)])
    monkeypatch.setattr(app, "_connect", lambda: connection)
    lost_event = app.threading.Event()

    try:
        app._assert_market_data_lease(lost_event, "m1_scanner")
    except RuntimeError as exc:
        assert str(exc) == "m1_scanner_market_data_lease_lost"
    else:
        raise AssertionError("M1 worker must yield at a safe checkpoint")
    assert lost_event.is_set()
    assert "research_tournament_jobs" in connection.calls[0][0]
    assert "status IN ('queued','starting')" in connection.calls[0][0]



def test_research_job_claim_is_atomic_and_uses_starting_state(monkeypatch):
    connection = _Connection(responses=[("job-1", "M15", 8, 1)])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._claim_next_research_job() == ("job-1", "M15", 8, 1)
    sql, _params = connection.calls[0]
    assert "LIMIT 1" in sql
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert sql.index("LIMIT 1") < sql.index("FOR UPDATE SKIP LOCKED")
    assert "NOT EXISTS" in sql
    assert "active.status IN ('starting','running')" in sql
    assert "SET status='starting', attempts=attempts+1" in sql
    assert "RETURNING job.job_id, job.timeframe, job.pages, job.attempts" in sql


def test_research_queue_recovers_interrupted_jobs_with_bounded_attempts(monkeypatch):
    connection = _Connection(responses=[None, None, None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    app._recover_research_queue_jobs()

    assert len(connection.calls) == 3
    first_sql, _ = connection.calls[0]
    superseded_sql, _ = connection.calls[1]
    retry_sql, _ = connection.calls[2]
    assert "status IN ('starting','running')" in first_sql
    assert "attempts < 3" in first_sql
    assert "superseded_by_newer_job" in superseded_sql
    assert "newer.status IN ('queued','starting','running','completed')" in superseded_sql
    assert "interrupted.error_code='worker_interrupted'" in retry_sql
    assert "attempts < 3" in retry_sql
    assert "NOT EXISTS" in retry_sql
