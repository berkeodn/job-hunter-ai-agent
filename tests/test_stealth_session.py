"""The saved LinkedIn session as Playwright takes it: browser-use writes cookies back with a
partitionKey object, which Playwright refuses (run 47391650410 stopped on it)."""

import asyncio
import json
import re
from pathlib import Path

import pytest

from src.applicant.browser.stealth import session_state

_COOKIE = {"name": "li_at", "value": "x", "domain": ".linkedin.com", "path": "/", "expires": -1,
           "httpOnly": True, "secure": True, "sameSite": "None"}


def _write(tmp_path: Path, data) -> Path:
    path = tmp_path / "linkedin_session.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_partition_keys_are_dropped_and_the_rest_kept(tmp_path: Path) -> None:
    cookie = {**_COOKIE, "partitionKey": {"topLevelSite": "https://linkedin.com", "hasCrossSiteAncestor": False},
              "_crHasCrossSiteAncestor": False}
    state = session_state(_write(tmp_path, {"cookies": [cookie], "origins": [{"origin": "https://x", "localStorage": []}]}))
    assert state == {"cookies": [_COOKIE], "origins": [{"origin": "https://x", "localStorage": []}]}


def test_no_file_or_a_broken_one_means_no_session(tmp_path: Path) -> None:
    assert session_state(tmp_path / "missing.json") is None
    assert session_state(_write(tmp_path, "{not json")) is None
    assert session_state(_write(tmp_path, ["not", "a", "state"])) is None


def test_playwright_takes_the_cleaned_session(tmp_path: Path) -> None:
    from playwright.async_api import async_playwright

    cookie = {**_COOKIE, "partitionKey": {"topLevelSite": "https://linkedin.com", "hasCrossSiteAncestor": False}}
    state = session_state(_write(tmp_path, {"cookies": [cookie], "origins": []}))

    async def go():
        async with async_playwright() as pw:
            browser = None
            for kwargs in ({"channel": "chrome"}, {}):
                try:
                    browser = await pw.chromium.launch(headless=True, **kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                pytest.skip("no Chrome or Chromium for Playwright")
            try:
                context = await browser.new_context(storage_state=state)
                return [c["name"] for c in await context.cookies()]
            finally:
                await browser.close()

    assert asyncio.run(go()) == ["li_at"]


def test_the_jobicy_lookup_loads_its_session_the_same_way() -> None:
    src = (Path(__file__).resolve().parents[1] / "src/applicant/jobicy_link.py").read_text("utf-8")
    assert "storage_state=session_state(session_file)" in src


async def _in_browser(work):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = None
        for kwargs in ({"channel": "chrome"}, {}):
            try:
                browser = await pw.chromium.launch(headless=True, **kwargs)
                break
            except Exception:
                continue
        if browser is None:
            pytest.skip("no Chrome or Chromium for Playwright")
        try:
            return await work(browser)
        finally:
            await browser.close()


def test_origins_without_local_storage_get_an_empty_list(tmp_path: Path) -> None:
    # Run 47401966449: an origin saved without "localStorage" stopped the form engine
    # ("storageState.origins[3].localStorage: expected array, got undefined").
    origins = [{"origin": "https://a"}, {"origin": "https://b", "localStorage": None},
               {"origin": "https://c", "localStorage": [{"name": "k", "value": "v"}, "junk"]},
               {"localStorage": []}, "junk"]
    state = session_state(_write(tmp_path, {"cookies": [_COOKIE], "origins": origins}))
    assert state["origins"] == [{"origin": "https://a", "localStorage": []},
                                {"origin": "https://b", "localStorage": []},
                                {"origin": "https://c", "localStorage": [{"name": "k", "value": "v"}]}]


def test_playwright_takes_a_session_whose_origin_had_no_local_storage(tmp_path: Path) -> None:
    state = session_state(_write(tmp_path, {"cookies": [_COOKIE], "origins": [{"origin": "https://x.com"}]}))

    async def work(browser):
        context = await browser.new_context(storage_state=state)
        return [c["name"] for c in await context.cookies()]

    assert asyncio.run(_in_browser(work)) == ["li_at"]


_PLAYWRIGHT_PATTERNS = ("_SUBMIT_TEXT", "_SUBMIT_NAME", "_APPLY_BUTTON")


@pytest.mark.parametrize("name", _PLAYWRIGHT_PATTERNS)
def test_patterns_given_to_the_browser_have_no_inline_flags(name: str) -> None:
    # `(?i)` is not valid in a JavaScript regex: Playwright raises InvalidSelectorError on it.
    from src.applicant.form_fill import browser

    pattern = getattr(browser, name)
    assert not pattern.pattern.startswith("(?") and pattern.flags & re.I


@pytest.mark.parametrize(("name", "html", "label"), [
    ("_SUBMIT_TEXT", "<button>Save</button><button>SUBMIT APPLICATION</button>", "SUBMIT APPLICATION"),
    ("_SUBMIT_NAME", "<button>Save</button><button>Submit Application</button>", "Submit Application"),
    ("_APPLY_BUTTON", "<button>Save</button><a href='#'>Apply Now</a>", "Apply Now"),
])
def test_the_form_engine_finds_its_buttons_in_a_real_browser(name: str, html: str, label: str) -> None:
    # Runs 47397838376 and 47401966449: every lookup with an inline `(?i)` raised InvalidSelectorError,
    # so the form engine handed each form to the agent at the last step.
    from src.applicant.form_fill import browser as form_browser

    pattern = getattr(form_browser, name)

    async def work(browser):
        page = await browser.new_page()
        await page.set_content(html)
        found = page.get_by_role("button", name=pattern).or_(page.get_by_role("link", name=pattern))
        return await found.all_inner_texts()

    assert asyncio.run(_in_browser(work)) == [label]
