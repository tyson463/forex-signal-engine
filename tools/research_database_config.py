"""Load the Recovery research database URL without exposing the secret."""
from __future__ import annotations

import os
from pathlib import Path


DEFAULT_DATABASE_URL_FILE = (
    Path.home() / ".config" / "forex-signal-engine" / "research_database_url"
)


def load_database_url() -> str:
    """Prefer DATABASE_URL; otherwise read the private local Recovery URL file.

    The URL is returned to the caller only and is never logged or printed here.
    RESEARCH_DATABASE_URL_FILE may override the default file location.
    """
    value = os.environ.get("DATABASE_URL", "").strip()
    if value:
        return value

    configured_path = os.environ.get("RESEARCH_DATABASE_URL_FILE", "").strip()
    path = Path(configured_path).expanduser() if configured_path else DEFAULT_DATABASE_URL_FILE
    try:
        contents = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            "DATABASE_URL is unset and the local Recovery database URL file is unavailable"
        ) from exc

    lines = [line.strip() for line in contents.splitlines() if line.strip()]
    if len(lines) != 1:
        raise RuntimeError(
            "The local Recovery database URL file must contain exactly one non-empty line"
        )
    return lines[0]
