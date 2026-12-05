"""Working Nomads: remote jobs from the site's own search (free, no key, no sign-in).

POST https://www.workingnomads.com/jobsapi/_search takes an Elasticsearch query: one search per
query, by title, newest first, up to 100 jobs; a hit carries the employer's apply_url when there is
one. If the search fails, the latest ~40 jobs of /api/exposed_jobs/ are read instead (all fields
too; a job's /job/go/<id>/ link redirects to the employer). Checked 2026-12-03 (the search after
the owner saw many more data engineer jobs on the site than the list gave).
"""

from __future__ import annotations

import logging
import re

import httpx

from .config import WorkingNomadsConfig
from .filters import visa_signal
from .http import SourceError, get_json, post_json
from .models import Posting, from_iso, from_rfc822, html_to_text

logger = logging.getLogger(__name__)

API_URL = "https://www.workingnomads.com/api/exposed_jobs/"
SEARCH_URL = "https://www.workingnomads.com/jobsapi/_search"
JOB_URL = "https://www.workingnomads.com/jobs/{slug}"
SEARCH_SIZE = 100
_FIELDS = ["id", "slug", "title", "company", "description", "locations", "location_base", "pub_date",
           "apply_url"]
_GO_ID = re.compile(r"/job/go/(\d+)")


def _external_id(url: str) -> str:
    match = _GO_ID.search(url)
    return match.group(1) if match else url.rstrip("/").rsplit("/", 1)[-1]


def _posting(job: dict) -> Posting | None:
    url = (job.get("url") or "").strip()
    title = (job.get("title") or "").strip()
    if not url or not title:
        return None
    description = html_to_text(job.get("description"))
    return Posting(
        source="workingnomads",
        external_id=_external_id(url),
        title=title,
        company=(job.get("company_name") or "").strip(),
        location=(job.get("location") or "").strip() or "Remote",
        url=url,
        apply_url=url,
        description=description,
        posted_at=from_iso(job.get("pub_date")) or from_rfc822(job.get("pub_date")),
        remote=True,
        visa_sponsorship=visa_signal(description),
    )


def parse(data: object) -> list[Posting]:
    items = data if isinstance(data, list) else []
    postings = (_posting(item) for item in items if isinstance(item, dict))
    return [p for p in postings if p]


def _hit_posting(job: dict) -> Posting | None:
    title = (job.get("title") or "").strip()
    slug = (job.get("slug") or "").strip()
    if not title or not (slug or job.get("id")):
        return None
    url = JOB_URL.format(slug=slug) if slug else f"https://www.workingnomads.com/job/go/{job['id']}/"
    places = [str(x) for x in job.get("locations") or [] if x]
    description = html_to_text(job.get("description"))
    return Posting(
        source="workingnomads",
        external_id=str(job.get("id") or slug),
        title=title,
        company=(job.get("company") or "").strip(),
        location=(job.get("location_base") or "").strip() or ", ".join(places) or "Remote",
        url=url,
        apply_url=(job.get("apply_url") or "").strip() or url,
        description=description,
        posted_at=from_iso(job.get("pub_date")),
        remote=True,
        visa_sponsorship=visa_signal(description),
    )


def parse_search(data: object) -> list[Posting]:
    hits = ((data or {}).get("hits") or {}).get("hits") if isinstance(data, dict) else None
    sources = (hit.get("_source") for hit in hits or [] if isinstance(hit, dict))
    postings = (_hit_posting(job) for job in sources if isinstance(job, dict))
    return [p for p in postings if p]


def search_body(query: str) -> dict:
    return {"size": SEARCH_SIZE, "_source": _FIELDS, "sort": [{"pub_date": {"order": "desc"}}],
            "query": {"match_phrase": {"title": query}}}


async def _search(client: httpx.AsyncClient, queries: tuple[str, ...]) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for query in queries:
        for p in parse_search(await post_json(client, SEARCH_URL, search_body(query))):
            seen.setdefault(p.job_id, p)
    return list(seen.values())


async def fetch(client: httpx.AsyncClient, cfg: WorkingNomadsConfig) -> list[Posting]:
    try:
        return await _search(client, cfg.queries)
    except SourceError as exc:
        logger.warning("Working Nomads search failed (%s); reading the latest jobs list", exc)
        return parse(await get_json(client, API_URL))
