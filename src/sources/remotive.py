"""Remotive remote jobs: https://remotive.com/api/remote-jobs (free; listings are delayed ~24 h)."""

from __future__ import annotations

import httpx

from .config import RemotiveConfig
from .http import get_json
from .models import Posting, from_iso, html_to_text

API_URL = "https://remotive.com/api/remote-jobs"


def parse(data: dict) -> list[Posting]:
    postings: list[Posting] = []
    for job in data.get("jobs") or []:
        if not job.get("id") or not job.get("title"):
            continue
        postings.append(Posting(
            source="remotive",
            external_id=str(job["id"]),
            title=job["title"].strip(),
            company=(job.get("company_name") or "").strip(),
            location=(job.get("candidate_required_location") or "").strip(),
            url=job.get("url") or "",
            apply_url=job.get("url") or "",
            description=html_to_text(job.get("description")),
            posted_at=from_iso(job.get("publication_date")),
            remote=True,
        ))
    return postings


async def fetch(client: httpx.AsyncClient, cfg: RemotiveConfig) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for query in cfg.queries:
        data = await get_json(client, API_URL, {"search": query, "limit": 50})
        for p in parse(data):
            seen.setdefault(p.job_id, p)
    return list(seen.values())
