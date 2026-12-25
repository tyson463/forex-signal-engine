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



def test_m1_lease_acquisition_yields_atomically_when_research_is_active(monkeypatch):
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
    assert "status='starting'" in sql
    assert "status='running'" in sql
    assert "status='queued'" not in sql
    assert "research_runtime_control" in sql
    assert "enabled=TRUE" in sql
    assert "market_data_released_at IS NULL" in sql
    assert params[0] == app.MARKET_DATA_SCAN_LOCK_KEY


def test_market_data_lease_assertion_yields_when_research_is_active(monkeypatch):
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
    assert "status='starting'" in connection.calls[0][0]
    assert "status='running'" in connection.calls[0][0]
    assert "status='queued'" not in connection.calls[0][0]
    assert "research_runtime_control" in connection.calls[0][0]
    assert "enabled=TRUE" in connection.calls[0][0]


def test_paused_research_job_does_not_preempt_m1_market_data_lease(monkeypatch):
    connection = _Connection(responses=[(False,)])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._research_tournament_needs_market_data() is False
    sql, _params = connection.calls[0]
    assert "research_runtime_control" in sql
    assert "enabled=TRUE" in sql
    assert "status='starting'" in sql
    assert "status='running'" in sql
    assert "status='queued'" not in sql



def test_research_runtime_switch_defaults_to_enabled_and_ignores_deploy_env(monkeypatch):
    monkeypatch.setenv("PAUSE_NEW_RESEARCH_RUNS", "true")
    monkeypatch.setattr(app, "_research_runs_enabled", lambda: True)
    assert app._research_runs_paused() is False
    monkeypatch.setattr(app, "_research_runs_enabled", lambda: False)
    assert app._research_runs_paused() is True


def test_research_claim_query_checks_durable_runtime_switch(monkeypatch):
    connection = _Connection(responses=[None])
    monkeypatch.setattr(app, "_connect", lambda: connection)
    assert app._claim_next_research_job() is None
    sql, _params = connection.calls[0]
    assert "research_runtime_control" in sql
    assert "control.enabled=TRUE" in sql


def test_research_job_claim_is_atomic_and_uses_starting_state(monkeypatch):
    connection = _Connection(responses=[("job-1", "M15", 8, 1)])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._claim_next_research_job() == ("job-1", "M15", 8, 1)
    sql, _params = connection.calls[0]
    assert "FOR UPDATE SKIP LOCKED" in sql
    assert "research_runtime_control" in sql
    assert "control.enabled=TRUE" in sql
    assert "SET status='starting', attempts=attempts+1" in sql
    assert "market_data_released_at=NULL" in sql
    assert "RETURNING job.job_id, job.timeframe, job.pages, job.attempts" in sql
    assert "ORDER BY job.created_at DESC" in sql
    assert "LIMIT 1" in sql
    assert sql.index("LIMIT 1") < sql.index("FOR UPDATE SKIP LOCKED")


def test_research_queue_recovers_deploy_interrupted_jobs_separately_from_attempts(monkeypatch):
    connection = _Connection(responses=[None, None, None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    app._recover_research_queue_jobs()

    assert len(connection.calls) == 4
    first_sql, _ = connection.calls[0]
    session_recovery_sql, _ = connection.calls[1]
    superseded_sql, _ = connection.calls[2]
    retry_sql, _ = connection.calls[3]
    assert "work_seconds = work_seconds +" in session_recovery_sql
    assert "COALESCE(job.heartbeat_at, session.work_started_at)" in session_recovery_sql
    assert "work_started_at=NULL" in session_recovery_sql
    assert "status IN ('running','starting','resume_queued')" in session_recovery_sql
    assert "status IN ('starting','running')" in first_sql
    assert "interruptions < 3" in first_sql
    assert "attempts < 3" not in first_sql
    assert "superseded_by_newer_job" in superseded_sql
    assert "newer.status IN ('queued','starting','running','completed')" in superseded_sql
    assert "interrupted.error_code='worker_interrupted'" in retry_sql
    assert "interruptions < 3" in retry_sql
    assert "attempts < 3" not in retry_sql
    assert "NOT EXISTS" in retry_sql


def test_research_market_data_lease_wait_can_abort_when_runtime_paused(monkeypatch):
    connection = _Connection(responses=[None])
    monkeypatch.setattr(app, "_connect", lambda: connection)
    try:
        app._acquire_market_data_lease(
            "research-worker", wait_seconds=60, abort_if=lambda: True,
        )
    except app.ResearchPaused:
        pass
    else:
        raise AssertionError("paused research must stop while waiting for the shared lease")
    assert connection.calls == []


def test_m1_request_claim_recovers_only_after_market_data_lease_expires(monkeypatch):
    connection = _Connection(responses=[None, None, None, (17, 1), (17, 2)])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._claim_m1_scan_request() == (17, 2)
    assert len(connection.calls) == 5
    assert "pg_advisory_xact_lock" in connection.calls[0][0]
    stale_sql, _ = connection.calls[2]
    queued_sql, _ = connection.calls[3]
    claim_sql, _ = connection.calls[4]
    assert "started_at < NOW() - INTERVAL '5 minutes'" in stale_sql
    assert "NOT EXISTS" in stale_sql
    assert "market_data_scan_leases" in stale_sql
    assert "FOR UPDATE SKIP LOCKED" in stale_sql
    assert "status='queued'" in queued_sql
    assert "attempts < 5" in queued_sql
    assert "status='running'" in claim_sql


def test_m1_request_retry_is_coalesced_when_another_request_is_pending(monkeypatch):
    connection = _Connection(responses=[None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    app._finish_m1_scan_request(17, error_code="yielded_to_research", retry=True)
    assert "pg_advisory_xact_lock" in connection.calls[0][0]
    sql, params = connection.calls[1]
    assert "retry_coalesced_into_pending_request" in sql
    assert "queued.id <> request.id" in sql
    assert params == ("yielded_to_research", 17)


def test_research_claim_refuses_to_start_while_another_job_is_active(monkeypatch):
    connection = _Connection(responses=[None])
    monkeypatch.setattr(app, "_connect", lambda: connection)

    assert app._claim_next_research_job() is None
    sql, _params = connection.calls[0]
    assert "NOT EXISTS" in sql
    assert "active.status IN ('starting','running')" in sql
    assert "control.enabled=TRUE" in sql


def test_research_session_timer_starts_and_pauses_only_around_lease_ownership(monkeypatch):
    connection = _Connection()
    monkeypatch.setattr(app, "_connect", lambda: connection)

    app._start_research_session_work("job-lease-1")
    start_sql, start_params = connection.calls[0]
    assert "SET status='running', work_started_at=NOW()" in start_sql
    assert "status IN ('starting','resume_queued','interrupted')" in start_sql
    assert start_params == ("job-lease-1",)

    assert "UPDATE research_tournament_jobs SET heartbeat_at=NOW()" in connection.calls[1][0]

    app._pause_research_session_work("job-lease-1")
    pause_sql, pause_params = connection.calls[2]
    assert "work_seconds = work_seconds + CASE" in pause_sql
    assert "work_started_at=NULL" in pause_sql
    assert "status='resume_queued'" in pause_sql
    assert pause_params == ("job-lease-1",)
    assert "UPDATE research_tournament_jobs SET heartbeat_at=NOW()" in connection.calls[3][0]


def test_research_session_assignment_does_not_start_work_clock():
    import inspect

    source = inspect.getsource(app._attach_research_session_to_job)
    assert "status='starting', work_started_at=NULL" in source
    assert "work_started_at=NOW()" not in source


def test_research_worker_starts_timer_after_initial_and_resumed_lease_and_pauses_before_yield():
    import inspect

    source = inspect.getsource(app._run_research_tournament_job)
    initial_acquire = source.index("if not _acquire_market_data_lease(")
    initial_timer = source.index("_start_research_session_work(job_id)", initial_acquire)
    initial_log = source.index("Research tournament acquired expiring market-data lease", initial_acquire)
    assert initial_acquire < initial_timer < initial_log

    yield_check = source.index("check_research_checkpoint(f\"before_yield:{stage}\")")
    yield_pause = source.index("_pause_research_session_work(job_id)", yield_check)
    yield_release = source.index("_release_market_data_lease(market_data_lease_owner)", yield_check)
    assert yield_check < yield_pause < yield_release

    resumed_acquire = source.index("if not _acquire_market_data_lease(", initial_log + 1)
    resumed_timer = source.index("_start_research_session_work(job_id)", resumed_acquire)
    assert resumed_acquire < resumed_timer
    assert "session.status IN ('running','starting','resume_queued')" in source
