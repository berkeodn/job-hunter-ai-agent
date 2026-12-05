"""Check job sources from where the scrape runs: fetch each once and print counts and link hosts.

    python -m src.sources.probe                       # every source, enabled or not, + hiringcafe, jobicy-page
    python -m src.sources.probe workingnomads hiringcafe

For each source: how many postings came back, how many have a wanted title, how many survive the
pipeline's filters (title, age, location), which hosts their apply links point to, and where up to
`SAMPLES` of those links really land (redirects followed) and whether that page asks for an account.
No database, no Telegram, no model; the output names hosts and counts, never a job.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from src.matcher.profile import Profile, load_profile

from .http import new_client
from .models import Posting
from .pipeline import default_fetchers, drop_reason

SAMPLES = 3
NEAR_MISSES = 8
# Titles in the field that the title filter drops, shown so the owner can judge the filter.
_NEAR = re.compile(r"\b(data|ai|ml|machine learning|llm|genai|analytics)\b", re.I)
_WALL = re.compile(r"sign up to apply|log in to apply|create an account|create a free account|"
                   r"members only|upgrade to premium|subscribe to apply", re.I)
# HiringCafe has no public API: its site calls an internal search behind Cloudflare. The search path
# is a guess from the site's network calls, so each candidate is tried; the sitemaps are allowed by
# its robots.txt.
HIRINGCAFE_TRIES = (
    ("GET", "https://hiringcafe.com/"),
    ("GET", "https://hiringcafe.com/jobs-sitemap.xml"),
    ("GET", "https://hiringcafe.com/job-posting-sitemap.xml"),
    ("POST", "https://hiringcafe.com/api/search-jobs"),
    ("POST", "https://hiring.cafe/api/search-jobs"),
)
# The opening tags around Jobicy's "Apply Now" (its job pages, signed out) and any redirect path.
_JOBICY_APPLY_TAG = re.compile(r"<(?:a|button|div|span)\b[^>]*>(?:\s*<[^>]+>)*\s*Apply Now", re.I)
_JOBICY_REDIRECT = re.compile(r"https?://(?:www\.)?jobicy\.com/(?:go|apply|redirect|out)\b[^\"'\s<]*", re.I)
_SEARCH_BODY = {"size": 20, "page": 0, "searchState": {"searchQuery": "data engineer"}}


def _host(url: str) -> str:
    return (urlsplit(url or "").hostname or "?").lower()


async def _landing(client: httpx.AsyncClient, url: str) -> str:
    if not url.startswith(("http://", "https://")):
        return "not a web link"
    try:
        resp = await client.get(url)
    except (httpx.HTTPError, ValueError) as exc:
        return f"error {type(exc).__name__}"
    wall = " (asks for an account)" if _WALL.search(resp.text[:200_000]) else ""
    return f"{resp.status_code} {_host(str(resp.url))}{wall}"


async def probe_source(client: httpx.AsyncClient, name: str, fetch, profile: Profile, now: datetime) -> None:
    cfg = profile.sources
    try:
        postings: list[Posting] = await fetch(client, cfg)
    except Exception as exc:  # noqa: BLE001 - report and go on to the next source
        print(f"{name}: FAILED {type(exc).__name__}: {str(exc)[:160]}")
        return
    reasons = [(p, drop_reason(p, profile, cfg, now)) for p in postings]
    kept = [p for p, why in reasons if why is None]
    titled = len(postings) - sum(1 for _, why in reasons if why == "title")
    hosts = Counter(_host(p.apply_url or p.url) for p in kept).most_common(5)
    print(f"{name}: {len(postings)} fetched, {titled} wanted titles, {len(kept)} kept; apply hosts {hosts}")
    dropped = Counter(why for _, why in reasons if why and why != "title").most_common()
    print(f"  {name} dropped after the title: {dropped or 'none'}")
    near = sorted({p.title for p, why in reasons if why == "title" and _NEAR.search(p.title)})[:NEAR_MISSES]
    print(f"  {name} titles in the field the title filter drops: {near or 'none'}")
    for p in kept[:SAMPLES]:
        posted = p.posted_at.date().isoformat() if p.posted_at else "no date"
        print(f"  {name} sample: {p.title!r} @ {p.company!r}, {p.location!r}, {posted}, "
              f"description {len(p.description)} chars")
        print(f"  {name} apply link {_host(p.apply_url or p.url)} -> {await _landing(client, p.apply_url or p.url)}")


def _describe(resp) -> str:
    kind = resp.headers.get("content-type", "").split(";")[0]
    text = resp.text
    extra = ""
    if "xml" in kind:
        extra = f", {text.count('<loc>')} links"
    elif "json" in kind:
        data = resp.json()
        results = data.get("results") if isinstance(data, dict) else data
        extra = f", keys {sorted(data)[:8]}" if isinstance(data, dict) else ""
        extra += f", {len(results)} results" if isinstance(results, list) else ""
    elif "cf-mitigated" in resp.headers or "Just a moment" in text[:5000]:
        extra = ", Cloudflare challenge"
    return f"HTTP {resp.status_code} {kind} {len(text)}B{extra}"


def probe_hiringcafe() -> None:
    try:
        from curl_cffi import requests as cffi
    except ImportError:
        print("hiringcafe: curl_cffi not installed")
        return
    for method, url in HIRINGCAFE_TRIES:
        body = _SEARCH_BODY if method == "POST" else None
        try:
            resp = cffi.request(method, url, json=body, impersonate="chrome", timeout=30)
            print(f"hiringcafe {method} {url}: {_describe(resp)}")
        except Exception as exc:  # noqa: BLE001 - report each try and go on
            print(f"hiringcafe {method} {url}: FAILED {type(exc).__name__}: {str(exc)[:160]}")


async def probe_jobicy_page(client: httpx.AsyncClient, fetch, profile: Profile) -> None:
    """How a public Jobicy job page builds its Apply Now step (tag, href, data-*), signed out."""
    try:
        postings = await fetch(client, profile.sources)
        if not postings:
            print("jobicy-page: no Jobicy posting to look at")
            return
        resp = await client.get(postings[0].url)
    except Exception as exc:  # noqa: BLE001
        print(f"jobicy-page: FAILED {type(exc).__name__}: {str(exc)[:160]}")
        return
    tags = [m.group(0)[:400] for m in _JOBICY_APPLY_TAG.finditer(resp.text)][:6]
    redirects = sorted(set(_JOBICY_REDIRECT.findall(resp.text)))[:5]
    print(f"jobicy-page {urlsplit(str(resp.url)).path}: HTTP {resp.status_code}, {len(resp.text)}B")
    for tag in tags:
        print(f"  jobicy-page apply tag: {' '.join(tag.split())}")
    print(f"  jobicy-page redirect paths: {redirects or 'none'}")


_ATS_LINK = re.compile(r"https?://[^\"'\s<>]*(?:greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|"
                       r"smartrecruiters\.com|myworkdayjobs\.com|bamboohr\.com|recruitee\.com|personio\.|"
                       r"teamtailor\.com|breezy\.hr|jobvite\.com|icims\.com)[^\"'\s<>]*", re.I)
_APPLY_HREF = re.compile(r"<a\b[^>]*href=\"([^\"]+)\"[^>]*>(?:\s*<[^>]+>)*\s*Apply[^<]{0,40}", re.I)


def probe_himalayas_page(fetch_postings: list[Posting]) -> None:
    """Whether a Himalayas job page (the apply link, behind Cloudflare) opens for a Chrome-like
    client, and where its Apply button and any ATS link point."""
    try:
        from curl_cffi import requests as cffi
    except ImportError:
        print("himalayas-page: curl_cffi not installed")
        return
    for posting in fetch_postings[:2]:
        url = posting.apply_url or posting.url
        try:
            resp = cffi.get(url, impersonate="chrome", timeout=30)
        except Exception as exc:  # noqa: BLE001
            print(f"himalayas-page: FAILED {type(exc).__name__}: {str(exc)[:160]}")
            continue
        text = resp.text
        wall = " Cloudflare challenge" if "Just a moment" in text[:5000] or "cf-mitigated" in resp.headers else ""
        applies = sorted({_host(h) if h.startswith("http") else h for h in _APPLY_HREF.findall(text)})[:5]
        ats = sorted({_host(u) for u in _ATS_LINK.findall(text)})[:5]
        print(f"himalayas-page {urlsplit(url).path}: HTTP {resp.status_code}{wall}; Apply links {applies or 'none'}; "
              f"ATS hosts {ats or 'none'}")


async def main(names: list[str]) -> None:
    profile = load_profile()
    fetchers = default_fetchers(profile.sources, include_disabled=True)
    chosen = names or [*fetchers, "hiringcafe", "jobicy-page", "himalayas-page"]
    now = datetime.now(timezone.utc)
    async with new_client() as client:
        for name in chosen:
            if name == "hiringcafe":
                probe_hiringcafe()
            elif name == "jobicy-page":
                await probe_jobicy_page(client, fetchers["jobicy"], profile)
            elif name == "himalayas-page":
                postings = await fetchers["himalayas"](client, profile.sources)
                probe_himalayas_page([p for p in postings if drop_reason(p, profile, profile.sources, now) is None])
            elif name in fetchers:
                await probe_source(client, name, fetchers[name], profile, now)
            else:
                print(f"{name}: unknown source (known: {', '.join([*fetchers, 'hiringcafe'])})")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(sys.argv[1:]))
