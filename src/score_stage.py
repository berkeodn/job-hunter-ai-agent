"""Stage 4: score the run's best unscored jobs.

With per-country limits (the default), _plan skips countries that had matches_per_country_day
matches in the last 24 hours, reads the LinkedIn pages of each country's best candidates first
(relevance: visa or relocation offered, other sources before LinkedIn, wanted title, level, newest), and the countries take
turns; a country stops once its day is full or after scoring_per_country calls. Without them,
pick_for_scoring decides (scoring order, source shares). Each job then goes through
prepare_and_score in a worker thread (LinkedIn page if still unread → description pre-filter →
scoring call); results are saved here, in the calling thread.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any

import httpx

from config import settings
from src.db.models import Job
from src.matcher.batch import ScoreTask, score_concurrently
from src.matcher.eligibility import TAKEABLE
from src.matcher.gemini import score_job
from src.matcher.prepare import ScoringBudget, TaskOutcome, prepare_and_score
from src.matcher.priority import (
    country_of,
    pick_for_scoring,
    pick_per_country,
    relevance,
    split_stale,
)
from src.matcher.profile import Profile, passes_prefilter
from src.matcher.requirements import hard_requirement
from src.matcher.uk_sponsors import load_sponsors
from src.notifier.telegram import send_alert
from src.score_report import ScoreReport, origin_report
from src.scraper.linkedin_detail import DetailResult, fetch_detail
from src.scraper.pacing import Pacer

logger = logging.getLogger(__name__)

_PAGE_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# This many LinkedIn pages unreadable and none read: LinkedIn is blocking us or changed the page.
_UNREADABLE_ALERT_MIN = 10
# With a country limit, each country gets this many picks per scoring call it may make: some picks
# fail the description pre-filter (no call) and the next one of that country takes the slot.
_PICKS_PER_CALL = 3
# Pages read before ranking, per country: the matches it still needs today and this many more.
_READ_AHEAD_EXTRA = 2
_DAY = timedelta(hours=24)


def expire_unscored(session, retries: list[Job]) -> list[Job]:
    """Leftovers not scored within `unscored_max_age_days` are dropped, not scored late."""
    keep, stale = split_stale(retries, now=datetime.now(timezone.utc), max_age_days=settings.unscored_max_age_days)
    for job in stale:
        job.notified = True
        job.match_score = -1.0
        job.rejection_reason = f"Not scored within {settings.unscored_max_age_days} days"
    if stale:
        session.commit()
        logger.info("Dropped %d unscored jobs older than %d days", len(stale), settings.unscored_max_age_days)
    return keep


def drop_other_roles(session, retries: list[Job], profile: Profile) -> list[Job]:
    """Jobs left unscored by earlier runs whose title is no longer wanted are not scored."""
    keep = [job for job in retries if passes_prefilter(job.title or "", "", profile)]
    kept_ids = {id(job) for job in keep}
    dropped = [job for job in retries if id(job) not in kept_ids]
    for job in dropped:
        job.passed_prefilter = False
    if dropped:
        session.commit()
        logger.info("Dropped %d unscored jobs outside the target roles", len(dropped))
    return keep


def save_score(session, job: Job, result: dict) -> None:
    job.match_score = result["score"]
    job.match_reasons = json.dumps(result["reasons"])
    job.missing_skills = json.dumps(result["missing_skills"])
    job.rejection_reason = result.get("rejection_reason", "")
    job.eligibility = result.get("eligibility") or None
    job.scored_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.commit()


def needs_description(job: Job) -> bool:
    """A LinkedIn job saved from its search card only (or whose page could not be read before)."""
    return (job.source or "linkedin") == "linkedin" and not job.description and bool(job.url)


def _task(index: int, job: Job) -> ScoreTask:
    return ScoreTask(index, job.title, job.company, job.location or "", job.description or "",
                     url=job.url or "", needs_description=needs_description(job), source=job.source or "")


def _page_reader(client: httpx.Client) -> Callable[[str, str], DetailResult]:
    """fetch_detail paced for all workers together, and remembered per URL: a job tried again
    after a scoring outage does not read its page twice."""
    pacer = Pacer(settings.scrape_delay_min, settings.scrape_delay_max)
    seen: dict[str, DetailResult] = {}
    lock = threading.Lock()

    def read(url: str, title: str) -> DetailResult:
        with lock:
            if url in seen:
                return seen[url]
        result = fetch_detail(client, url, title, pacer=pacer, retries=settings.linkedin_retries,
                              retry_wait=settings.linkedin_retry_wait_s)
        with lock:
            seen[url] = result
        return result

    return read


def _rejecter(profile: Profile) -> Callable[[str, str], str | None]:
    def reject(title: str, description: str) -> str | None:
        if not passes_prefilter(title, description, profile):
            return ""                       # keyword pre-filter: no reason kept, as before
        return hard_requirement(title, description)

    return reject


def _worker(profile: Profile, budget: ScoringBudget, read: Callable[[str, str], DetailResult]):
    reject = _rejecter(profile)

    def score(task: ScoreTask, description: str) -> dict:
        return score_job(profile=profile, title=task.title, company=task.company, location=task.location,
                         description=description, source=task.source)

    return lambda task: prepare_and_score(task, budget=budget, fetch=read, reject=reject, score=score)


def _apply(session, job: Job, outcome: TaskOutcome) -> None:
    if outcome.description is not None:
        job.description = outcome.description
        job.work_type = outcome.work_type or job.work_type
    if outcome.status == "scored" and outcome.result is not None:
        save_score(session, job, outcome.result)
        return
    if outcome.status == "filtered":
        job.passed_prefilter = False
        if outcome.reason:
            job.rejection_reason = f"Filtered: {outcome.reason}"
            logger.info("Filtered before scoring (%s): %s @ %s", outcome.reason, job.title, job.company)
    elif outcome.status == "closed":
        job.passed_prefilter = False
        job.rejection_reason = "Posting closed on LinkedIn"
    session.commit()


def _report(counts: Counter[str], pages_read: int, unavailable: str | None, left: int) -> None:
    logger.info(
        "Score stage: %d scored, %d dropped by description filter, %d closed, %d without a readable "
        "LinkedIn page, %d deferred; %d LinkedIn pages read",
        counts["scored"], counts["filtered"], counts["closed"], counts["no_description"], counts["deferred"],
        pages_read,
    )
    if counts["no_description"] >= _UNREADABLE_ALERT_MIN and pages_read == 0:
        send_alert(f"⚠️ No LinkedIn job page could be read this run ({counts['no_description']} tried): "
                   "LinkedIn may be blocking the runner or changed its page. Those jobs wait for the next run.")
    if unavailable:
        logger.warning("Scoring models unavailable (%s) — %d jobs left for next run", unavailable, left)
        send_alert(
            "⚠️ AI scoring stopped for this run: the scoring models stayed busy for minutes or "
            f"are out of their free daily quota.\n\n{left} jobs stay unscored and are retried next run."
        )


def is_takeable_match(result: Mapping[str, Any]) -> bool:
    """A match the owner can take: score >= score_threshold and visa offered, remote or in Türkiye."""
    return (result.get("score") or 0) >= settings.score_threshold and result.get("eligibility") in TAKEABLE


def recent_matches(session, now: datetime) -> Counter[str]:
    """Matches the owner can take (is_takeable_match) scored in the last 24 hours, per country: a
    match abroad that does not mention a visa does not fill a country's day."""
    since = (now - _DAY).astimezone(timezone.utc).replace(tzinfo=None)
    rows = (session.query(Job.location)
            .filter(Job.match_score >= settings.score_threshold, Job.scored_at >= since,
                    Job.eligibility.in_(TAKEABLE)).all())
    return Counter(country_of(location or "") for (location,) in rows)


def _read_outcome(task: ScoreTask, detail: DetailResult, reject: Callable[[str, str], str | None]) -> TaskOutcome:
    if detail.status == "closed":
        return TaskOutcome("closed")
    if detail.status != "ok":
        return TaskOutcome("no_description")
    reason = reject(task.title, detail.description)
    return TaskOutcome("filtered" if reason is not None else "deferred", description=detail.description,
                       work_type=detail.work_type, reason=reason or "")


def _read_ahead(session, jobs: list[Job], read: Callable[[str, str], DetailResult],
                reject: Callable[[str, str], str | None]) -> None:
    """Read the LinkedIn pages of `jobs` before they are ranked (no scoring call): the description
    pre-filter drops some, and the rest are ranked with what the page says (visa, relocation)."""
    tasks = [_task(i, job) for i, job in enumerate(jobs) if needs_description(job)]
    if not tasks:
        return
    with ThreadPoolExecutor(max_workers=settings.scoring_concurrency) as pool:
        outcomes = list(pool.map(lambda task: _read_outcome(task, read(task.url, task.title), reject), tasks))
    for task, outcome in zip(tasks, outcomes):
        _apply(session, jobs[task.index], outcome)
    statuses = Counter(outcome.status for outcome in outcomes)
    logger.info("Read %d LinkedIn pages before ranking: %d filtered, %d closed, %d unreadable", len(tasks),
                statuses["filtered"], statuses["closed"], statuses["no_description"])


def _uk_sponsors(queue: list[Job], client: httpx.Client) -> frozenset[str]:
    """The UK sponsor register, read only when it can change the order (a UK job waits)."""
    if not settings.uk_sponsor_register or settings.scoring_per_country <= 0:
        return frozenset()
    if not any(country_of(job.location or "") == "uk" for job in queue):
        return frozenset()
    return load_sponsors(client)


def _plan(session, profile: Profile, queue: list[Job], read: Callable[[str, str], DetailResult],
          sponsors: frozenset[str] = frozenset()) -> tuple[list[Job], ScoringBudget]:
    """The jobs to try, in order, and the run's scoring budget (see the settings it reads)."""
    started = time.monotonic()
    limit, per_country, goal = settings.gemini_max_per_run, settings.scoring_per_country, \
        settings.matches_per_country_day
    if per_country <= 0:
        chosen = pick_for_scoring(queue, limit + math.ceil(limit * settings.scoring_overshoot),
                                  settings.scoring_source_share)
        return chosen, ScoringBudget(limit, seconds=settings.scoring_time_budget_s)
    found = recent_matches(session, datetime.now(timezone.utc)) if goal > 0 else Counter()
    full = {country for country, count in found.items() if count >= goal > 0}
    rank = partial(relevance, preferred=profile.preferred_roles, sponsors=sponsors)
    ahead = min(per_country, goal + _READ_AHEAD_EXTRA) if goal > 0 else per_country
    _read_ahead(session, pick_per_country(queue, ahead, order=rank, skip=full), read, _rejecter(profile))
    still_open = [job for job in queue if job.passed_prefilter is not False]
    chosen = pick_per_country(still_open, per_country * _PICKS_PER_CALL, order=rank, skip=full)
    seconds = settings.scoring_time_budget_s
    budget = ScoringBudget(limit, per_key=per_country, key=lambda task: country_of(task.location),
                           seconds=max(1.0, seconds - (time.monotonic() - started)) if seconds > 0 else 0,
                           goal=goal, found=found, threshold=settings.score_threshold, is_match=is_takeable_match)
    return chosen, budget


def _noting_failures(read: Callable[[str, str], DetailResult], failed: set[str]) -> Callable[[str, str], DetailResult]:
    """`read`, remembering the addresses whose page did not open (they wait for the next run)."""
    def noted(url: str, title: str) -> DetailResult:
        detail = read(url, title)
        if detail.status not in ("ok", "closed"):
            failed.add(url)
        return detail

    return noted


def _stage_report(session, earlier: list[Job], new: list[Job], failed: set[str], expired: int) -> ScoreReport:
    """What became of each job, by origin, with the reason each waiting one waits."""
    per_country, goal = settings.scoring_per_country, settings.matches_per_country_day
    scored = Counter(country_of(job.location or "") for job in earlier + new if job.match_score is not None)
    capped = frozenset(c for c, n in scored.items() if per_country > 0 and n >= per_country)
    found = recent_matches(session, datetime.now(timezone.utc)) if per_country > 0 and goal > 0 else Counter()
    full = frozenset(c for c, n in found.items() if n >= goal > 0)
    context = {"unreadable_urls": frozenset(failed), "capped": capped, "full": full}
    return ScoreReport(new=origin_report(new, **context), earlier=origin_report(earlier, expired=expired, **context))


def score_stage(session, profile: Profile, retries: list[Job], candidates: list[Job]) -> ScoreReport:
    """Score the run's best jobs in parallel (priority.py decides which); reports what became of each."""
    earlier = expire_unscored(session, retries)
    queue = [j for j in earlier + candidates if j.match_score is None]
    limit = settings.gemini_max_per_run
    counts: Counter[str] = Counter()
    pages_read = 0
    failed: set[str] = set()
    with httpx.Client(timeout=_PAGE_TIMEOUT) as client:
        read = _noting_failures(_page_reader(client), failed)
        chosen, budget = _plan(session, profile, queue, read, _uk_sponsors(queue, client))
        tasks = [_task(i, j) for i, j in enumerate(chosen)]
        logger.info(
            "Scoring up to %d of %d jobs (%d picked, %d to read on LinkedIn first; %d at a time)",
            limit, len(queue), len(chosen), sum(t.needs_description for t in tasks), settings.scoring_concurrency,
        )

        def save(task: ScoreTask, outcome: TaskOutcome) -> None:
            nonlocal pages_read
            counts[outcome.status] += 1
            pages_read += task.needs_description and outcome.description is not None
            _apply(session, chosen[task.index], outcome)
            if outcome.status == "scored" and outcome.result is not None:
                logger.info("Scored [%d/%d] %s: %s @ %s", counts["scored"], min(limit, len(chosen)),
                            outcome.result["score"], task.title, task.company)

        unavailable = score_concurrently(
            tasks, _worker(profile, budget, read), workers=settings.scoring_concurrency,
            on_result=save, outage_waits=settings.scoring_outage_waits_s,
        )
    left = len(queue) - counts["scored"] - counts["filtered"] - counts["closed"]
    _report(counts, pages_read, unavailable, left)
    queued = {id(job) for job in queue}
    return _stage_report(session, [j for j in earlier if id(j) in queued], [j for j in candidates if id(j) in queued],
                         failed, expired=len(retries) - len(earlier))
