"""A LinkedIn job page: its description and work type, read when the job is about to be scored.

Runs in the scoring worker threads (sync httpx), paced by a shared Pacer. A 429 holds every
reader for 3-5 s and the page is tried again; a page that is gone or says it no longer takes
applications is `closed`; anything else that yields no description is `failed`, and the job
waits for the next run instead of being scored blind.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx
from bs4 import BeautifulSoup

from src.scraper.linkedin import HEADERS

logger = logging.getLogger(__name__)

_DESCRIPTION = (
    "div.description__text, div.show-more-less-html__markup, "
    "section.description div.core-section-container__content"
)
_CLOSED_TEXT = "no longer accepting applications"
_GONE = frozenset({404, 410})


class SharedPacer(Protocol):
    def wait(self) -> None: ...
    def hold(self, seconds: float) -> None: ...


@dataclass(frozen=True)
class DetailResult:
    status: Literal["ok", "closed", "failed"]
    description: str = ""
    work_type: str = ""
    reason: str = ""


_WORK_TYPE_MAP = {
    "remote": "Remote", "uzaktan": "Remote",
    "hybrid": "Hybrid", "hibrit": "Hybrid",
    "on-site": "On-site", "on site": "On-site",
    "onsite": "On-site", "yerinde": "On-site", "ofiste": "On-site",
}
_REMOTE_SIGNALS = ("remote position", "remote role", "fully remote", "work remotely",
                   "uzaktan çalışma", "remote çalışma", "this is a remote")
_HYBRID_SIGNALS = ("hybrid position", "hybrid role", "hybrid work", "hibrit çalışma")


def _from_criteria(soup: BeautifulSoup) -> str:
    for item in soup.select("li.description__job-criteria-item"):
        header, value = item.select_one("h3"), item.select_one("span")
        if header and value and any(k in header.get_text(strip=True).lower()
                                    for k in ("workplace", "work type", "iş yeri")):
            return value.get_text(strip=True)
    return ""


def _from_keywords(texts: list[str]) -> str:
    for text in texts:
        for keyword, label in _WORK_TYPE_MAP.items():
            if keyword in text.lower():
                return label
    return ""


def parse_work_type(soup: BeautifulSoup, title: str = "") -> str:
    """Workplace type from the page's criteria list, labels, the title, or the description."""
    labels = [s.get_text(strip=True).lower() for s in soup.select("span.ui-label, span.workplace-type")]
    found = (
        _from_criteria(soup)
        or next((_WORK_TYPE_MAP[t] for t in labels if t in _WORK_TYPE_MAP), "")
        or _from_keywords([title])
        or _from_keywords([s.get_text(strip=True) for s in soup.select("span.topcard__flavor")])
    )
    if found:
        return found
    desc_el = soup.select_one(_DESCRIPTION)
    text = desc_el.get_text(separator=" ", strip=True).lower() if desc_el else ""
    if any(s in text for s in _REMOTE_SIGNALS):
        return "Remote"
    return "Hybrid" if any(s in text for s in _HYBRID_SIGNALS) else ""


def parse_detail(html: str, title: str = "") -> tuple[str, str]:
    """(description, work type) from a job page."""
    soup = BeautifulSoup(html, "html.parser")
    desc_el = soup.select_one(_DESCRIPTION)
    description = desc_el.get_text(separator="\n", strip=True) if desc_el else ""
    return description, parse_work_type(soup, title=title)


def _result(resp: httpx.Response, title: str) -> DetailResult:
    if resp.status_code in _GONE:
        return DetailResult("closed", reason=f"HTTP {resp.status_code}")
    if resp.status_code != 200:
        return DetailResult("failed", reason=f"HTTP {resp.status_code}")
    if _CLOSED_TEXT in resp.text.lower():
        return DetailResult("closed", reason="no longer accepting applications")
    description, work_type = parse_detail(resp.text, title)
    if not description:
        return DetailResult("failed", reason="no description on the page")
    return DetailResult("ok", description, work_type)


def fetch_detail(
    client: httpx.Client,
    url: str,
    title: str,
    *,
    pacer: SharedPacer,
    retries: int,
    retry_wait: tuple[float, float],
) -> DetailResult:
    """Read one job page; a 429 holds every reader for `retry_wait` seconds, up to `retries` times."""
    for attempt in range(retries + 1):
        pacer.wait()
        try:
            resp = client.get(url, headers=HEADERS, follow_redirects=True)
        except httpx.HTTPError as exc:
            logger.warning("LinkedIn page %s failed: %s", url, type(exc).__name__)
            return DetailResult("failed", reason=type(exc).__name__)
        if resp.status_code == 429 and attempt < retries:
            wait = random.uniform(*retry_wait)
            logger.info("LinkedIn 429 on %s, trying again in %.1fs", url, wait)
            pacer.hold(wait)
            continue
        return _result(resp, title)
    return DetailResult("failed", reason="HTTP 429")
