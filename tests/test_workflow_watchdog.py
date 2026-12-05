"""The ingest starting scrape.yml / apply.yml when GitHub's schedule has dropped their runs."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.applicant import apply_status, runner, workflow_watchdog
from src.applicant.workflow_watchdog import LastRun, WatchConfig, last_run, overdue, watch_workflows

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
CONFIG = WatchConfig(scrape_after=timedelta(hours=6.5), apply_after=timedelta(minutes=60),
                     check_every=timedelta(minutes=15))


def _gh(answers: dict[str, list[dict]] | None = None, calls: list | None = None, fail: bool = False):
    """Fake subprocess.run: `gh run list -w <wf>` answers from `answers`, `gh workflow run` succeeds."""
    answers = answers or {}

    def run(cmd, **kwargs):
        if calls is not None:
            calls.append(cmd)
        if fail:
            return subprocess.CompletedProcess(cmd, 1, b"", b"boom")
        if cmd[:3] == ["gh", "run", "list"]:
            workflow = cmd[cmd.index("-w") + 1]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(answers.get(workflow, [])).encode(), b"")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    return run


def _run(hours_ago: float, status: str = "completed", conclusion: str = "success") -> list[dict]:
    created = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [{"createdAt": created, "status": status, "conclusion": conclusion}]


def _started(calls: list) -> list[str]:
    return [cmd[3] for cmd in calls if cmd[:3] == ["gh", "workflow", "run"]]


# --- last_run / overdue -------------------------------------------------------------------------

def test_last_run_reads_gh_json_with_list_arguments() -> None:
    calls: list = []

    got = last_run("o/r", "scrape.yml", run=_gh({"scrape.yml": _run(2)}, calls))

    assert got == LastRun(created_at=NOW - timedelta(hours=2), in_flight=False)
    assert calls[0] == ["gh", "run", "list", "-R", "o/r", "-w", "scrape.yml", "-L", "1", "--json",
                        "createdAt,status,conclusion"]


def test_last_run_marks_queued_and_running_runs_in_flight() -> None:
    assert last_run("o/r", "apply.yml", run=_gh({"apply.yml": _run(5, "queued")})).in_flight is True
    assert last_run("o/r", "apply.yml", run=_gh({"apply.yml": _run(5, "in_progress")})).in_flight is True


def test_last_run_of_a_workflow_that_never_ran() -> None:
    assert last_run("o/r", "scrape.yml", run=_gh({})) == LastRun(created_at=None, in_flight=False)


@pytest.mark.parametrize("stdout", [b"not json", b"{}", b'[{"status": "completed"}]', b'[{"createdAt": "x"}]'])
def test_last_run_is_unknown_when_gh_answers_something_unreadable(stdout: bytes) -> None:
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout, b"")

    assert last_run("o/r", "scrape.yml", run=run) is None


def test_last_run_is_unknown_when_gh_fails_or_is_missing() -> None:
    def missing(cmd, **kwargs):
        raise FileNotFoundError("gh")

    def slow(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 30)

    assert last_run("o/r", "scrape.yml", run=_gh(fail=True)) is None
    assert last_run("o/r", "scrape.yml", run=missing) is None
    assert last_run("o/r", "scrape.yml", run=slow) is None


def test_last_run_refuses_a_bad_repo_without_running_gh() -> None:
    calls: list = []

    assert last_run("--help", "scrape.yml", run=_gh(calls=calls)) is None
    assert calls == []


def test_overdue() -> None:
    after = timedelta(hours=6.5)
    assert overdue(LastRun(NOW - timedelta(hours=7), False), NOW, after) is True
    assert overdue(LastRun(NOW - timedelta(hours=6), False), NOW, after) is False
    assert overdue(LastRun(NOW - timedelta(hours=9), True), NOW, after) is False  # a run is queued already
    assert overdue(LastRun(None, False), NOW, after) is True
    assert overdue(None, NOW, after) is False  # gh failed: do nothing rather than guess


# --- watch_workflows ----------------------------------------------------------------------------

def test_starts_scrape_when_the_last_run_is_too_old(tmp_path: Path) -> None:
    calls: list = []

    started = watch_workflows("o/r", CONFIG, tmp_path, 0, now=NOW, run=_gh({"scrape.yml": _run(8)}, calls))

    assert started == ("scrape.yml",)
    assert _started(calls) == ["scrape.yml"]


def test_leaves_a_recent_scrape_alone(tmp_path: Path) -> None:
    calls: list = []

    assert watch_workflows("o/r", CONFIG, tmp_path, 0, now=NOW, run=_gh({"scrape.yml": _run(1)}, calls)) == ()
    assert _started(calls) == []


def test_starts_apply_only_when_jobs_wait(tmp_path: Path) -> None:
    answers = {"scrape.yml": _run(1), "apply.yml": _run(3)}
    calls: list = []

    assert watch_workflows("o/r", CONFIG, tmp_path, 0, now=NOW, run=_gh(answers, calls)) == ()
    assert not any("apply.yml" in cmd for cmd in calls)  # nothing waits: not even a gh call

    (tmp_path / workflow_watchdog.MARKER_NAME).unlink()
    assert watch_workflows("o/r", CONFIG, tmp_path, 2, now=NOW, run=_gh(answers, calls)) == ("apply.yml",)


def test_leaves_apply_alone_when_a_run_is_recent_or_queued(tmp_path: Path) -> None:
    for answer in (_run(0.5), _run(4, "queued")):
        calls: list = []
        assert watch_workflows("o/r", CONFIG, tmp_path, 3, now=NOW,
                               run=_gh({"scrape.yml": _run(1), "apply.yml": answer}, calls)) == ()
        (tmp_path / workflow_watchdog.MARKER_NAME).unlink()


def test_checks_at_most_every_check_every(tmp_path: Path) -> None:
    calls: list = []
    old = {"scrape.yml": _run(8)}

    watch_workflows("o/r", CONFIG, tmp_path, 0, now=NOW, run=_gh(old, calls))
    later = NOW + timedelta(minutes=10)
    assert watch_workflows("o/r", CONFIG, tmp_path, 0, now=later, run=_gh(old, calls)) == ()
    assert len(_started(calls)) == 1

    again = NOW + timedelta(minutes=16)
    assert watch_workflows("o/r", CONFIG, tmp_path, 0, now=again, run=_gh(old, calls)) == ("scrape.yml",)


def test_a_failing_gh_is_not_retried_every_ingest_run(tmp_path: Path) -> None:
    calls: list = []

    assert watch_workflows("o/r", CONFIG, tmp_path, 1, now=NOW, run=_gh(calls=calls, fail=True)) == ()
    count = len(calls)
    watch_workflows("o/r", CONFIG, tmp_path, 1, now=NOW + timedelta(minutes=2), run=_gh(calls=calls, fail=True))
    assert len(calls) == count


def test_an_unreadable_marker_means_check_now(tmp_path: Path) -> None:
    (tmp_path / workflow_watchdog.MARKER_NAME).write_text("garbage", encoding="utf-8")

    assert watch_workflows("o/r", CONFIG, tmp_path, 0, now=NOW, run=_gh({"scrape.yml": _run(8)})) == ("scrape.yml",)


def test_zero_turns_a_check_off(tmp_path: Path) -> None:
    calls: list = []
    off = WatchConfig(scrape_after=timedelta(0), apply_after=timedelta(0), check_every=timedelta(minutes=15))

    assert watch_workflows("o/r", off, tmp_path, 5, now=NOW, run=_gh({"scrape.yml": _run(99)}, calls)) == ()
    assert calls == []


def test_an_unwritable_state_folder_skips_the_check(tmp_path: Path) -> None:
    calls: list = []
    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")  # a file where the folder should be

    assert watch_workflows("o/r", CONFIG, blocked, 0, now=NOW, run=_gh({"scrape.yml": _run(8)}, calls)) == ()
    assert calls == []


# --- shared statuses ------------------------------------------------------------------------------

def test_runner_and_ingest_share_the_pending_statuses() -> None:
    assert runner.PENDING_STATUSES is apply_status.PENDING_STATUSES
    assert apply_status.PENDING_STATUSES == ("approved", "reviewed")


def test_last_run_knows_a_cancelled_run() -> None:
    assert last_run("o/r", "apply.yml", run=_gh({"apply.yml": _run(1, conclusion="cancelled")})).cancelled is True
    assert last_run("o/r", "apply.yml", run=_gh({"apply.yml": _run(1)})).cancelled is False


def test_an_apply_run_the_owner_cancelled_is_not_started_again(tmp_path: Path) -> None:
    # Stopping a looping agent left its job waiting; the watchdog started it again 20 minutes later.
    calls: list = []
    answers = {"scrape.yml": _run(1), "apply.yml": _run(3, conclusion="cancelled")}
    assert watch_workflows("o/r", CONFIG, tmp_path, 1, now=NOW, run=_gh(answers, calls)) == ()
    assert _started(calls) == []


def test_a_cancelled_scrape_run_is_still_started_again(tmp_path: Path) -> None:
    answers = {"scrape.yml": _run(8, conclusion="cancelled")}
    assert watch_workflows("o/r", CONFIG, tmp_path, 0, now=NOW, run=_gh(answers)) == ("scrape.yml",)
