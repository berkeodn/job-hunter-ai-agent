"""What the score stage did with each job it was given, for the run summary (src/run_summary.py).

A job comes from this run (new) or was left unscored by an earlier run. It ends the stage scored,
dropped on reading its posting (description filter, closed posting), or waiting. A waiting job has one
reason, checked in this order: its LinkedIn page did not open, its country reached the per-run cap,
its country has its matches for the day, it is outside the target countries, or the run's limit (jobs
or minutes) came first. The owner approved this run summary on 2026-12-12.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from src.db.models import Job
from src.matcher.priority import NOT_TARGET, country_of


@dataclass(frozen=True)
class OriginReport:
    scored: int = 0
    dropped: int = 0            # on reading the posting
    unreadable: int = 0         # waits: its LinkedIn page did not open
    capped: tuple[tuple[str, int], ...] = ()   # waits: (country, jobs) for countries at their per-run cap
    day_full: int = 0           # waits: its country has its matches for the day
    off_target: int = 0         # waits: outside the target countries (dropped once too old)
    not_reached: int = 0        # waits: the run's limit came first
    expired: int = 0            # earlier jobs dropped as too old, before the stage

    @property
    def waiting(self) -> int:
        return (self.unreadable + sum(count for _, count in self.capped) + self.day_full + self.off_target
                + self.not_reached)


@dataclass(frozen=True)
class ScoreReport:
    new: OriginReport = field(default_factory=OriginReport)
    earlier: OriginReport = field(default_factory=OriginReport)

    @property
    def scored(self) -> int:
        return self.new.scored + self.earlier.scored


def _wait_reason(job: Job, country: str, unreadable_urls: frozenset[str], capped: frozenset[str],
                 full: frozenset[str]) -> str:
    if job.url and job.url in unreadable_urls:
        return "unreadable"
    if country in capped:
        return "capped"
    if country in full:
        return "day_full"
    return "off_target" if country == NOT_TARGET else "not_reached"


def origin_report(jobs: Iterable[Job], *, unreadable_urls: frozenset[str] = frozenset(),
                  capped: frozenset[str] = frozenset(), full: frozenset[str] = frozenset(),
                  expired: int = 0) -> OriginReport:
    """Count `jobs` (one origin, as the stage left them) by outcome and, for those that wait, by reason."""
    counts: Counter[str] = Counter()
    capped_jobs: Counter[str] = Counter()
    for job in jobs:
        if job.match_score is not None:
            counts["scored"] += 1
        elif job.passed_prefilter is False:
            counts["dropped"] += 1
        else:
            country = country_of(job.location or "")
            reason = _wait_reason(job, country, unreadable_urls, capped, full)
            counts[reason] += 1
            capped_jobs[country] += reason == "capped"
    return OriginReport(
        scored=counts["scored"], dropped=counts["dropped"], unreadable=counts["unreadable"],
        capped=tuple((country, n) for country, n in capped_jobs.most_common() if n), day_full=counts["day_full"],
        off_target=counts["off_target"], not_reached=counts["not_reached"], expired=expired,
    )
