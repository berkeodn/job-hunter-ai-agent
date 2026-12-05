"""Remote OK: https://remoteok.com/api (free, no key). The latest ~100 remote jobs in one JSON list
whose first item is the terms notice. Terms: link back to the job on Remote OK and name Remote OK
as the source, so `url` (the Remote OK page) is what the Telegram card links to."""

from __future__ import annotations

import httpx

from .config import RemoteOkConfig
from .filters import visa_signal
from .http import get_json
from .models import Posting, from_epoch, from_iso, html_to_text

API_URL = "https://remoteok.com/api"


def _posting(job: dict) -> Posting | None:
    if not job.get("id") or not (job.get("position") or "").strip():
        return None
    url = job.get("url") or ""
    description = html_to_text(job.get("description"))
    return Posting(
        source="remoteok",
        external_id=str(job["id"]),
        title=job["position"].strip(),
        company=(job.get("company") or "").strip(),
        location=(job.get("location") or "").strip(),
        url=url,
        apply_url=job.get("apply_url") or url,
        description=description,
        posted_at=from_epoch(job.get("epoch")) or from_iso(job.get("date")),
        remote=True,
        visa_sponsorship=visa_signal(description),
    )


def parse(data: list) -> list[Posting]:
    """Jobs from the feed; the terms notice (no id) and malformed items are left out."""
    items = data if isinstance(data, list) else []
    postings = (_posting(item) for item in items if isinstance(item, dict))
    return [p for p in postings if p]


async def fetch(client: httpx.AsyncClient, cfg: RemoteOkConfig) -> list[Posting]:
    return parse(await get_json(client, API_URL))
