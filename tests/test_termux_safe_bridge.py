from pathlib import Path

from tools.termux_safe_bridge import load_independent_recovery_database_url


def _credential(monkeypatch, tmp_path, value):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / ".config" / "forex-signal-engine" / "research_database_url"
    path.parent.mkdir(parents=True)
    path.write_text(value)
    path.chmod(0o600)
    return path


def test_missing_local_recovery_credential_ignores_inherited_database_url(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@render.example/forex_engine")
    value, error = load_independent_recovery_database_url()
    assert value is None
    assert "credential file is missing" in error


def test_recovery_loader_accepts_only_neon_forex_engine(monkeypatch, tmp_path):
    expected = "postgresql://user:pass@ep-example.neon.tech/forex_engine?sslmode=require"
    _credential(monkeypatch, tmp_path, expected)
    value, error = load_independent_recovery_database_url()
    assert value == expected
    assert error == ""


def test_recovery_loader_rejects_render_database_even_when_locally_stored(monkeypatch, tmp_path):
    _credential(monkeypatch, tmp_path, "postgresql://user:pass@render.example/forex_engine")
    value, error = load_independent_recovery_database_url()
    assert value is None
    assert "never Render" in error


def test_recovery_loader_rejects_wrong_neon_database(monkeypatch, tmp_path):
    _credential(monkeypatch, tmp_path, "postgresql://user:pass@ep-example.neon.tech/other_db")
    value, error = load_independent_recovery_database_url()
    assert value is None
    assert value is None
    assert "database name" in error or "independent Neon" in error


def test_recovery_loader_rejects_open_file_permissions(monkeypatch, tmp_path):
    path = _credential(monkeypatch, tmp_path, "postgresql://user:pass@ep-example.neon.tech/forex_engine")
    path.chmod(0o644)
    value, error = load_independent_recovery_database_url()
    assert value is None
    assert "permissions are too open" in error
