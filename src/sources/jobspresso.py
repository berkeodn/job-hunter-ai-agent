"""Jobspresso: remote jobs from its WP Job Manager RSS feed (free, no key, no sign-in).

https://jobspresso.co/?feed=job_feed&search_keywords=<query> gives the newest matching jobs with the
full description and job_listing:company / :location. A job page's "Apply for job" button links to
the employer's own application (Lever, Greenhouse, ...); it is read only for wanted titles, so the
form engine or the agent starts on the employer's page. Checked 2026-12-03.
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from dataclasses import replace

import httpx

from .config import JobspressoConfig
from .filters import title_matches, visa_signal
from .http import SourceError, get_text
from .models import Posting, from_rfc822, html_to_text

FEED_URL = "https://jobspresso.co/"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
_APPLY_LINK = re.compile(r"<a\b[^>]*\bhref=\"(https?://[^\"]+)\"[^>]*>\s*Apply for job\s*</a>", re.I)
_PAGE_DELAY_S = 0.5


def _field(item: ET.Element, name: str) -> str:
    """A job_listing:<name> child, whatever namespace URI the feed declares (RSS itself has no
    company or location element)."""
    for child in item:
        if child.tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1] == name:
            return (child.text or "").strip()
    return ""


def _posting(item: ET.Element) -> Posting | None:
    url = (item.findtext("link") or "").strip()
    title = (item.findtext("title") or "").strip()
    if not url or not title:
        return None
    description = html_to_text(item.findtext(_CONTENT) or item.findtext("description"))
    return Posting(
        source="jobspresso",
        external_id=url.rstrip("/").rsplit("/", 1)[-1],
        title=title,
        company=_field(item, "company"),
        location=_field(item, "location") or "Remote",
        url=url,
        apply_url=url,
        description=description,
        posted_at=from_rfc822(item.findtext("pubDate")),
        remote=True,
        visa_sponsorship=visa_signal(description),
    )


def parse(xml: str) -> list[Posting]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise SourceError(f"jobspresso: feed is not valid XML: {exc}") from exc
    postings = (_posting(item) for item in root.iter("item"))
    return [p for p in postings if p]


def apply_link(page_html: str) -> str | None:
    """The employer's application link behind "Apply for job"; None for e-mail applications."""
    match = _APPLY_LINK.search(page_html or "")
    return match.group(1) if match and "jobspresso.co" not in match.group(1) else None


async def _with_apply_link(client: httpx.AsyncClient, posting: Posting) -> Posting:
    try:
        link = apply_link(await get_text(client, posting.url))
    except SourceError:
        return posting
    if not link:
        return posting
    return replace(posting, apply_url=link)


async def fetch(client: httpx.AsyncClient, cfg: JobspressoConfig, title_patterns: tuple[str, ...]) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for query in cfg.queries:
        for p in parse(await get_text(client, FEED_URL, {"feed": "job_feed", "search_keywords": query})):
            seen.setdefault(p.job_id, p)
    out = []
    for posting in seen.values():
        if title_matches(posting.title, title_patterns):
            posting = await _with_apply_link(client, posting)
            await asyncio.sleep(_PAGE_DELAY_S)
        out.append(posting)
    return out
