"""Shared HTTP helper for the source fetchers."""

from __future__ import annotations

from typing import Any

import httpx

USER_AGENT = "job-hunter-ai-agent/1.0 (personal job search; github.com/berkeodn/job-hunter-ai-agent)"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# For a public API whose firewall turns away non-browser clients (Landing.jobs answers 403).
BROWSER_JSON_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/125.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


class SourceError(Exception):
    """A source could not be fetched or returned something unexpected."""


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


async def _get(client: httpx.AsyncClient, url: str, params: dict | None,
               headers: dict | None = None) -> httpx.Response:
    try:
        resp = await client.get(url, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise SourceError(f"{url}: {type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise SourceError(f"{url}: HTTP {resp.status_code}")
    return resp


async def get_json(client: httpx.AsyncClient, url: str, params: dict | None = None,
                   headers: dict | None = None) -> Any:
    resp = await _get(client, url, params, headers)
    try:
        return resp.json()
    except ValueError as exc:
        raise SourceError(f"{url}: response is not JSON") from exc


async def get_text(client: httpx.AsyncClient, url: str, params: dict | None = None) -> str:
    """The body as text (RSS feeds)."""
    return (await _get(client, url, params)).text


async def post_json(client: httpx.AsyncClient, url: str, body: dict, headers: dict | None = None) -> Any:
    """A JSON POST (a public search API) and its JSON answer."""
    try:
        resp = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise SourceError(f"{url}: {type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise SourceError(f"{url}: HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError as exc:
        raise SourceError(f"{url}: response is not JSON") from exc
