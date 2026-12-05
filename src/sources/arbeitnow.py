"""Arbeitnow (Germany / EU): https://www.arbeitnow.com/blog/job-board-api (free, no key)."""

from __future__ import annotations

import httpx

from .config import ArbeitnowConfig
from .http import get_json
from .filters import visa_signal
from .models import Posting, from_epoch, html_to_text

API_URL = "https://www.arbeitnow.com/api/job-board-api"


def parse(data: dict, *, visa_filter: bool) -> list[Posting]:
    postings: list[Posting] = []
    for job in data.get("data") or []:
        if not job.get("slug") or not job.get("title"):
            continue
        description = html_to_text(job.get("description"))
        postings.append(Posting(
            source="arbeitnow",
            external_id=job["slug"],
            title=job["title"].strip(),
            company=(job.get("company_name") or "").strip(),
            location=(job.get("location") or "").strip(),
            url=job.get("url") or "",
            apply_url=job.get("url") or "",
            description=description,
            posted_at=from_epoch(job.get("created_at")),
            remote=bool(job.get("remote")),
            # visa_sponsorship=true only loosely filters (checked 2026-12-02: 54 of 293 rows mention
            # a visa), so read the posting itself. visa_filter=False skips the check.
            visa_sponsorship=visa_signal(description) if visa_filter else None,
        ))
    return postings


async def fetch(client: httpx.AsyncClient, cfg: ArbeitnowConfig) -> list[Posting]:
    postings: list[Posting] = []
    for page in range(1, cfg.pages + 1):
        data = await get_json(client, API_URL, {"visa_sponsorship": "true", "page": page})
        batch = parse(data, visa_filter=True)
        postings.extend(batch)
        if not (data.get("links") or {}).get("next") or not batch:
            break
    return postings
