"""How many jobs of each country go to Telegram in one run.

A run sends at most `notify_per_country` jobs per country (priority.country_of): its matches first,
best score first, then eliminated jobs in the slots left. Matches abroad whose posting says nothing
about a visa ("relocation_unclear") and remote matches whose posting does not say it takes people in
Türkiye ("remote_unclear") are capped apart: at most `notify_unclear_per_country_day` per country in
24 hours (cap_unclear). Matches held back this way (or by a cancelled run) are found
again by carried_over and compete in the next runs, while they are fresh.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_

from config import settings
from src.db.models import Job
from src.matcher.priority import country_of

# Apply statuses of a job nobody pressed anything for yet.
_UNTOUCHED = ("", "not_applied")
UNCLEAR = frozenset({"relocation_unclear", "remote_unclear"})
_DAY = timedelta(hours=24)


def _best_first(jobs: list[Job]) -> list[Job]:
    return sorted(jobs, key=lambda job: -(job.match_score or 0))


def per_country_quota(matches: list[Job], eliminated: list[Job], per_country: int) -> tuple[list[Job], list[Job]]:
    """(matches to send, eliminated to show), each best score first; 0 = no limit."""
    if per_country <= 0:
        return _best_first(matches), _best_first(eliminated)
    used: Counter[str] = Counter()

    def take(jobs: list[Job]) -> list[Job]:
        chosen = []
        for job in _best_first(jobs):
            country = country_of(job.location or "")
            if used[country] < per_country:
                used[country] += 1
                chosen.append(job)
        return chosen

    return take(matches), take(eliminated)


def _naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment


def carried_over(session, *, now: datetime, days: int, threshold: float, exclude: list[Job]) -> list[Job]:
    """Matches found in the last `days` days that never went out and nobody acted on, best first;
    none whose title and company were sent already, nor any in `exclude` (this run's own)."""
    if days <= 0:
        return []
    found_after = _naive_utc(now - timedelta(days=days))
    held = (
        session.query(Job)
        .filter(Job.match_score >= threshold, Job.created_at >= found_after,
                or_(Job.notified.is_(False), Job.notified.is_(None)),
                or_(Job.apply_status.is_(None), Job.apply_status.in_(_UNTOUCHED)))
        .order_by(Job.match_score.desc())
        .all()
    )
    sent_after = _naive_utc(now - timedelta(days=settings.dedup_days))
    sent = {(title.strip().lower(), company.strip().lower()) for title, company in
            session.query(Job.title, Job.company).filter(Job.notified.is_(True), Job.created_at >= sent_after)}
    skip = {id(job) for job in exclude}
    chosen: list[Job] = []
    for job in held:
        pair = ((job.title or "").strip().lower(), (job.company or "").strip().lower())
        if id(job) not in skip and pair not in sent:
            sent.add(pair)           # two held copies of one posting: the best goes, once
            chosen.append(job)
    return chosen


def unclear_sent(session, *, now: datetime, threshold: float) -> Counter[str]:
    """Unclear matches (no visa word, or remote without Türkiye) sent to Telegram in the last 24
    hours, per country."""
    since = _naive_utc(now - _DAY)
    rows = (session.query(Job.location)
            .filter(Job.eligibility.in_(UNCLEAR), Job.match_score >= threshold, Job.notified_at >= since).all())
    return Counter(country_of(location or "") for (location,) in rows)


def cap_unclear(matches: list[Job], *, already: Counter[str], per_country: int) -> tuple[list[Job], list[Job]]:
    """(matches to send, unclear ones held back): every other match goes; of the unclear ones, the
    best of each country while the country has fewer than `per_country` sent today. 0 = no limit."""
    if per_country <= 0:
        return matches, []
    used = Counter(already)
    keep: set[int] = set()
    for job in _best_first([j for j in matches if j.eligibility in UNCLEAR]):
        country = country_of(job.location or "")
        if used[country] < per_country:
            used[country] += 1
            keep.add(id(job))
    sent = [j for j in matches if j.eligibility not in UNCLEAR or id(j) in keep]
    held = _best_first([j for j in matches if j.eligibility in UNCLEAR and id(j) not in keep])
    return sent, held
