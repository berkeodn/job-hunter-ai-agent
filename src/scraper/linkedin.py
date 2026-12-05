import asyncio
import logging
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

from config import settings
from src.matcher.profile import SearchQuery

logger = logging.getLogger(__name__)

BASE_URL = "https://www.linkedin.com/jobs/search"
SEE_MORE_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

RESULTS_PER_PAGE = 25
# Upper bound on paginated requests (guest search pages are often small, ~10–25 cards).
MAX_PAGES_SAFETY = 120


_WINDOW = re.compile(r"^r(\d+)$")


def seconds_since(last: datetime | None, *, now: datetime | None = None) -> float | None:
    """Seconds from `last` (naive = UTC, as SQLite returns it) to now; None when never."""
    if last is None:
        return None

    def utc(dt: datetime) -> datetime:
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    return (utc(now or datetime.now(timezone.utc)) - utc(last)).total_seconds()


def search_window(configured: str, since_last_s: float | None, *, margin_s: int, min_s: int) -> str:
    """The f_TPR window for this run: time since the last LinkedIn scrape plus a margin, at
    least `min_s`, at most the search's own window ("r86400"). LinkedIn's guest search ignores
    sortBy (checked 2026-12-03), so a narrower window is how a run reads only new postings; when
    scheduled runs are skipped the window grows back by itself."""
    match = _WINDOW.match(configured or "")
    if not match or since_last_s is None:
        return configured
    wanted = max(min_s, int(since_last_s + margin_s))
    return f"r{min(int(match.group(1)), wanted)}"


@dataclass
class RawJob:
    job_id: str
    title: str
    company: str
    location: str
    url: str
    posted_time: str


def _build_params(query: SearchQuery, start: int = 0) -> dict:
    params = {
        "keywords": query.keywords,
        "location": query.location,
        "f_TPR": query.time_posted,
        "start": str(start),
    }
    work_type_map = {"onsite": "1", "remote": "2", "hybrid": "3"}
    if query.work_type in work_type_map:
        params["f_WT"] = work_type_map[query.work_type]
    return params


def _build_search_url(query: SearchQuery, start: int = 0) -> str:
    return f"{BASE_URL}?{urlencode(_build_params(query, start))}"


def _build_see_more_url(query: SearchQuery, start: int = 0) -> str:
    return f"{SEE_MORE_URL}?{urlencode(_build_params(query, start))}"


def _parse_total_results(html: str) -> int | None:
    """Extract total result count from the initial search page."""
    soup = BeautifulSoup(html, "html.parser")
    count_el = soup.select_one(
        "span.results-context-header__job-count, "
        "span.results-context-header__new-jobs"
    )
    if count_el:
        text = count_el.get_text(strip=True).replace(",", "").replace(".", "").replace("+", "")
        match = re.search(r"\d+", text)
        if match:
            return int(match.group())
    text_full = soup.get_text()
    match = re.search(r"([\d,.]+)\+?\s+results?", text_full, re.IGNORECASE)
    if match:
        return int(match.group(1).replace(",", "").replace(".", ""))
    return None


def _parse_job_cards(html: str) -> list[RawJob]:
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[RawJob] = []

    cards = soup.select("div.base-card, li.base-card")

    for card in cards:
        try:
            title_el = card.select_one("h3.base-search-card__title")
            company_el = card.select_one("h4.base-search-card__subtitle a")
            location_el = card.select_one("span.job-search-card__location")
            link_el = card.select_one("a.base-card__full-link")
            time_el = card.select_one("time")

            if not title_el or not link_el:
                continue

            url = link_el.get("href", "").split("?")[0]
            job_id = card.get("data-entity-urn", "")
            if not job_id:
                job_id = url.rstrip("/").split("-")[-1] if url else ""

            jobs.append(
                RawJob(
                    job_id=job_id,
                    title=title_el.get_text(strip=True),
                    company=company_el.get_text(strip=True) if company_el else "Unknown",
                    location=location_el.get_text(strip=True) if location_el else "",
                    url=url,
                    posted_time=time_el.get("datetime", "") if time_el else "",
                )
            )
        except Exception:
            logger.warning("Failed to parse a job card, skipping", exc_info=True)

    return jobs


async def get_search_page(client: httpx.AsyncClient, url: str, page: int) -> httpx.Response | None:
    """One search page; a 429 is tried again after 3-5 s (linkedin_retries times). None = give up."""
    for attempt in range(settings.linkedin_retries + 1):
        try:
            resp = await client.get(url, headers=HEADERS, follow_redirects=True)
            resp.raise_for_status()
            return resp
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 429 or attempt == settings.linkedin_retries:
                logger.error("Search request failed on page %d: HTTP %d", page, e.response.status_code)
                return None
            wait = random.uniform(*settings.linkedin_retry_wait_s)
            logger.info("LinkedIn 429 on page %d, trying again in %.1fs", page, wait)
            await asyncio.sleep(wait)
        except httpx.HTTPError as e:
            logger.error("Search request failed on page %d: %s", page, type(e).__name__)
            return None
    return None


async def scrape_all_pages(query: SearchQuery) -> list[RawJob]:
    """Scrape ALL available pages for a search query using LinkedIn's
    seeMoreJobPostings API (same as infinite scroll on the website).

    Returns a flat list of all scraped jobs.
    """
    all_jobs: list[RawJob] = []
    seen_ids: set[str] = set()
    total_results: int | None = None
    # First HTML response often embeds more than RESULTS_PER_PAGE listings; the next
    # request must use start=<number already shown> or seeMore repeats listings that
    # we already parsed and pagination would stop early.
    next_start = 0

    async with httpx.AsyncClient(timeout=30) as client:
        for page in range(min(settings.linkedin_max_pages, MAX_PAGES_SAFETY)):
            if total_results is not None and next_start >= total_results:
                logger.info("Reached total results (%d), stopping", total_results)
                break

            if page == 0:
                url = _build_search_url(query, start=0)
                request_start = 0
            else:
                url = _build_see_more_url(query, start=next_start)
                request_start = next_start

            logger.info("Fetching page %d (start=%d): %s", page + 1, request_start, url)

            delay = random.uniform(settings.scrape_delay_min, settings.scrape_delay_max)
            await asyncio.sleep(delay)

            resp = await get_search_page(client, url, page + 1)
            if resp is None:
                break

            if page > 0 and "start=0" in str(resp.url):
                logger.info("LinkedIn redirected to start=0 — no more results")
                break

            if page == 0:
                total_results = _parse_total_results(resp.text)
                if total_results is not None:
                    logger.info("LinkedIn reports ~%d total results", total_results)

            jobs = _parse_job_cards(resp.text)
            if not jobs:
                logger.info("No results on page %d, stopping pagination", page + 1)
                break

            new_count = 0
            for job in jobs:
                if job.job_id not in seen_ids:
                    seen_ids.add(job.job_id)
                    all_jobs.append(job)
                    new_count += 1

            logger.info(
                "Page %d: %d cards, %d new (total unique: %d)",
                page + 1, len(jobs), new_count, len(all_jobs),
            )

            # Advance by how many cards LinkedIn returned on this page (their offset),
            # not a fixed 25 — the initial HTML page can contain 60+ cards.
            next_start += len(jobs)

    logger.info("Scraped %d total unique jobs for query '%s'", len(all_jobs), query.keywords)
    return all_jobs


async def scrape_page(query: SearchQuery, page: int) -> list[RawJob] | None:
    """Scrape a single page of LinkedIn search results.
    Returns list of jobs, or None if no more results / error.

    DEPRECATED: Use scrape_all_pages() instead for full results.
    Kept for backward compatibility.
    """
    if page == 0:
        url = _build_search_url(query, start=0)
    else:
        url = _build_see_more_url(query, start=page * RESULTS_PER_PAGE)
    logger.info("Fetching page %d: %s", page + 1, url)

    delay = random.uniform(settings.scrape_delay_min, settings.scrape_delay_max)
    await asyncio.sleep(delay)

    async with httpx.AsyncClient(timeout=30) as client:
        try:
            resp = await client.get(url, headers=HEADERS, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError as e:
            logger.error("Search request failed: %s", e)
            return None

        if page > 0 and "start=0" in str(resp.url):
            logger.info("LinkedIn redirected to page 1 — no more results")
            return None

        jobs = _parse_job_cards(resp.text)
        if not jobs:
            logger.info("No results on page %d", page + 1)
            return None

        logger.info("Found %d jobs on page %d", len(jobs), page + 1)
        return jobs
