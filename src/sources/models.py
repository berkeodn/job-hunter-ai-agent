"""Common record every source produces, plus small parsing helpers."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# Telegram buttons carry "apply:<job_id>" and callback_data is capped at 64 bytes.
MAX_JOB_ID_BYTES = 56


@dataclass(frozen=True)
class Posting:
    source: str
    external_id: str
    title: str
    company: str
    location: str
    url: str
    apply_url: str = ""
    description: str = ""
    posted_at: datetime | None = None
    remote: bool | None = None
    # Countries the employer hires from (remote boards); empty = not stated / worldwide.
    location_restrictions: tuple[str, ...] = ()
    visa_sponsorship: bool | None = None

    @property
    def job_id(self) -> str:
        """'<source>:<external id>', or '<source>:<hash>' when that would not fit a Telegram button."""
        raw = f"{self.source}:{self.external_id}"
        if len(raw.encode("utf-8")) <= MAX_JOB_ID_BYTES:
            return raw
        digest = hashlib.sha256(self.external_id.encode("utf-8")).hexdigest()[:20]
        return f"{self.source}:{digest}"


_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_RE = re.compile(r"(?i)<\s*(br|/p|p|/li|li|/div|/h\d)\b[^>]*>")
_SPACES_RE = re.compile(r"[ \t\r\f\v]+")


def html_to_text(raw: str | None) -> str:
    """Plain text from an HTML fragment, keeping paragraph breaks."""
    if not raw:
        return ""
    # Some boards (Greenhouse) send the HTML itself entity-encoded: "&lt;p&gt;".
    text = html.unescape(raw) if "&lt;" in raw else raw
    text = _BLOCK_RE.sub("\n", text)
    text = html.unescape(_TAG_RE.sub("", text))
    lines = (_SPACES_RE.sub(" ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def from_epoch(value: int | float | str | None) -> datetime | None:
    """Datetime from epoch seconds or milliseconds."""
    if value in (None, ""):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num > 1e12:
        num /= 1000
    return datetime.fromtimestamp(num, tz=timezone.utc)


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def from_rfc822(value: str | None) -> datetime | None:
    """Datetime from an RSS date ("Wed, 02 Dec 2026 21:00:20 +0000")."""
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
