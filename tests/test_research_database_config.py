from __future__ import annotations

import pytest

from tools.research_database_config import load_database_url


def test_environment_database_url_takes_precedence(monkeypatch, tmp_path):
    path = tmp_path / "research_database_url"
    path.write_text("postgresql://file-secret\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://environment-secret")
    monkeypatch.setenv("RESEARCH_DATABASE_URL_FILE", str(path))

    assert load_database_url() == "postgresql://environment-secret"


def test_reads_configured_recovery_url_file(monkeypatch, tmp_path):
    path = tmp_path / "research_database_url"
    path.write_text("postgresql://recovery-secret\n", encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RESEARCH_DATABASE_URL_FILE", str(path))

    assert load_database_url() == "postgresql://recovery-secret"


def test_missing_recovery_url_file_fails_without_exposing_secret(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RESEARCH_DATABASE_URL_FILE", str(tmp_path / "missing"))

    with pytest.raises(RuntimeError, match="local Recovery database URL file is unavailable"):
        load_database_url()


def test_multiline_recovery_url_file_is_rejected(monkeypatch, tmp_path):
    path = tmp_path / "research_database_url"
    path.write_text("postgresql://first\npostgresql://second\n", encoding="utf-8")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RESEARCH_DATABASE_URL_FILE", str(path))

    with pytest.raises(RuntimeError, match="exactly one non-empty line"):
        load_database_url()
