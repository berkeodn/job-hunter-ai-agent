"""Which unscored jobs get a run's limited scoring calls first, and the order they are sent in.

Scoring order: jobs abroad (EU, UK, US, Canada, UAE, Qatar and Europe-wide) before remote-anywhere,
unknown places, Türkiye, and last Greece / Eastern Europe (not targets); then the newest. No source
takes more than its share of the run while jobs from other sources wait, so the smaller sources
are not crowded out by LinkedIn. Telegram sends the jobs in Türkiye after all the others.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from src.applicant.salary.regions import place_region
from src.db.models import Job
from src.matcher.uk_sponsors import is_uk_sponsor
from src.sources.filters import names_turkey, unwanted_place, visa_signal

NOT_TARGET = "not_target"
# Titles ranked first within a country (with the profile's preferred_roles), whole words.
_WANTED_TITLES = ("ai engineer", "data engineer", "machine learning engineer", "ml engineer", "mlops", "llm",
                  "genai", "generative ai", "analytics engineer", "yapay zeka mühendisi", "veri mühendisi")
_SENIOR_TITLE = re.compile(r"(?i)(?<!\w)(lead|head|manager|director|architect|vp)(?!\w)")
_VISA_RANK = {True: 0, None: 1, False: 2}
# Salary regions that are part of one country for the per-country limits.
_SAME_COUNTRY = {"us_high_cost": "us", "uk_london": "uk"}
_EUROPE_WIDE = re.compile(r"(?i)(?<!\w)(europe|european union|eu|eea|emea)(?!\w)")
_REMOTE = re.compile(r"(?i)(?<!\w)(remote|anywhere|worldwide|global|distributed|work from home)(?!\w)")


def region_tier(location: str) -> int:
    """0 EU / UK / US / Canada / UAE / Qatar or Europe-wide, 1 remote anywhere, 2 unknown, 3 Türkiye,
    4 Greece or Eastern Europe only."""
    where = location or ""
    if names_turkey(where):
        return 3
    if place_region(where) or _EUROPE_WIDE.search(where):
        return 0
    if unwanted_place(where):
        return 4
    return 1 if _REMOTE.search(where) else 2


def country_of(location: str) -> str:
    """The country a run's per-country limits count a job under: a country ("germany", "us", "turkey"),
    "europe" (Europe-wide), "remote" (remote anywhere), "unknown", or NOT_TARGET (Greece / Eastern Europe)."""
    where = location or ""
    if names_turkey(where):
        return "turkey"
    region = place_region(where)
    if region:
        return _SAME_COUNTRY.get(region, region)
    if _EUROPE_WIDE.search(where):
        return "europe"
    if unwanted_place(where):
        return NOT_TARGET
    return "remote" if _REMOTE.search(where) else "unknown"


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _newest_first(job: Job) -> float:
    # Not saved yet (no created_at): found in this run, so the newest.
    return -_as_utc(job.created_at).timestamp() if job.created_at else -math.inf


def _priority(job: Job) -> tuple[int, float]:
    return (region_tier(job.location or ""), _newest_first(job))


def notify_order(job: Job) -> tuple[bool, float]:
    """Sort key for Telegram: jobs in Türkiye after all the others, each part by score."""
    return (names_turkey(job.location or ""), -(job.match_score or 0))


def pick_for_scoring(jobs: list[Job], limit: int, max_share: float) -> list[Job]:
    """At most `limit` jobs in scoring order; a source gets at most `max_share` of `limit` while
    jobs of other sources are waiting, and any slots left over go on in priority order."""
    ordered = sorted(jobs, key=_priority)
    per_source_cap = limit if max_share >= 1 else max(1, math.ceil(limit * max_share))
    picked: list[Job] = []
    waiting: list[Job] = []
    taken: Counter[str] = Counter()
    for job in ordered:
        if len(picked) == limit:
            break
        source = job.source or "linkedin"
        if taken[source] < per_source_cap:
            taken[source] += 1
            picked.append(job)
        else:
            waiting.append(job)
    picked.extend(waiting[: limit - len(picked)])
    return sorted(picked, key=_priority)


def _visa(job: Job, sponsors: frozenset[str]) -> bool | None:
    """What the posting says about sponsorship; a UK job silent on it counts as an offer when the
    company is a licensed Skilled Worker sponsor (uk_sponsors.py)."""
    said = visa_signal(job.description or "")
    if said is None and sponsors and country_of(job.location or "") == "uk" and is_uk_sponsor(job.company or "", sponsors):
        return True
    return said


def _is_linkedin(job: Job) -> bool:
    return (job.source or "linkedin") == "linkedin"  # rows from before sources were kept are LinkedIn's


def relevance(job: Job, preferred: Iterable[str] = (),
              sponsors: frozenset[str] = frozenset()) -> tuple[int, int, int, int, float]:
    """Sort key within a country, before any scoring: a posting that offers visa sponsorship or
    relocation first (one that rules it out last), then the other sources before LinkedIn, then a
    wanted title (`preferred` roles and close ones), then a title below lead / head / manager level,
    then the newest. The other sources bring a few dozen jobs a day against LinkedIn's thousands, and
    were a match three times as often (16% against 5%, 2026-12-03/05); ranked on equal terms, LinkedIn
    took 89% of the scoring calls while theirs waited (owner, 2026-12-05)."""
    title = (job.title or "").lower()
    terms = (*_WANTED_TITLES, *(p.lower() for p in preferred))
    wanted = any(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", title) for term in terms)
    return (_VISA_RANK[_visa(job, sponsors)], 1 if _is_linkedin(job) else 0, 0 if wanted else 1,
            1 if _SENIOR_TITLE.search(title) else 0, _newest_first(job))


def pick_per_country(jobs: list[Job], picks_per_country: int, *, order: Callable[[Job], Any] = _newest_first,
                     skip: Collection[str] = frozenset()) -> list[Job]:
    """At most `picks_per_country` jobs of each country, first by `order` within it, and the countries
    take turns: every country's first job, then every country's second, ... Countries in `skip` and
    places that are not targets are left out."""
    by_country: dict[str, list[Job]] = {}
    for job in jobs:
        country = country_of(job.location or "")
        if country != NOT_TARGET and country not in skip:
            by_country.setdefault(country, []).append(job)
    ranked = [(rank, region_tier(job.location or ""), order(job), job)
              for group in by_country.values()
              for rank, job in enumerate(sorted(group, key=order)[:picks_per_country])]
    ranked.sort(key=lambda item: item[:3])
    return [job for *_, job in ranked]


def split_stale(jobs: list[Job], *, now: datetime, max_age_days: int) -> tuple[list[Job], list[Job]]:
    """(still worth scoring, found more than `max_age_days` ago); 0 days = nothing goes stale."""
    if max_age_days <= 0:
        return list(jobs), []
    cutoff = now - timedelta(days=max_age_days)
    stale = [j for j in jobs if j.created_at and _as_utc(j.created_at) < cutoff]
    return [j for j in jobs if j not in stale], stale
