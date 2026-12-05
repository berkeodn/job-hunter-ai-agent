"""Fetch every enabled source, keep postings the owner can take, store them as Job rows."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from src.db.models import Job
from src.matcher.profile import Profile, is_blacklisted

from . import (
    arbeitnow,
    ats,
    himalayas,
    hn,
    jobicy,
    jobspresso,
    jobspy_boards,
    landingjobs,
    relocateme,
    remoteok,
    remotive,
    weworkremotely,
    workingnomads,
)
from .config import SourcesConfig
from .filters import assess_location, has_deal_breaker, is_recent, title_matches
from .http import new_client
from .models import Posting

logger = logging.getLogger(__name__)

Fetcher = Callable[[httpx.AsyncClient, SourcesConfig], Awaitable[list[Posting]]]
_MAX_DESCRIPTION = 20_000
_IN_CHUNK = 500  # SQLite bound-parameter limit is 999


def default_fetchers(cfg: SourcesConfig, include_disabled: bool = False) -> dict[str, Fetcher]:
    """The enabled sources' fetchers (every source's with include_disabled, for the probe)."""
    table: dict[str, tuple[bool, Fetcher]] = {
        "himalayas": (cfg.himalayas.enabled, lambda c, s: himalayas.fetch(c, s.himalayas)),
        "remotive": (cfg.remotive.enabled, lambda c, s: remotive.fetch(c, s.remotive)),
        "arbeitnow": (cfg.arbeitnow.enabled, lambda c, s: arbeitnow.fetch(c, s.arbeitnow)),
        "weworkremotely": (cfg.weworkremotely.enabled, lambda c, s: weworkremotely.fetch(c, s.weworkremotely)),
        "jobicy": (cfg.jobicy.enabled, lambda c, s: jobicy.fetch(c, s.jobicy)),
        "landingjobs": (cfg.landingjobs.enabled, lambda c, s: landingjobs.fetch(c, s.landingjobs)),
        "relocateme": (
            cfg.relocateme.enabled, lambda c, s: relocateme.fetch(c, s.relocateme, s.title_patterns),
        ),
        "hn": (cfg.hn.enabled, lambda c, s: hn.fetch(c, s.hn)),
        "ats": (cfg.ats.enabled, lambda c, s: ats.fetch(c, s.ats)),
        "remoteok": (cfg.remoteok.enabled, lambda c, s: remoteok.fetch(c, s.remoteok)),
        "indeed": (cfg.indeed.enabled, lambda c, s: jobspy_boards.fetch(c, s.indeed, site="indeed")),
        "bayt": (cfg.bayt.enabled, lambda c, s: jobspy_boards.fetch(c, s.bayt, site="bayt")),
        "workingnomads": (cfg.workingnomads.enabled, lambda c, s: workingnomads.fetch(c, s.workingnomads)),
        "jobspresso": (
            cfg.jobspresso.enabled, lambda c, s: jobspresso.fetch(c, s.jobspresso, s.title_patterns),
        ),
    }
    return {name: fn for name, (enabled, fn) in table.items() if enabled or include_disabled}


def _known_job_ids(session: Session, ids: list[str]) -> set[str]:
    known: set[str] = set()
    for i in range(0, len(ids), _IN_CHUNK):
        chunk = ids[i : i + _IN_CHUNK]
        known.update(r[0] for r in session.query(Job.job_id).filter(Job.job_id.in_(chunk)).all())
    return known


def drop_reason(p: Posting, profile: Profile, cfg: SourcesConfig, now: datetime) -> str | None:
    """Why a posting is not kept, the first check it fails; None when it is kept."""
    if not title_matches(p.title, cfg.title_patterns):
        return "title"
    # Deal-breakers on the title only: long ATS descriptions mention "Director" etc. everywhere.
    if has_deal_breaker(p.title, (*profile.deal_breakers, *cfg.title_deal_breakers)):
        return "deal-breaker in title"
    if is_blacklisted(p.company, profile):
        return "blacklisted company"
    if not is_recent(p.posted_at, cfg.max_posting_age_days, now):
        return f"older than {cfg.max_posting_age_days} days"
    verdict = assess_location(p)
    return None if verdict.keep else f"location: {verdict.reason}"


def _wanted(p: Posting, profile: Profile, cfg: SourcesConfig, now: datetime) -> bool:
    return drop_reason(p, profile, cfg, now) is None


def _to_job(p: Posting) -> Job:
    return Job(
        job_id=p.job_id,
        title=p.title[:256],
        company=(p.company or "?")[:256],
        location=p.location[:256],
        url=p.url[:512],
        apply_url=(p.apply_url or p.url)[:512],
        description=p.description[:_MAX_DESCRIPTION],
        posted_time=p.posted_at.date().isoformat() if p.posted_at else "",
        work_type="Remote" if p.remote else "",
        source=p.source,
        passed_prefilter=True,
    )


def _select_new(session: Session, postings: list[Posting], profile: Profile, cfg: SourcesConfig,
                now: datetime, taken: set[str]) -> tuple[list[Posting], int]:
    wanted = {p.job_id: p for p in postings if p.job_id not in taken and _wanted(p, profile, cfg, now)}
    known = _known_job_ids(session, list(wanted))
    fresh = [p for jid, p in wanted.items() if jid not in known]
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    fresh.sort(key=lambda p: p.posted_at or oldest, reverse=True)
    return fresh[: cfg.max_new_per_source], max(0, len(fresh) - cfg.max_new_per_source)


async def collect_from_sources(
    session: Session,
    profile: Profile,
    cfg: SourcesConfig,
    *,
    fetchers: dict[str, Fetcher] | None = None,
    now: datetime | None = None,
) -> tuple[list[Job], dict[str, dict]]:
    """New, wanted postings from every source as committed Job rows, plus per-source stats."""
    now = now or datetime.now(timezone.utc)
    fetchers = default_fetchers(cfg) if fetchers is None else fetchers
    jobs: list[Job] = []
    stats: dict[str, dict] = {}
    taken: set[str] = set()
    async with new_client() as client:
        for name, fetch in fetchers.items():
            try:
                postings = await fetch(client, cfg)
            except Exception as exc:  # one broken source must not stop the run
                logger.error("Source %s failed: %s", name, exc)
                stats[name] = {"fetched": 0, "new": 0, "capped": 0, "error": str(exc)[:200]}
                continue
            selected, capped = _select_new(session, postings, profile, cfg, now, taken)
            new_jobs = [_to_job(p) for p in selected]
            session.add_all(new_jobs)
            session.commit()
            taken.update(p.job_id for p in selected)
            jobs.extend(new_jobs)
            stats[name] = {"fetched": len(postings), "new": len(new_jobs), "capped": capped}
            logger.info("Source %s: %d fetched, %d new kept, %d over cap", name, len(postings), len(new_jobs), capped)
    return jobs, stats
