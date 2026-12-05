"""How google-genai failures are told apart: transport errors and the daily free quota."""

from __future__ import annotations

import httpx
from google.genai.errors import APIError

# Network failures before any API answer; google-genai may use httpx or httpx2.
TRANSPORT_ERRORS: tuple[type[Exception], ...] = (httpx.HTTPError,)
try:
    import httpx2

    TRANSPORT_ERRORS = (*TRANSPORT_ERRORS, httpx2.HTTPError)
except ImportError:  # pragma: no cover - only httpx installed
    pass


def is_daily_quota(err: APIError) -> bool:
    """A 429 for the per-day quota: waiting minutes will not help, only tomorrow will."""
    return err.code == 429 and "PerDay" in str(err.details)
