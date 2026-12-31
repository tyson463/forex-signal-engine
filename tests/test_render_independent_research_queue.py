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
        if "FROM render_independent_research_jobs" in normalized and "SELECT job_id,status,timeframe" in normalized:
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
    assert not any("INSERT INTO render_independent_research_jobs" in sql for sql, _ in connection.statements)


def test_independent_queue_writes_only_render_namespace(monkeypatch):
    connection = _Connection(enabled=False)
    _configure_route(monkeypatch, connection)

    result = app_module.start_independent_research("test-key")

    assert result["status"] == "queued"
    assert result["research_mode"] == "independent_m15_one_shot"
    assert result["market_data_downloads"] is False
    assert result["execution_enabled"] is False
    inserts = [(sql, params) for sql, params in connection.statements if "INSERT INTO render_independent_research_jobs" in sql]
    assert len(inserts) == 1
    assert len(inserts[0][1]) == 1
    assert not any("INSERT INTO research_tournament_jobs" in sql for sql, _ in connection.statements)
    assert not any("UPDATE research_runtime_control" in sql for sql, _ in connection.statements)


def test_independent_queue_refuses_to_overlap_another_render_job(monkeypatch):
    connection = _Connection(enabled=False, active=("existing-render-job", "running", "M15I"))
    _configure_route(monkeypatch, connection)

    with pytest.raises(HTTPException) as error:
        app_module.start_independent_research("test-key")

    assert error.value.status_code == 409
    assert not any("INSERT INTO render_independent_research_jobs" in sql for sql, _ in connection.statements)


def test_render_queue_dispatches_to_render_specific_runner(monkeypatch):
    calls = []
    monkeypatch.setattr(app_module, "_required", lambda name: "database-url")
    monkeypatch.setattr(
        app_module, "run_render_independent_research",
        lambda url, **kwargs: calls.append((url, kwargs)) or {"status": "completed"},
    )

    result = app_module._run_claimed_render_independent_job("job-1")

    assert result == {"status": "completed"}
    assert calls == [("database-url", {"one_shot": True, "claimed_job_id": "job-1"})]


def test_legacy_queue_refuses_independent_mode():
    with pytest.raises(RuntimeError, match="M15I_jobs_must_use_render_independent_queue"):
        app_module._run_claimed_research_queue_job("job-1", "M15I", 0)

def test_render_queue_claims_only_render_namespace():
    import inspect
    source = inspect.getsource(app_module._claim_next_render_independent_job)
    assert "render_independent_research_jobs" in source
    assert "research_tournament_jobs" not in source


def test_render_independent_stale_jobs_are_not_requeued():
    import inspect
    source = inspect.getsource(app_module._recover_research_queue_jobs)
    assert "render_independent_research_jobs" in source
    assert "render_independent_worker_interrupted_no_auto_retry" in source
