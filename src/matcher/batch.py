"""Scoring several jobs at once: calls run in worker threads, results come back to the caller.

The per-model limiters (rate_limit.RateLimiter.reserve) keep the threads together inside each
model's free per-minute quota; the threads only overlap the model's answer time (~25 s on Gemma).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from src.matcher.gemini import ScoringBusy, ScoringUnavailable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScoreTask:
    """Plain copy of a job's fields: database objects never cross into the worker threads."""

    index: int
    title: str
    company: str
    location: str
    description: str
    url: str = ""
    # A LinkedIn job saved from its search card only: read its page before scoring.
    needs_description: bool = False
    source: str = ""


def _patient(
    score: Callable[[ScoreTask], Any],
    stop: threading.Event,
    outage_waits: tuple[float, ...],
    sleep: Callable[[float], None],
) -> Callable[[ScoreTask], Any]:
    """`score`, waiting out busy models (503 high demand) for `outage_waits`; when they stay busy
    or the quota is gone, `stop` is set so no new job starts."""

    def run(task: ScoreTask) -> Any:
        for wait in (*outage_waits, None):
            if stop.is_set():
                return None
            try:
                return score(task)
            except ScoringBusy as e:
                if wait is None:
                    stop.set()
                    raise
                logger.warning("Scoring models busy (%s); trying again in %.0fs", e, wait)
                sleep(wait)
            except ScoringUnavailable:
                stop.set()
                raise
        return None

    return run


def score_concurrently(
    tasks: list[ScoreTask],
    score: Callable[[ScoreTask], Any],
    *,
    workers: int,
    on_result: Callable[[ScoreTask, Any], None],
    outage_waits: tuple[float, ...] = (),
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Score `tasks` with up to `workers` calls in flight; `on_result` runs in the calling thread.

    When every model is busy a job waits `outage_waits` (one wait per new try) before giving up.
    Returns the reason when scoring became unavailable (no new calls start after that, and the
    remaining jobs stay unscored), else None.
    """
    stop = threading.Event()
    run = _patient(score, stop, outage_waits, sleep)
    unavailable: str | None = None
    with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="score") as pool:
        futures = {pool.submit(run, task): task for task in tasks}
        for future in as_completed(futures):
            task = futures[future]
            try:
                result = future.result()
            except ScoringUnavailable as e:
                unavailable = unavailable or str(e)
                continue
            except Exception:
                logger.exception("Scoring failed for %s; it stays unscored", task.title)
                continue
            if result is not None:
                on_result(task, result)
    return unavailable
