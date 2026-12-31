from types import SimpleNamespace

import pytest

from tools import run_render_independent_research as runner


def test_render_runner_uses_its_own_one_shot_lock_and_job_namespace(monkeypatch):
    calls = []

    class LockConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            if "pg_try_advisory_lock" in sql:
                return SimpleNamespace(fetchone=lambda: (True,))
            if "pg_advisory_unlock" in sql:
                return SimpleNamespace(fetchone=lambda: (True,))
            raise AssertionError(sql)

    monkeypatch.setattr(runner.psycopg, "connect", lambda *a, **k: LockConnection())
    monkeypatch.setattr(
        runner, "_run_without_one_shot_lock",
        lambda database_url, **kwargs: calls.append((database_url, kwargs)) or {"status": "completed"},
    )

    result = runner.run("database-url", one_shot=True, claimed_job_id="render-job-1")

    assert result == {"status": "completed"}
    assert calls == [("database-url", {"one_shot": True, "claimed_job_id": "render-job-1"})]


def test_render_runner_rejects_claimed_job_without_one_shot_mode():
    with pytest.raises(ValueError, match="claimed_independent_job_requires_one_shot_mode"):
        runner.run("database-url", claimed_job_id="render-job-1")


def test_render_runner_uses_dedicated_persistence_namespaces():
    import inspect
    source = inspect.getsource(runner)
    assert "render_independent_research_jobs" in source
    assert "render_independent_research_samples" in source
    assert "render_independent_satan_outcomes" in source
    assert "research_tournament_jobs" not in source
    assert "research_supervised_samples" not in source

def test_termux_and_render_engines_share_identical_analysis_pipeline_and_report_contract():
    from tools import run_independent_research as termux_runner

    assert runner.run_research_tournament is termux_runner.run_research_tournament
    assert runner.REPORT_KEYS == termux_runner.REPORT_KEYS
    assert runner.ONE_SHOT_ADVISORY_LOCK_KEY != termux_runner.ONE_SHOT_ADVISORY_LOCK_KEY
