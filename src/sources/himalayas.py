"""Himalayas remote jobs: https://himalayas.app/api (free, no key)."""

from __future__ import annotations

import re

import httpx

from .config import HimalayasConfig
from .http import get_json
from .models import Posting, from_epoch, html_to_text

SEARCH_URL = "https://himalayas.app/jobs/api/search"
_JOB_PATH = re.compile(r"/companies/([^/?#]+)/jobs/([^/?#]+)")
_MAX_COUNTRIES_SHOWN = 6


def _external_id(job: dict, guid: str) -> str:
    """'<company>/<job slug>': the slug alone repeats across companies ('senior-data-engineer')."""
    match = _JOB_PATH.search(guid)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    company = job.get("companySlug") or (job.get("companyName") or "").strip().lower().replace(" ", "-")
    return f"{company}/{guid.rstrip('/').rsplit('/', 1)[-1]}"


def _location(restrictions: tuple[str, ...], timezones: list) -> str:
    if restrictions:
        shown = ", ".join(restrictions[:_MAX_COUNTRIES_SHOWN])
        more = "…" if len(restrictions) > _MAX_COUNTRIES_SHOWN else ""
        return f"Remote ({shown}{more})"
    offsets = [t for t in timezones or [] if isinstance(t, int | float)]
    if offsets:
        return f"Remote (timezones UTC{min(offsets):+g} to UTC{max(offsets):+g})"
    return "Remote (worldwide)"


def parse(data: dict) -> list[Posting]:
    postings: list[Posting] = []
    for job in data.get("jobs") or []:
        guid = job.get("guid") or job.get("applicationLink") or ""
        if not guid or not job.get("title"):
            continue
        restrictions = tuple(job.get("locationRestrictions") or ())
        postings.append(Posting(
            source="himalayas",
            external_id=_external_id(job, guid),
            title=job["title"].strip(),
            company=(job.get("companyName") or "").strip(),
            location=_location(restrictions, job.get("timezoneRestrictions") or []),
            url=guid,
            apply_url=job.get("applicationLink") or guid,
            description=html_to_text(job.get("description") or job.get("excerpt")),
            posted_at=from_epoch(job.get("pubDate")),
            remote=True,
            location_restrictions=restrictions,
        ))
    return postings


async def fetch(client: httpx.AsyncClient, cfg: HimalayasConfig) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for query in cfg.queries:
        for page in range(1, cfg.max_pages + 1):
            # Pages can be short; only an empty one is the end (himalayas.app/api).
            batch = parse(await get_json(client, SEARCH_URL, {"q": query, "country": cfg.country,
                                                               "sort": "recent", "page": page}))
            if not batch:
                break
            for p in batch:
                seen.setdefault(p.job_id, p)
    return list(seen.values())
