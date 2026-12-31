import pytest
from fastapi import HTTPException

import app as app_module


class _Result:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self, *, enabled=False, active=None):
        self.enabled = enabled
        self.active = active
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params=None):
        normalized = " ".join(query.split())
        self.statements.append((normalized, params))
        if "SELECT enabled FROM research_runtime_control" in normalized:
            return _Result((self.enabled,))
        if "SELECT job_id,status,timeframe FROM research_tournament_jobs" in normalized:
            return _Result(self.active)
        return _Result()


def _configure_route(monkeypatch, connection):
    monkeypatch.setattr(app_module, "_require_start_key", lambda value: None)
    monkeypatch.setattr(app_module, "_connect", lambda: connection)
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")


def test_independent_queue_requires_global_runtime_to_remain_disabled(monkeypatch):
    connection = _Connection(enabled=True)
    _configure_route(monkeypatch, connection)

    with pytest.raises(HTTPException) as error:
        app_module.start_independent_research("test-key")

    assert error.value.status_code == 423
    assert not any("INSERT INTO research_tournament_jobs" in sql for sql, _ in connection.statements)


def test_independent_queue_uses_imported_data_and_does_not_change_runtime_switch(monkeypatch):
    connection = _Connection(enabled=False)
    _configure_route(monkeypatch, connection)

    result = app_module.start_independent_research("test-key")

    assert result["status"] == "queued"
    assert result["research_mode"] == "independent_m15_one_shot"
    assert result["symbols"] == [
        "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD",
        "NZDUSD", "EURJPY", "GBPJPY", "EURGBP", "AUDJPY",
    ]
    assert result["market_data_downloads"] is False
    assert result["execution_enabled"] is False
    inserts = [(sql, params) for sql, params in connection.statements if "INSERT INTO research_tournament_jobs" in sql]
    assert len(inserts) == 1
    assert len(inserts[0][1]) == 1
    assert "'M15I'" in inserts[0][0]
    assert not any("UPDATE research_runtime_control" in sql for sql, _ in connection.statements)


def test_independent_queue_refuses_to_overlap_an_active_job(monkeypatch):
    connection = _Connection(enabled=False, active=("existing-job", "running", "M15"))
    _configure_route(monkeypatch, connection)

    with pytest.raises(HTTPException) as error:
        app_module.start_independent_research("test-key")

    assert error.value.status_code == 409
    assert not any("INSERT INTO research_tournament_jobs" in sql for sql, _ in connection.statements)


def test_render_queue_dispatches_independent_mode_without_broker_research(monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "_required", lambda name: "database-url")
    monkeypatch.setattr(
        app_module, "run_independent_research",
        lambda url, **kwargs: calls.append((url, kwargs)) or {"status": "completed"},
    )
    monkeypatch.setattr(
        app_module, "_run_research_tournament_job",
        lambda *args: (_ for _ in ()).throw(AssertionError("broker research path must not run")),
    )

    result = app_module._run_claimed_research_queue_job("job-1", "M15I", 0)

    assert result == {"status": "completed"}
    assert calls == [("database-url", {"one_shot": True, "claimed_job_id": "job-1"})]


def test_independent_stale_jobs_are_not_automatically_requeued():
    import inspect

    source = inspect.getsource(app_module._recover_research_queue_jobs)
    assert "timeframe='M15I'" in source
    assert "independent_worker_interrupted_no_auto_retry" in source
    assert "WHERE timeframe <> 'M15I'" in source
