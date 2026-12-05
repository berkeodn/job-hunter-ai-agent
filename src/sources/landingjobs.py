"""Landing.jobs: https://landing.jobs/api/v1/jobs (free, no key). Tech jobs in Europe, mostly
Portugal, many with relocation paid; also remote. The API lists open jobs only, so a job's
published date can be months old while it is still open: posted_at is left empty."""

from __future__ import annotations

import httpx

from .config import LandingJobsConfig
from .http import BROWSER_JSON_HEADERS, get_json
from .models import Posting, html_to_text

API_URL = "https://landing.jobs/api/v1/jobs"
PAGE_SIZE = 50

# ISO country codes the location filter must recognise by name; others are kept as the code.
_COUNTRIES = {
    "PT": "Portugal", "ES": "Spain", "DE": "Germany", "NL": "Netherlands", "FR": "France",
    "BE": "Belgium", "IE": "Ireland", "GB": "United Kingdom", "UK": "United Kingdom", "IT": "Italy",
    "AT": "Austria", "CH": "Switzerland", "LU": "Luxembourg", "DK": "Denmark", "SE": "Sweden",
    "NO": "Norway", "FI": "Finland", "MT": "Malta", "CY": "Cyprus", "AE": "United Arab Emirates",
    "QA": "Qatar", "TR": "Türkiye", "US": "United States", "CA": "Canada", "PL": "Poland",
    "RO": "Romania", "GR": "Greece", "BR": "Brazil",
}


def _location(job: dict) -> str:
    places = [
        ", ".join(part for part in (loc.get("city"), _COUNTRIES.get(loc.get("country_code") or "",
                                                                     loc.get("country_code"))) if part)
        for loc in job.get("locations") or [] if isinstance(loc, dict)
    ]
    places = [p for p in places if p]
    if places:
        return "; ".join(places)
    return "Remote" if job.get("remote") else ""


def _company(url: str) -> str:
    # https://landing.jobs/at/<company-slug>/<job-slug>
    parts = url.split("/at/", 1)[-1].split("/") if "/at/" in url else []
    return parts[0].replace("-", " ").title() if parts else ""


def _description(job: dict) -> str:
    parts = [html_to_text(job.get(key)) for key in ("role_description", "main_requirements", "nice_to_have", "perks")]
    low, high = job.get("gross_salary_low"), job.get("gross_salary_high")
    if low or high:
        span = "-".join(str(v) for v in (low, high) if v)
        parts.append(f"Salary: {span} {job.get('currency_code') or ''} gross/year")
    if job.get("relocation_paid"):
        parts.append("Relocation paid: yes")
    return "\n".join(p for p in parts if p)


def _posting(job: dict) -> Posting | None:
    url = job.get("url") or ""
    if not job.get("id") or not job.get("title") or not url:
        return None
    return Posting(
        source="landingjobs",
        external_id=str(job["id"]),
        title=job["title"].strip(),
        company=_company(url),
        location=_location(job),
        url=url,
        apply_url=url,
        description=_description(job),
        posted_at=None,
        remote=bool(job.get("remote")),
    )


def parse(data: list) -> list[Posting]:
    if not isinstance(data, list):
        return []
    postings = (_posting(job) for job in data if isinstance(job, dict))
    return [p for p in postings if p]


async def fetch(client: httpx.AsyncClient, cfg: LandingJobsConfig) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for page in range(cfg.pages):
        # Its firewall answers 403 to our bot User-Agent (checked 2026-12-03); a browser gets JSON.
        data = await get_json(client, API_URL, {"limit": PAGE_SIZE, "offset": page * PAGE_SIZE},
                              headers=BROWSER_JSON_HEADERS)
        for p in parse(data):
            seen.setdefault(p.job_id, p)
        if not isinstance(data, list) or len(data) < PAGE_SIZE:
            break
    return list(seen.values())
