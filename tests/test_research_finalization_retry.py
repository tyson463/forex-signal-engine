from types import SimpleNamespace

import psycopg

from tools import run_independent_research as runner


class _CommitFailingConnection:
    def __init__(self, fail_on_exit=False):
        self.fail_on_exit = fail_on_exit
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.fail_on_exit and exc_type is None:
            raise psycopg.OperationalError("simulated SSL disconnect at commit")
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        return SimpleNamespace(rowcount=1)


def test_final_persistence_reconnects_and_replays_idempotent_transaction(monkeypatch):
    first = _CommitFailingConnection(fail_on_exit=True)
    second = _CommitFailingConnection()
    connections = iter([first, second])
    monkeypatch.setattr(
        runner.psycopg, "connect",
        lambda *args, **kwargs: next(connections),
    )
    monkeypatch.setattr(runner, "ensure_research_satan_outcome_schema", lambda conn: None)
    monkeypatch.setattr(runner, "persist_research_satan_outcomes", lambda *a, **k: 4)
    monkeypatch.setattr(runner, "_persist_samples", lambda conn, job_id, rows: len(rows))
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)

    result = {"trade_count": 12}
    samples = [{"sample": 1}, {"sample": 2}]
    count = runner._persist_completed_result(
        "postgresql://test", job_id="job-1", result=result,
        trades=[], samples=samples, max_attempts=2,
    )

    assert count == 4
    assert result["satan_outcome_persisted_count"] == 4
    assert sum("UPDATE research_tournament_jobs" in sql for sql, _ in first.statements) == 1
    assert sum("UPDATE research_tournament_jobs" in sql for sql, _ in second.statements) == 1
    final_params = [
        params for sql, params in second.statements
        if "UPDATE research_tournament_jobs" in sql
    ][0]
    assert '"satan_outcome_persisted_count": 4' in final_params[0]


def test_broken_advisory_unlock_does_not_mask_original_error(monkeypatch):
    class BrokenLockConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            if "pg_try_advisory_lock" in sql:
                return SimpleNamespace(fetchone=lambda: (True,))
            raise psycopg.OperationalError("simulated lost lock connection")

        def close(self):
            pass

    monkeypatch.setattr(runner.psycopg, "connect", lambda *a, **k: BrokenLockConnection())

    def fail_run(*args, **kwargs):
        raise ValueError("original research failure")

    monkeypatch.setattr(runner, "_run_without_one_shot_lock", fail_run)
    try:
        runner.run("postgresql://test", one_shot=True)
    except ValueError as exc:
        assert str(exc) == "original research failure"
    else:
        raise AssertionError("the original research failure should propagate")


def test_final_persistence_treats_lost_commit_acknowledgement_as_success(monkeypatch):
    state = {"completed": False}

    class AmbiguousCommitConnection(_CommitFailingConnection):
        def __exit__(self, exc_type, exc, tb):
            if self.fail_on_exit and exc_type is None:
                state["completed"] = True
                raise psycopg.OperationalError("commit succeeded but acknowledgement was lost")
            return False

        def execute(self, sql, params=None):
            self.statements.append((sql, params))
            if "UPDATE research_tournament_jobs" in sql and state["completed"]:
                return SimpleNamespace(rowcount=0)
            if "SELECT status,(result_json IS NOT NULL)" in sql:
                return SimpleNamespace(fetchone=lambda: ("completed", True))
            return SimpleNamespace(rowcount=1)

    first = AmbiguousCommitConnection(fail_on_exit=True)
    second = AmbiguousCommitConnection()
    connections = iter([first, second])
    monkeypatch.setattr(
        runner.psycopg, "connect",
        lambda *args, **kwargs: next(connections),
    )
    monkeypatch.setattr(runner, "ensure_research_satan_outcome_schema", lambda conn: None)
    monkeypatch.setattr(runner, "persist_research_satan_outcomes", lambda *a, **k: 2)
    monkeypatch.setattr(runner, "_persist_samples", lambda conn, job_id, rows: len(rows))
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)

    result = {"trade_count": 5}
    count = runner._persist_completed_result(
        "postgresql://test", job_id="job-ambiguous", result=result,
        trades=[], samples=[], max_attempts=2,
    )

    assert count == 2
    assert state["completed"] is True
