"""CLI: drain Telegram Apply / Send / Cancel presses into jobs.db, start apply.yml after a press, and
start scrape.yml / apply.yml when GitHub has dropped their scheduled runs. No browser."""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from config import settings
from src.db.database import get_session, init_db
from src.db.models import Job

from .apply_status import PENDING_STATUSES
from .apply_trigger import trigger_apply_workflow
from .ingest_features import FEATURES_NAME, features_path, write_features
from .telegram_poll import drain_telegram_callbacks_to_db
from .workflow_watchdog import WatchConfig, watch_workflows

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_GIT_TIMEOUT_S = 10
_SHORT_SHA = re.compile(r"[0-9a-f]{4,40}")


def current_commit(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    """Short hash of the checkout this ingest runs from; "" when git is missing or fails."""
    try:
        result = run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=_REPO_ROOT, timeout=_GIT_TIMEOUT_S, capture_output=True, text=True, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    commit = (result.stdout or "").strip() if result.returncode == 0 else ""
    return commit if _SHORT_SHA.fullmatch(commit) else ""


def _write_features_file() -> None:
    """Tell the runner this ingest handles Send / Cancel presses. Never fatal."""
    path = features_path(settings.db_url)
    if path is None:
        logger.warning("Ingest features: jobs DB is not a SQLite file; %s not written", FEATURES_NAME)
        return
    try:
        write_features(path, current_commit())
    except OSError as e:
        logger.warning("Ingest features: could not write %s (%s)", FEATURES_NAME, type(e).__name__)


def pending_jobs(session) -> int:
    """Jobs the runner would apply to now (Apply pressed, or Send pressed); 0 when the DB fails."""
    try:
        return session.query(Job).filter(func.trim(Job.apply_status).in_(PENDING_STATUSES)).count()
    except SQLAlchemyError as e:
        logger.warning("Could not count waiting jobs (%s); apply.yml not checked", type(e).__name__)
        return 0


def _watch_config() -> WatchConfig:
    return WatchConfig(scrape_after=timedelta(hours=settings.scrape_watchdog_hours),
                       apply_after=timedelta(minutes=settings.apply_watchdog_minutes),
                       check_every=timedelta(minutes=settings.watchdog_check_minutes))


def _run_watchdog(pending: int) -> None:
    """Start workflows whose schedule GitHub dropped. Never fatal; skipped without a jobs.db folder."""
    path = features_path(settings.db_url)
    if path is None:
        return
    try:
        watch_workflows(settings.apply_workflow_repo, _watch_config(), path.parent, pending)
    except Exception as e:  # the ingest must keep draining presses whatever the watchdog does
        logger.error("Watchdog failed (%s)", type(e).__name__)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    _write_features_file()
    init_db()
    session = get_session()
    try:
        n = drain_telegram_callbacks_to_db(session)
        logger.info("Telegram ingest finished: %d callback(s) -> DB", n)
        pending = pending_jobs(session)
    finally:
        session.close()
    triggered = n > 0 and settings.trigger_apply_on_press and trigger_apply_workflow(settings.apply_workflow_repo)
    # A run started a moment ago may not be listed yet; the watchdog would start a second one.
    _run_watchdog(0 if triggered else pending)


if __name__ == "__main__":
    main()
