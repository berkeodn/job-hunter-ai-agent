"""Relocate.me: tech jobs abroad that come with a relocation package (free, no key).

The jobs sitemap lists every open job (about 25 on 2026-12-03); each job page carries a schema.org
JobPosting plus the relocation package. Only pages whose URL slug reads like a wanted title are
opened, one at a time. A job's datePosted can be months old while it is still open, so posted_at
is left empty, as for Landing.jobs. Applying needs a relocate.me account: the user applies
(see apply_support).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator

import httpx

from .config import RelocateMeConfig
from .filters import title_matches
from .http import SourceError, get_text
from .models import Posting, html_to_text

logger = logging.getLogger(__name__)

SITEMAP_URL = "https://relocate.me/sitemap-jobs.xml"
_SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
# https://relocate.me/<country>/<city>/<company>/<job-slug>-<id>
_JOB_URL_RE = re.compile(r"^https://relocate\.me/([a-z0-9-]+)/[a-z0-9-]+/([a-z0-9-]+)/([a-z0-9-]+?)-(\d+)/?$")
_LD_JSON_RE = re.compile(r"""<script[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>""", re.S | re.I)
_PACKAGE_RE = re.compile(r"""<section[^>]*class=["'][^"']*\bjob-package\b[^"']*["'][^>]*>(.*?)</section>""", re.S | re.I)
_HEADING_RE = re.compile(r"<h\d[^>]*>(.*?)</h\d>", re.S | re.I)
_ITEM_RE = re.compile(r"<li[^>]*>(.*?)</li>", re.S | re.I)
_VISA_RE = re.compile(r"(?i)\bvisa\b")


def parse_sitemap(xml: str) -> list[str]:
    """Job page URLs from the jobs sitemap, in its order; other pages are left out."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise SourceError(f"relocateme: sitemap is not valid XML: {exc}") from exc
    locs = ((loc.text or "").strip() for loc in root.iter(f"{_SITEMAP_NS}loc"))
    return [url for url in locs if _JOB_URL_RE.match(url)]


def slug_title(url: str) -> str:
    """The job title as the URL spells it ("ai-ml-engineer-10402" -> "ai ml engineer")."""
    match = _JOB_URL_RE.match(url)
    return match.group(3).replace("-", " ") if match else ""


def _ld_nodes(html: str) -> Iterator[dict]:
    for block in _LD_JSON_RE.findall(html):
        try:
            data = json.loads(block, strict=False)
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        yield from (item for item in items if isinstance(item, dict))


def _job_posting(html: str) -> dict | None:
    for node in _ld_nodes(html):
        kind = node.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            return node
    return None


def _name(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    return value.strip() if isinstance(value, str) else ""


def _location(posting: dict) -> str:
    places = posting.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    named = []
    for place in places:
        address = place.get("address") if isinstance(place, dict) else None
        if isinstance(address, dict):
            parts = (_name(address.get("addressLocality")), _name(address.get("addressCountry")))
            named.append(", ".join(part for part in parts if part))
    return "; ".join(place for place in named if place)


def _package(html: str) -> tuple[str, bool]:
    """'<package name>: <item>, <item>' and whether visa help is one of the items."""
    section = _PACKAGE_RE.search(html)
    if not section:
        return "", False
    heading = _HEADING_RE.search(section.group(1))
    name = html_to_text(heading.group(1)) if heading else "Relocation package"
    items = [text for text in (html_to_text(item) for item in _ITEM_RE.findall(section.group(1))) if text]
    if not items:
        return "", False
    return f"{name}: {', '.join(items)}", any(_VISA_RE.search(item) for item in items)


def parse_job_page(html: str, url: str) -> Posting | None:
    """The job on a relocate.me job page, or None when the page holds no usable JobPosting."""
    posting = _job_posting(html)
    match = _JOB_URL_RE.match(url)
    title = posting.get("title") if posting else None
    if not posting or not match or not isinstance(title, str) or not title.strip():
        return None
    package, visa = _package(html)
    remote = match.group(1) == "remote" or posting.get("jobLocationType") == "TELECOMMUTE"
    description = "\n".join(part for part in (html_to_text(posting.get("description")), package) if part)
    return Posting(
        source="relocateme",
        external_id=match.group(4),
        title=html_to_text(title),
        company=_name(posting.get("hiringOrganization")) or match.group(2).replace("-", " ").title(),
        location=_location(posting) or ("Remote" if remote else ""),
        url=url,
        apply_url=url,
        description=description,
        posted_at=None,
        remote=remote,
        visa_sponsorship=True if visa else None,
    )


async def fetch(client: httpx.AsyncClient, cfg: RelocateMeConfig, title_patterns: tuple[str, ...]) -> list[Posting]:
    urls = parse_sitemap(await get_text(client, SITEMAP_URL))
    wanted = [url for url in urls if title_matches(slug_title(url), title_patterns)][: cfg.max_job_pages]
    postings: list[Posting] = []
    for index, url in enumerate(wanted):
        if index and cfg.request_delay_seconds:
            await asyncio.sleep(cfg.request_delay_seconds)
        try:
            page = await get_text(client, url)
        except SourceError as exc:
            logger.warning("relocateme: skipped one job page: %s", exc)
            continue
        posting = parse_job_page(page, url)
        if posting is None:
            logger.warning("relocateme: no JobPosting on %s (page layout changed?)", url)
            continue
        postings.append(posting)
    return postings
