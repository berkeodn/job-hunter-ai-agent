"""One-time: open a browser, sign in to a site yourself, save the session (cookies + localStorage).

Usage (on the Windows machine, in Desktop\\job_finder):
    venv\\Scripts\\python save_site_session.py jobicy

Sign in in the browser that opens (handle any CAPTCHA or e-mail code yourself), then press Enter
in this terminal. The session goes to <site>_session.json in this folder, where the apply runner
copies it from. The file holds your login cookies: it stays on this machine (git-ignored, never
uploaded). Run it again when the bot says the session expired.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Fields that CDP / browser-use cannot deserialize.
_COOKIE_STRIP_KEYS = frozenset({"partitionKey", "_crHasCrossSiteAncestor"})


@dataclass(frozen=True)
class Site:
    start_url: str
    file: str
    domain: str
    hint: str


SITES: dict[str, Site] = {
    "jobicy": Site("https://jobicy.com/", "jobicy_session.json", "jobicy.com",
                   "Click 'Sign in' at the top of the page and sign in to your Jobicy account."),
    "linkedin": Site("https://www.linkedin.com/login", "linkedin_session.json", "linkedin.com",
                     "Sign in to LinkedIn until you see your feed."),
}


def clean_state(state: dict[str, Any]) -> dict[str, Any]:
    """A copy of a Playwright storage state without the cookie fields CDP cannot load."""
    cookies = [{k: v for k, v in c.items() if k not in _COOKIE_STRIP_KEYS} for c in state.get("cookies", [])]
    return {**state, "cookies": cookies}


def site_cookie_count(state: dict[str, Any], domain: str) -> int:
    return sum(1 for c in state.get("cookies", []) if str(c.get("domain", "")).lstrip(".").endswith(domain))


def pick_site(argv: list[str]) -> Site | None:
    return SITES.get(argv[1].strip().lower()) if len(argv) == 2 else None


async def _capture(site: Site) -> dict[str, Any]:
    from playwright.async_api import async_playwright

    from src.applicant.browser.stealth import _LAUNCH_ARGS, _STEALTH_JS, _USER_AGENT

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False, args=_LAUNCH_ARGS)
        context = await browser.new_context(
            user_agent=_USER_AGENT, viewport={"width": 1280, "height": 800}, locale="en-US",
            timezone_id="Europe/Istanbul", color_scheme="light",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9,tr;q=0.8"},
        )
        await context.add_init_script(_STEALTH_JS)
        page = await context.new_page()
        await page.goto(site.start_url)
        print(f"\nBrowser opened. {site.hint}")
        await asyncio.to_thread(input, "When you are signed in, press Enter here to save the session... ")
        state = await context.storage_state()
        await browser.close()
    return state


def main(argv: list[str]) -> int:
    site = pick_site(argv)
    if site is None:
        print(f"Usage: python save_site_session.py <{'|'.join(SITES)}>")
        return 2
    state = clean_state(asyncio.run(_capture(site)))
    if not site_cookie_count(state, site.domain):
        print(f"No {site.domain} cookies in the browser: are you signed in? Nothing saved.")
        return 1
    path = Path(site.file)
    path.write_text(json.dumps(state), encoding="utf-8")
    print(f"Saved {path.resolve()} ({site_cookie_count(state, site.domain)} {site.domain} cookies). Keep it private.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
