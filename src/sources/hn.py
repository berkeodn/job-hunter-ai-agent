"""Hacker News monthly "Ask HN: Who is hiring?" thread, via the public Algolia API."""

from __future__ import annotations

import html
import re

import httpx

from .config import HackerNewsConfig
from .filters import visa_signal
from .http import SourceError, get_json
from .models import Posting, from_epoch, html_to_text

SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
ITEM_URL = "https://hn.algolia.com/api/v1/items/{id}"
HN_ITEM = "https://news.ycombinator.com/item?id={id}"

_FLAG_SEGMENT = re.compile(r"(?i)^\s*(remote|onsite|on-site|hybrid|visa|interns?|full[- ]time|part[- ]time|contract)\b")
_ROLE_WORD = re.compile(r"(?i)\b(engineer|developer|scientist|analyst|architect|researcher|lead|manager|designer)s?\b")
_LINK = re.compile(r'href="([^"]+)"')
_REMOTE_TAG = re.compile(r"\bREMOTE\b")
_NO_REMOTE = re.compile(r"(?i)\b(no|not)\s+remote\b|\bremote\s*:\s*no\b")
_VISA_TAG = re.compile(r"\bVISA\b")


def _remote_flag(text: str) -> bool:
    return bool(_REMOTE_TAG.search(text)) and not _NO_REMOTE.search(text)


def _visa_flag(text: str) -> bool | None:
    """visa_signal handles refusals ("NO VISA", "VISA: no") before the upper-case VISA tag."""
    signal = visa_signal(text)
    if signal is not None:
        return signal
    return True if _VISA_TAG.search(text) else None


def latest_thread_id(search: dict) -> int | None:
    for hit in search.get("hits") or []:
        if (hit.get("title") or "").lower().startswith("ask hn: who is hiring"):
            return int(hit["objectID"])
    return None


def _split_header(first_line: str) -> tuple[str, str, str]:
    """(company, title, location) from 'Company | Role | Location | REMOTE | ...'."""
    parts = [p.strip() for p in first_line.split("|") if p.strip()]
    company = parts[0] if parts else ""
    rest = parts[1:]
    title = next((p for p in rest if _ROLE_WORD.search(p) and not _FLAG_SEGMENT.match(p)), "")
    location = " | ".join(p for p in rest if p != title)
    return company, title or first_line[:120], location


def _comment_posting(comment: dict) -> Posting | None:
    raw = comment.get("text") or ""
    text = html_to_text(raw)
    if not text:
        return None
    company, title, location = _split_header(text.splitlines()[0])
    # The API escapes the comment's HTML, links included (https:&#x2F;&#x2F;...).
    links = [link for link in map(html.unescape, _LINK.findall(raw)) if link.startswith("http")]
    url = HN_ITEM.format(id=comment["id"])
    return Posting(
        source="hn",
        external_id=str(comment["id"]),
        title=title,
        company=company[:120],
        location=location[:200],
        url=url,
        apply_url=links[0] if links else url,
        description=text,
        posted_at=from_epoch(comment.get("created_at_i")),
        remote=_remote_flag(text),
        visa_sponsorship=_visa_flag(text),
    )


def parse_thread(item: dict) -> list[Posting]:
    postings = (_comment_posting(c) for c in item.get("children") or [] if c.get("text"))
    return [p for p in postings if p is not None]


async def fetch(client: httpx.AsyncClient, cfg: HackerNewsConfig) -> list[Posting]:
    search = await get_json(client, SEARCH_URL, {"tags": "story,author_whoishiring", "hitsPerPage": 5})
    thread_id = latest_thread_id(search)
    if thread_id is None:
        raise SourceError("no 'Who is hiring?' thread found")
    return parse_thread(await get_json(client, ITEM_URL.format(id=thread_id)))
