"""Company career boards on Greenhouse, Lever and Ashby (public posting APIs, no key)."""

from __future__ import annotations

import asyncio
import logging

import httpx

from .config import AtsConfig
from .http import SourceError, get_json
from .models import Posting, from_epoch, from_iso, html_to_text

logger = logging.getLogger(__name__)

GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
LEVER_URL = "https://api.lever.co/v0/postings/{board}"
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{board}"
_CONCURRENCY = 8


def _company_from_board(board: str) -> str:
    return board.replace("-", " ").title()


def parse_greenhouse(data: dict, board: str) -> list[Posting]:
    postings: list[Posting] = []
    for job in data.get("jobs") or []:
        if not job.get("id") or not job.get("title"):
            continue
        url = job.get("absolute_url") or ""
        location = ((job.get("location") or {}).get("name") or "").strip()
        postings.append(Posting(
            source="greenhouse",
            external_id=f"{board}:{job['id']}",
            title=job["title"].strip(),
            company=(job.get("company_name") or _company_from_board(board)).strip(),
            location=location,
            url=url,
            apply_url=url,
            description=html_to_text(job.get("content")),
            posted_at=from_iso(job.get("first_published") or job.get("updated_at")),
            remote=True if "remote" in location.lower() else None,
        ))
    return postings


def _lever_description(job: dict) -> str:
    """Intro, then the requirement lists, then the closing text: Lever splits them apart."""
    parts = [job.get("descriptionPlain") or html_to_text(job.get("description"))]
    for block in job.get("lists") or []:
        if isinstance(block, dict):
            parts.append(f"{block.get('text') or ''}\n{html_to_text(block.get('content'))}".strip())
    parts.append(job.get("additionalPlain") or html_to_text(job.get("additional")))
    return "\n\n".join(p for p in parts if p)


def parse_lever(data: list, board: str) -> list[Posting]:
    postings: list[Posting] = []
    for job in data or []:
        if not job.get("id") or not job.get("text"):
            continue
        cats = job.get("categories") or {}
        workplace = (job.get("workplaceType") or "").lower()
        location = cats.get("location") or ", ".join(x for x in cats.get("allLocations") or [] if isinstance(x, str))
        postings.append(Posting(
            source="lever",
            external_id=f"{board}:{job['id']}",
            title=job["text"].strip(),
            company=_company_from_board(board),
            location=location,
            url=job.get("hostedUrl") or "",
            apply_url=job.get("applyUrl") or job.get("hostedUrl") or "",
            description=_lever_description(job),
            posted_at=from_epoch(job.get("createdAt")),
            remote={"remote": True, "onsite": False, "hybrid": False}.get(workplace),
        ))
    return postings


def _ashby_remote(job: dict) -> bool | None:
    workplace = (job.get("workplaceType") or "").lower()
    if workplace:
        return workplace == "remote"
    return job.get("isRemote")


def parse_ashby(data: dict, board: str) -> list[Posting]:
    postings: list[Posting] = []
    for job in data.get("jobs") or []:
        if not job.get("id") or not job.get("title") or job.get("isListed") is False:
            continue
        secondary = [s.get("location", "") for s in job.get("secondaryLocations") or [] if isinstance(s, dict)]
        location = " | ".join(x for x in [job.get("location") or "", *secondary] if x)
        postings.append(Posting(
            source="ashby",
            external_id=f"{board}:{job['id']}",
            title=job["title"].strip(),
            company=_company_from_board(board),
            location=location,
            url=job.get("jobUrl") or "",
            apply_url=job.get("applyUrl") or job.get("jobUrl") or "",
            description=job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml")),
            posted_at=from_iso(job.get("publishedAt")),
            # isRemote is also true for hybrid roles; workplaceType is the precise field.
            remote=_ashby_remote(job),
        ))
    return postings


async def _board(client: httpx.AsyncClient, sem: asyncio.Semaphore, kind: str, board: str) -> list[Posting]:
    async with sem:
        try:
            if kind == "greenhouse":
                return parse_greenhouse(await get_json(client, GREENHOUSE_URL.format(board=board), {"content": "true"}), board)
            if kind == "lever":
                return parse_lever(await get_json(client, LEVER_URL.format(board=board), {"mode": "json"}), board)
            return parse_ashby(await get_json(client, ASHBY_URL.format(board=board)), board)
        except SourceError as exc:
            # One dead board (renamed company, outage) must not drop the other boards.
            logger.warning("ATS board %s/%s skipped: %s", kind, board, exc)
            return []
        except Exception:  # noqa: BLE001 - malformed data from one board must not drop the rest
            logger.exception("ATS board %s/%s skipped: unexpected data", kind, board)
            return []


async def fetch(client: httpx.AsyncClient, cfg: AtsConfig) -> list[Posting]:
    sem = asyncio.Semaphore(_CONCURRENCY)
    boards = [("greenhouse", b) for b in cfg.greenhouse] + [("lever", b) for b in cfg.lever] + [("ashby", b) for b in cfg.ashby]
    results = await asyncio.gather(*(_board(client, sem, kind, b) for kind, b in boards))
    return [p for batch in results for p in batch]
