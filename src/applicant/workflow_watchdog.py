"""Start scrape.yml and apply.yml from the Desktop ingest when GitHub's schedule has not.

GitHub delays and drops scheduled runs: apply.yml's half-hourly cron has not fired since 2026-09-13,
and scrape.yml's stopped after the repo rename on 2026-12-02. The ingest runs every 2 minutes, so at
most every `check_every` it asks gh when each workflow last ran and starts it when that run is too
old: scrape.yml always, apply.yml only while jobs wait (approved, or Send pressed). A queued or
running run counts as fresh. An apply.yml run the owner cancelled is not started again: stopping a
looping agent leaves its job waiting, and the next press, Retry or scheduled run picks it up. When gh
fails nothing is started; the next check tries again.
Standard library only: the ingest runs from an old venv.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .apply_trigger import APPLY_WORKFLOW, GH_TIMEOUT_S, start_workflow, valid_repo

logger = logging.getLogger(__name__)

SCRAPE_WORKFLOW = "scrape.yml"
MARKER_NAME = ".workflow_watchdog"
_IN_FLIGHT = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})

Run = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class WatchConfig:
    scrape_after: timedelta  # 0 = never start scrape.yml
    apply_after: timedelta  # 0 = never start apply.yml
    check_every: timedelta


@dataclass(frozen=True)
class LastRun:
    created_at: datetime | None  # None: the workflow never ran
    in_flight: bool
    cancelled: bool = False  # finished as cancelled (the owner stopped it)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _read_runs(stdout: bytes | str) -> LastRun | None:
    try:
        runs = json.loads(stdout or b"")
    except ValueError:
        return None
    if not isinstance(runs, list):
        return None
    if not runs:
        return LastRun(created_at=None, in_flight=False)
    latest = runs[0] if isinstance(runs[0], dict) else {}
    created = _parse_time(latest.get("createdAt"))
    if created is None:
        return None
    return LastRun(created_at=created, in_flight=str(latest.get("status", "")) in _IN_FLIGHT,
                   cancelled=latest.get("conclusion") == "cancelled")


def last_run(repo: str, workflow: str, run: Run = subprocess.run) -> LastRun | None:
    """The workflow's latest run as gh reports it; None when gh fails or its answer is unreadable."""
    if not valid_repo(repo):
        return None
    command = ["gh", "run", "list", "-R", repo, "-w", workflow, "-L", "1", "--json", "createdAt,status,conclusion"]
    try:
        result = run(command, timeout=GH_TIMEOUT_S, capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning("Watchdog: gh run list failed (%s) for %s", type(e).__name__, workflow)
        return None
    if result.returncode != 0:
        logger.warning("Watchdog: gh run list exited with code %s for %s", result.returncode, workflow)
        return None
    return _read_runs(result.stdout)


def overdue(last: LastRun | None, now: datetime, after: timedelta) -> bool:
    """True when the workflow should start: it never ran, or its latest run is finished and old."""
    if last is None or last.in_flight:
        return False
    return last.created_at is None or now - last.created_at >= after


def _claim_check(state_dir: Path, now: datetime, every: timedelta) -> bool:
    """True when a check is due; records it first, so a failing gh is not retried on every ingest run."""
    marker = state_dir / MARKER_NAME
    try:
        last = _parse_time(marker.read_text(encoding="utf-8").strip())
    except OSError:
        last = None
    if last is not None and now - last < every:
        return False
    try:
        marker.write_text(now.isoformat(), encoding="utf-8")
    except OSError as e:
        logger.warning("Watchdog: cannot write %s (%s); check skipped", MARKER_NAME, type(e).__name__)
        return False
    return True


def _start_if_overdue(repo: str, workflow: str, after: timedelta, now: datetime, run: Run, *,
                      unless_cancelled: bool = False) -> bool:
    last = last_run(repo, workflow, run)
    if last is None or not overdue(last, now, after):
        return False
    if unless_cancelled and last.cancelled:
        logger.info("Watchdog: the last %s run was cancelled; not starting it again", workflow)
        return False
    if last.created_at is None:
        logger.info("Watchdog: %s never ran; starting it", workflow)
    else:
        hours = (now - last.created_at) / timedelta(hours=1)
        logger.info("Watchdog: %s last ran %.1f h ago; starting it", workflow, hours)
    return start_workflow(repo, workflow, run)


def watch_workflows(repo: str, config: WatchConfig, state_dir: Path, pending_jobs: int, *,
                    now: datetime | None = None, run: Run = subprocess.run) -> tuple[str, ...]:
    """Start the workflows whose schedule has lapsed; returns the ones gh accepted. Never raises."""
    now = now or datetime.now(timezone.utc)
    wants_scrape = config.scrape_after > timedelta(0)
    wants_apply = config.apply_after > timedelta(0) and pending_jobs > 0
    if not (wants_scrape or wants_apply) or not _claim_check(state_dir, now, config.check_every):
        return ()
    started = []
    if wants_scrape and _start_if_overdue(repo, SCRAPE_WORKFLOW, config.scrape_after, now, run):
        started.append(SCRAPE_WORKFLOW)
    if wants_apply and _start_if_overdue(repo, APPLY_WORKFLOW, config.apply_after, now, run, unless_cancelled=True):
        started.append(APPLY_WORKFLOW)
    return tuple(started)
