"""Starting apply.yml from the ingest right after a press, and the ingest run around it."""

import json
import logging
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from src.applicant import telegram_ingest
from src.applicant.apply_trigger import trigger_apply_workflow
from src.applicant.ingest_features import FEATURES_NAME
from src.applicant.workflow_watchdog import WatchConfig
from src.db.models import Base, Job


def _fake_run(calls: list, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b""):
    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    return run


def _raising_run(error: BaseException):
    def run(cmd, **kwargs):
        raise error
    return run


# --- trigger_apply_workflow ---------------------------------------------------------------------

def test_trigger_runs_gh_with_list_arguments() -> None:
    calls: list = []

    assert trigger_apply_workflow("o/r", run=_fake_run(calls)) is True

    assert calls[0][0] == ["gh", "workflow", "run", "apply.yml", "-R", "o/r"]
    kwargs = calls[0][1]
    assert kwargs["timeout"] == 30 and kwargs["capture_output"] is True and kwargs["check"] is False
    assert not kwargs.get("shell")


@pytest.mark.parametrize("run", [
    _raising_run(FileNotFoundError("gh")),
    _raising_run(PermissionError("denied")),
    _raising_run(subprocess.TimeoutExpired(["gh"], 30)),
    _fake_run([], returncode=1),
])
def test_trigger_failure_is_false_and_never_raises(run) -> None:
    assert trigger_apply_workflow("o/r", run=run) is False


def test_trigger_logs_the_exit_code_but_not_gh_output(caplog) -> None:
    caplog.set_level(logging.INFO)
    run = _fake_run([], returncode=4, stdout=b"secret-stdout", stderr=b"secret-stderr")

    assert trigger_apply_workflow("o/r", run=run) is False

    assert "4" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize("repo", ["", "o", "-R", "o/r/x", "o/r --ref main", "--repo=o/r"])
def test_trigger_refuses_a_malformed_repo_without_running_gh(repo: str) -> None:
    calls: list = []
    assert trigger_apply_workflow(repo, run=_fake_run(calls)) is False
    assert calls == []


# --- telegram_ingest.main -----------------------------------------------------------------------

class _Session:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def ingest(tmp_path, monkeypatch):
    """telegram_ingest.main with jobs.db in tmp_path and Telegram, the DB and gh faked.
    Returns a dict: set "count" for the drain result; read "triggers" and "session"."""
    state: dict = {"count": 0, "triggers": [], "session": _Session()}
    monkeypatch.setattr(telegram_ingest.settings, "db_url", f"sqlite:///{tmp_path.as_posix()}/jobs.db")
    monkeypatch.setattr(telegram_ingest.settings, "trigger_apply_on_press", True)
    monkeypatch.setattr(telegram_ingest.settings, "apply_workflow_repo", "o/r")
    monkeypatch.setattr(telegram_ingest, "init_db", lambda: None)
    monkeypatch.setattr(telegram_ingest, "get_session", lambda: state["session"])
    monkeypatch.setattr(telegram_ingest, "drain_telegram_callbacks_to_db", lambda _s: state["count"])
    monkeypatch.setattr(telegram_ingest, "current_commit", lambda: "abc1234")
    monkeypatch.setattr(telegram_ingest, "trigger_apply_workflow",
                        lambda repo: state["triggers"].append(repo) or True)
    state.update(pending=0, watched=[])
    monkeypatch.setattr(telegram_ingest, "pending_jobs", lambda _s: state["pending"])
    monkeypatch.setattr(telegram_ingest, "watch_workflows",
                        lambda repo, config, state_dir, pending, **kw: state["watched"].append(
                            (repo, config, state_dir, pending)) or ())
    return state


@pytest.mark.parametrize(("count", "enabled", "expected"), [
    (0, True, []),
    (1, True, ["o/r"]),
    (3, True, ["o/r"]),
    (1, False, []),
])
def test_ingest_triggers_only_after_a_queueing_drain(ingest, monkeypatch, count, enabled, expected) -> None:
    ingest["count"] = count
    monkeypatch.setattr(telegram_ingest.settings, "trigger_apply_on_press", enabled)

    telegram_ingest.main()

    assert ingest["triggers"] == expected
    assert ingest["session"].closed


def test_a_failed_trigger_does_not_fail_the_ingest(ingest, monkeypatch) -> None:
    ingest["count"] = 1
    monkeypatch.setattr(telegram_ingest, "trigger_apply_workflow", lambda repo: False)

    telegram_ingest.main()

    assert ingest["session"].closed


def test_ingest_writes_the_features_file(ingest, tmp_path) -> None:
    telegram_ingest.main()

    data = json.loads((tmp_path / FEATURES_NAME).read_text(encoding="utf-8"))
    assert data == {"review_buttons": True, "commit": "abc1234"}


def test_a_failed_features_write_does_not_stop_the_ingest(ingest, monkeypatch, caplog) -> None:
    def failing_write(path, commit):
        raise PermissionError("locked")

    ingest["count"] = 1
    monkeypatch.setattr(telegram_ingest, "write_features", failing_write)
    caplog.set_level(logging.WARNING)

    telegram_ingest.main()

    assert ingest["triggers"] == ["o/r"]
    assert FEATURES_NAME in caplog.text


def test_a_non_sqlite_db_skips_the_features_file(ingest, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(telegram_ingest.settings, "db_url", "postgresql://h/db")

    telegram_ingest.main()

    assert not (tmp_path / FEATURES_NAME).exists()


def test_ingest_runs_the_watchdog_with_the_waiting_jobs(ingest, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(telegram_ingest.settings, "scrape_watchdog_hours", 6.5)
    monkeypatch.setattr(telegram_ingest.settings, "apply_watchdog_minutes", 60)
    monkeypatch.setattr(telegram_ingest.settings, "watchdog_check_minutes", 15)
    ingest["pending"] = 4

    telegram_ingest.main()

    [(repo, config, state_dir, pending)] = ingest["watched"]
    assert (repo, state_dir, pending) == ("o/r", tmp_path, 4)
    assert config == WatchConfig(scrape_after=timedelta(hours=6.5), apply_after=timedelta(minutes=60),
                                 check_every=timedelta(minutes=15))


def test_watchdog_leaves_apply_alone_right_after_a_press_trigger(ingest) -> None:
    ingest["count"], ingest["pending"] = 1, 4

    telegram_ingest.main()

    assert ingest["triggers"] == ["o/r"]
    assert ingest["watched"][0][3] == 0  # the run just started may not be listed yet: no second one


def test_a_failed_press_trigger_leaves_apply_to_the_watchdog(ingest, monkeypatch) -> None:
    ingest["count"], ingest["pending"] = 1, 4
    monkeypatch.setattr(telegram_ingest, "trigger_apply_workflow", lambda repo: False)

    telegram_ingest.main()

    assert ingest["watched"][0][3] == 4


def test_a_non_sqlite_db_skips_the_watchdog(ingest, monkeypatch) -> None:
    monkeypatch.setattr(telegram_ingest.settings, "db_url", "postgresql://h/db")

    telegram_ingest.main()

    assert ingest["watched"] == []


def test_a_crashing_watchdog_does_not_fail_the_ingest(ingest, monkeypatch, caplog) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(telegram_ingest, "watch_workflows", boom)
    caplog.set_level(logging.ERROR)

    telegram_ingest.main()

    assert "Watchdog failed (RuntimeError)" in caplog.text
    assert ingest["session"].closed


def test_pending_jobs_counts_approved_and_reviewed() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    now = datetime.now(timezone.utc)
    for i, status in enumerate(("approved", " reviewed ", "awaiting_review", "cancelled", "applied")):
        session.add(Job(job_id=f"j{i}", title="T", company="C", url=f"https://x/{i}", apply_status=status,
                        created_at=now))
    session.commit()

    assert telegram_ingest.pending_jobs(session) == 2


def test_pending_jobs_is_zero_when_the_db_fails(caplog) -> None:
    class Broken:
        def query(self, *args):
            raise OperationalError("SELECT", {}, Exception("database is locked"))

    caplog.set_level(logging.WARNING)

    assert telegram_ingest.pending_jobs(Broken()) == 0
    assert "OperationalError" in caplog.text


# --- current_commit -----------------------------------------------------------------------------

def test_current_commit_reads_git() -> None:
    calls: list = []
    run = _fake_run(calls, stdout="abc1234\n")

    assert telegram_ingest.current_commit(run=run) == "abc1234"
    assert calls[0][0] == ["git", "rev-parse", "--short", "HEAD"]
    assert "timeout" in calls[0][1] and not calls[0][1].get("shell")


@pytest.mark.parametrize("run", [
    _raising_run(FileNotFoundError("git")),
    _raising_run(subprocess.TimeoutExpired(["git"], 10)),
    _fake_run([], returncode=128, stdout=""),
    _fake_run([], returncode=0, stdout="fatal: not a git repository\n"),
])
def test_current_commit_is_empty_when_git_fails(run) -> None:
    assert telegram_ingest.current_commit(run=run) == ""
