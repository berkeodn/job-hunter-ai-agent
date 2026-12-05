"""ingest_features.json: which Telegram buttons the Desktop ingest understands.

Old ingest code acks and drops every press that is not `apply:`, so a Send press reaching it would be
lost. The ingest writes this file next to jobs.db on every run; the runner sends review messages
(Send / Cancel buttons) only when the file says so and is recent (a stale file means the ingest is
not running, and nothing would handle the buttons). Standard library only: the ingest runs from an
old venv.
"""

from __future__ import annotations

import json
import os
import time
from datetime import timedelta
from pathlib import Path

FEATURES_NAME = "ingest_features.json"

_SQLITE_PREFIX = "sqlite:///"


def _is_absolute(db_file: str) -> bool:
    # "C:/x/jobs.db" is absolute on Windows but not to a POSIX Path; database.py checks the same way.
    return db_file.startswith("/") or (len(db_file) > 1 and db_file[1] == ":")


def features_path(db_url: str) -> Path | None:
    """Where the features file lives: the folder of a `sqlite:///` database file (a relative path is
    read from the working folder). None for other databases and in-memory SQLite."""
    if not db_url.startswith(_SQLITE_PREFIX):
        return None
    db_file = db_url[len(_SQLITE_PREFIX):].split("?", 1)[0]
    if not db_file or db_file == ":memory:":
        return None
    db_path = Path(db_file) if _is_absolute(db_file) else Path.cwd() / db_file
    return db_path.parent / FEATURES_NAME


def write_features(path: Path, commit: str) -> None:
    """Say this ingest handles Send / Cancel presses. Written whole and then moved into place, so a
    runner reading at the same moment never sees half a file. Raises OSError when it cannot write."""
    payload = json.dumps({"review_buttons": True, "commit": commit})
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload + "\n", encoding="utf-8")
    os.replace(tmp, path)


def review_buttons_supported(path: Path | None, *, max_age: timedelta | None = None,
                             now: float | None = None) -> bool:
    """True only when the file exists, says review_buttons: true and, with `max_age`, was written
    within it (the ingest rewrites it every run, so an old file means the ingest is not running).
    A missing, unreadable or malformed file means an old ingest: no review buttons."""
    if path is None:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        age_s = (time.time() if now is None else now) - path.stat().st_mtime
    except (OSError, ValueError):
        return False
    if max_age is not None and age_s > max_age.total_seconds():
        return False
    return isinstance(data, dict) and data.get("review_buttons") is True
