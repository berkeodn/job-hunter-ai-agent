"""Jobicy remote jobs: https://jobicy.com/api/jobs (free, no key; credit Jobicy, poll at most
hourly). Every job is remote; jobGeo says where the employer hires ("USA", "Europe", "Anywhere")."""

from __future__ import annotations

import html

import httpx

from .config import JobicyConfig
from .http import get_json
from .models import Posting, from_iso, html_to_text

API_URL = "https://jobicy.com/api/jobs"


def _salary(job: dict) -> str:
    low, high = job.get("salaryMin"), job.get("salaryMax")
    if not low and not high:
        return ""
    span = "-".join(str(v) for v in (low, high) if v)
    return f"Salary: {span} {job.get('salaryCurrency') or ''} {job.get('salaryPeriod') or ''}".rstrip()


def _posting(job: dict) -> Posting | None:
    if not job.get("id") or not job.get("jobTitle"):
        return None
    url = job.get("url") or ""
    description = "\n".join(part for part in (html_to_text(job.get("jobDescription")), _salary(job)) if part)
    return Posting(
        source="jobicy",
        external_id=str(job["id"]),
        title=html.unescape(job["jobTitle"]).strip(),
        company=html.unescape(job.get("companyName") or "").strip(),
        location=(job.get("jobGeo") or "").strip(),
        url=url,
        apply_url=url,
        description=description,
        posted_at=from_iso(job.get("pubDate")),
        remote=True,
    )


def parse(data: dict) -> list[Posting]:
    jobs = data.get("jobs") if isinstance(data, dict) else None
    postings = (_posting(job) for job in jobs or [] if isinstance(job, dict))
    return [p for p in postings if p]


def queries(cfg: JobicyConfig) -> list[dict[str, str | int]]:
    """One search per tag, then one for the industries in all the regions (comma-separated)."""
    by_tag = [{"count": cfg.count, "tag": tag} for tag in cfg.tags]
    by_region = [{"count": cfg.count, "geo": ",".join(cfg.geos), "industry": ",".join(cfg.industries)}]
    return by_tag + (by_region if cfg.geos and cfg.industries else [])


async def _pages(client: httpx.AsyncClient, params: dict[str, str | int], max_pages: int) -> list[Posting]:
    """A search and its next pages: the cursor goes with the same filters (jobicy.com docs)."""
    postings: list[Posting] = []
    cursor = None
    for _ in range(max_pages):
        data = await get_json(client, API_URL, {**params, "cursor": cursor} if cursor else params)
        # "No jobs found" comes back as a JSON body without "jobs": parse() returns [].
        postings.extend(parse(data))
        cursor = data.get("nextCursor") if isinstance(data, dict) else None
        if not cursor:
            break
    return postings


async def fetch(client: httpx.AsyncClient, cfg: JobicyConfig) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for params in queries(cfg):
        for p in await _pages(client, params, cfg.max_pages):
            seen.setdefault(p.job_id, p)
    return list(seen.values())
