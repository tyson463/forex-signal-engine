from types import SimpleNamespace

import pytest

from tools import run_independent_research as runner


def test_claimed_render_job_uses_the_one_shot_lock_and_existing_job_id(monkeypatch):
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

    result = runner.run(
        "database-url", one_shot=True, claimed_job_id="render-job-1",
    )

    assert result == {"status": "completed"}
    assert calls == [(
        "database-url",
        {"one_shot": True, "claimed_job_id": "render-job-1"},
    )]


def test_claimed_render_job_cannot_bypass_one_shot_safety_mode():
    with pytest.raises(ValueError, match="claimed_independent_job_requires_one_shot_mode"):
        runner.run("database-url", claimed_job_id="render-job-1")
