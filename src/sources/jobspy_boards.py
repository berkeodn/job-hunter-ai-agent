"""Indeed and Bayt through JobSpy (github.com/speedyapply/JobSpy, MIT): boards without a public API.

Indeed searches the posting text, so '"data engineer" "visa sponsorship"' finds the jobs that
mention sponsorship in the UK, Germany, the Netherlands, ...; Bayt covers the Gulf (UAE, Qatar),
where the employer arranges the work visa. JobSpy is synchronous: each search runs in a thread,
one after another, and one failing search (blocked, changed page) does not drop the others.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time, timezone
from typing import Any

from .config import JobSpyConfig, JobSpySearch
from .filters import visa_signal
from .models import Posting

logger = logging.getLogger(__name__)


def _clean(value: Any) -> Any:
    """None for the blanks a DataFrame row holds (None, NaN, NaT, "")."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return None if type(value).__name__ == "NaTType" else value


def _posted(value: Any) -> datetime | None:
    value = _clean(value)
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime.combine(value, time(), tzinfo=timezone.utc)
    return None


def _remote(value: Any) -> bool | None:
    value = _clean(value)
    return bool(value) if value is not None else None


def _posting(row: dict, site: str) -> Posting | None:
    job_id, title, url = (_clean(row.get(k)) for k in ("id", "title", "job_url"))
    if not job_id or not title or not url:
        return None
    description = str(_clean(row.get("description")) or "")
    return Posting(
        source=site,
        external_id=str(job_id),
        title=str(title).strip(),
        company=str(_clean(row.get("company")) or "").strip(),
        location=str(_clean(row.get("location")) or "").strip(),
        url=str(url),
        apply_url=str(_clean(row.get("job_url_direct")) or url),
        description=description,
        posted_at=_posted(row.get("date_posted")),
        remote=_remote(row.get("is_remote")),
        visa_sponsorship=visa_signal(description),
    )


def parse_rows(rows: list[dict], site: str) -> list[Posting]:
    """Postings from JobSpy's rows (DataFrame records); rows without id, title or link are left out."""
    postings = (_posting(row, site) for row in rows if isinstance(row, dict))
    return [p for p in postings if p]


def _scrape(**kwargs: Any) -> tuple[list[dict], dict]:
    """One JobSpy search: (rows, errors per site). Imported here so the rest of the pipeline
    does not load pandas."""
    from jobspy import scrape_jobs

    frame = scrape_jobs(**kwargs)
    return frame.to_dict("records"), dict(frame.attrs.get("errors") or {})


def _arguments(search: JobSpySearch, cfg: JobSpyConfig, site: str) -> dict[str, Any]:
    args: dict[str, Any] = {
        "site_name": site, "search_term": search.term, "results_wanted": cfg.results_wanted,
        "hours_old": cfg.hours_old, "is_remote": search.remote, "description_format": "markdown", "verbose": 0,
    }
    if search.country:
        args["country_indeed"] = search.country
    if search.location:
        args["location"] = search.location
    return args


async def fetch(client: Any, cfg: JobSpyConfig, *, site: str) -> list[Posting]:
    """Every configured search on `site` ("indeed" | "bayt"); `client` is unused (JobSpy has its own)."""
    seen: dict[str, Posting] = {}
    for search in cfg.searches:
        where = search.location or search.country or "anywhere"
        try:
            rows, errors = await asyncio.to_thread(_scrape, **_arguments(search, cfg, site))
        except Exception as exc:  # noqa: BLE001 - a blocked or changed board must not drop the other searches
            logger.warning("%s search failed (%s, %s): %s", site, search.term, where, str(exc)[:200])
            continue
        for name, error in errors.items():
            logger.warning("%s search reported an error (%s, %s): %s", name, search.term, where, str(error)[:200])
        for p in parse_rows(rows, site):
            seen.setdefault(p.job_id, p)
    return list(seen.values())
