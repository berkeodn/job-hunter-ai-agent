"""We Work Remotely: one RSS feed per category (free, no key). Every job is remote; <region>
says where the employer hires ("Anywhere in the World", "USA Only", "Europe Only")."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import httpx

from .config import WeWorkRemotelyConfig
from .http import SourceError, get_text
from .models import Posting, from_rfc822, html_to_text

FEED_URL = "https://weworkremotely.com/categories/{category}.rss"


def _text(item: ET.Element, tag: str) -> str:
    return (item.findtext(tag) or "").strip()


def _posting(item: ET.Element) -> Posting | None:
    url = _text(item, "link") or _text(item, "guid")
    heading = _text(item, "title")
    if not url or not heading:
        return None
    # "Company: Title"; a title may itself hold ": " ("Acme: Data Engineer: Platform").
    company, sep, title = heading.partition(": ")
    if not sep:
        company, title = "", heading
    return Posting(
        source="weworkremotely",
        external_id=url.rstrip("/").rsplit("/", 1)[-1],
        title=title.strip(),
        company=company.strip(),
        location=_text(item, "region"),
        url=url,
        apply_url=url,
        description=html_to_text(item.findtext("description")),
        posted_at=from_rfc822(item.findtext("pubDate")),
        remote=True,
    )


def parse(xml: str) -> list[Posting]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise SourceError(f"weworkremotely: feed is not valid XML: {exc}") from exc
    postings = (_posting(item) for item in root.iter("item"))
    return [p for p in postings if p]


async def fetch(client: httpx.AsyncClient, cfg: WeWorkRemotelyConfig) -> list[Posting]:
    seen: dict[str, Posting] = {}
    for category in cfg.categories:
        for p in parse(await get_text(client, FEED_URL.format(category=category))):
            seen.setdefault(p.job_id, p)
    return list(seen.values())
