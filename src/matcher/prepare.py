"""One job's way through the score stage, inside a scoring worker thread: read the LinkedIn
description when none is stored, run the description pre-filter, then score.

Reading pages here overlaps LinkedIn's request gaps with the scoring model's rate-limit waits,
and only jobs picked for this run are read. Database writes stay with the caller (on_result).
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from src.matcher.batch import ScoreTask
from src.scraper.linkedin_detail import DetailResult

Status = Literal["scored", "filtered", "no_description", "closed", "deferred"]


@dataclass(frozen=True)
class TaskOutcome:
    status: Status
    result: dict | None = None
    # Read from LinkedIn in this run, to be stored; None = nothing new.
    description: str | None = None
    work_type: str = ""
    # Why a "filtered" job was dropped, when the filter says ("requires German"); "" otherwise.
    reason: str = ""


class ScoringBudget:
    """At most `limit` scoring calls in a run, shared by the worker threads. With `key` (a task's
    country): at most `per_key` calls per key, and no call for a key that has `goal` matches (score
    >= `threshold`) already, counting `found` before the run and the calls in flight. No call starts
    after `seconds`."""

    def __init__(self, limit: int, *, per_key: int = 0, key: Callable[[ScoreTask], str] | None = None,
                 seconds: float = 0, clock: Callable[[], float] = time.monotonic, goal: int = 0,
                 found: Mapping[str, int] | None = None, threshold: float = 0,
                 is_match: Callable[[Mapping[str, Any]], bool] | None = None) -> None:
        self._left = max(0, limit)
        # What counts toward the goal; by default any score >= threshold.
        self._is_match = is_match or (lambda result: (result.get("score") or 0) >= threshold)
        self._key = key
        self._per_key = per_key
        self._goal = goal
        self._threshold = threshold
        self._taken: Counter[str] = Counter()
        self._in_flight: Counter[str] = Counter()
        self._found: Counter[str] = Counter(found or {})
        self._clock = clock
        self._deadline = clock() + seconds if seconds > 0 else None
        self._lock = threading.Lock()

    def _key_of(self, task: ScoreTask | None) -> str | None:
        return self._key(task) if self._key is not None and task is not None else None

    def _open(self, key: str | None) -> bool:
        if self._left <= 0 or (self._deadline is not None and self._clock() >= self._deadline):
            return False
        if key is None:
            return True
        if self._per_key and self._taken[key] >= self._per_key:
            return False
        return not self._goal or self._found[key] + self._in_flight[key] < self._goal

    def left(self, task: ScoreTask | None = None) -> bool:
        with self._lock:
            return self._open(self._key_of(task))

    def take(self, task: ScoreTask | None = None) -> bool:
        key = self._key_of(task)
        with self._lock:
            if not self._open(key):
                return False
            self._left -= 1
            if key is not None:
                self._taken[key] += 1
                self._in_flight[key] += 1
            return True

    def give_back(self, task: ScoreTask | None = None) -> None:
        key = self._key_of(task)
        with self._lock:
            self._left += 1
            if key is not None:
                self._taken[key] -= 1
                self._in_flight[key] -= 1

    def finish(self, task: ScoreTask | None, result: Mapping[str, Any]) -> None:
        """A call of `take` answered: a match counts toward its key's goal."""
        key = self._key_of(task)
        if key is None:
            return
        with self._lock:
            self._in_flight[key] -= 1
            if self._goal and self._is_match(result):
                self._found[key] += 1


def prepare_and_score(
    task: ScoreTask,
    *,
    budget: ScoringBudget,
    fetch: Callable[[str, str], DetailResult],
    reject: Callable[[str, str], str | None],
    score: Callable[[ScoreTask, str], dict],
) -> TaskOutcome:
    """Description (read if needed) → pre-filter → one scoring call from the run's budget.
    `reject(title, description)` returns why the job is dropped before scoring, or None."""
    if not budget.left(task):
        return TaskOutcome("deferred")
    description, work_type, fresh = task.description, "", None
    if task.needs_description:
        detail = fetch(task.url, task.title)
        if detail.status == "closed":
            return TaskOutcome("closed")
        if detail.status != "ok":
            return TaskOutcome("no_description")
        description, work_type, fresh = detail.description, detail.work_type, detail.description
    reason = reject(task.title, description)
    if reason is not None:
        return TaskOutcome("filtered", description=fresh, work_type=work_type, reason=reason)
    if not budget.take(task):
        return TaskOutcome("deferred", description=fresh, work_type=work_type)
    try:
        result = score(task, description)
    except BaseException:
        budget.give_back(task)              # an outage retry of this job may still score it
        raise
    budget.finish(task, result)
    return TaskOutcome("scored", result=result, description=fresh, work_type=work_type)
