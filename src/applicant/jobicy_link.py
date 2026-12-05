"""The employer's application link of a Jobicy job, found with the owner's saved Jobicy session.

Since 2026-12 Jobicy shows the employer's application only to signed-in members: for anyone else
"Apply Now" opens a sign-in box, and the free API gives only the Jobicy page. The owner signs in once
(`save_site_session.py jobicy` -> jobicy_session.json, copied in by apply.yml). Before a Jobicy job
is drafted or applied to, code opens its page with that session, presses Apply Now and keeps the
employer's link as the job's apply_url, so the form engine or the agent applies on the employer's
site. When code finds nothing, the AI agent tries with the same session (`jobicy_agent.py`). The
agent itself never signs in to Jobicy. Without a session, or when it has expired, the job goes to
the owner with a note saying how to save the session again.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from config import settings

from .jobicy_shadow import find_shadow_apply

logger = logging.getLogger(__name__)

SESSION_FILE = Path("jobicy_session.json")
JOBICY_HOST = "jobicy.com"
WAIT_S = 30.0           # Apply Now showed "Processing..." for ~15 s before the employer's tab opened
APPEAR_S = 15.0         # the page's script adds the Apply Now button some seconds after the opener
_WHEEL_PX = 500
_POLL_S = 0.5
_APPLY_TEXT = re.compile(
    r"apply now|continue (to|on) (the )?(employer|application)|apply on (the )?(employer|company)"
    r"|go to (the )?application", re.I)
# Any element whose whole text is "Apply Now": signed in it may be a <div> with a click handler.
_BARE_APPLY = re.compile(r"^\s*apply now\s*$", re.I)
# Controls styled as the apply step whatever they say (signed in, it may not read "Apply Now").
_APPLY_STYLED = "a[class*=apply], button[class*=apply], a[id*=apply], button[id*=apply]"
# The page's application block; a plain link out of Jobicy in it is the employer's application.
_BLOCK = "#job-application, [class*=jv-application]"
_SECTION_LINKS = "#job-application a[href^=http], [class*=jv-application] a[href^=http]"
_SCROLL_MS = 5000
# The top link that opens the application block (signed in, it is what adds Apply Now).
_OPEN_BLOCK = re.compile(r"apply for this (job|position|role)", re.I)
# A window that opens after Apply Now (Jobicy's safety tips) and its button on to the employer.
_DIALOG = "[role=dialog], dialog[open], [aria-modal=true], [class*=modal], [class*=popup]"
_CONTINUE = re.compile(r"continue|proceed|i understand|got it|go to (the )?(employer|application)"
                       r"|visit (the )?(employer|company)|apply now", re.I)
# Never pressed, whatever the window says: signing in or up is the owner's business.
_NEVER_PRESS = re.compile(r"google|apple|linkedin|facebook|github|microsoft|e-?mail|sign|log ?in|register"
                          r"|create|account|password", re.I)
_SIGN_IN = re.compile(r"sign in or create a free account|sign in to continue", re.I)
RESAVE = "run `python save_site_session.py jobicy` on the Windows machine"
NO_SESSION = f"Jobicy shows the employer's link only to members: {RESAVE}"
EXPIRED = f"Jobicy session expired: {RESAVE}"
NOT_FOUND = "No employer link after Apply Now on Jobicy"
# link_or_hand_over: nothing decided (the AI models were busy); the job stays approved for a later run.
LATER = "Jobicy link: looked up again on a later run"
# link_or_hand_over: the employer's page says the posting is gone; the job is marked closed.
CLOSED = "Jobicy link: the employer's posting is closed"


@dataclass(frozen=True)
class Resolution:
    url: str | None
    problem: str = ""
    later: bool = False  # nothing was learned (the models were busy): worth another try


def is_jobicy(url: str | None) -> bool:
    host = (urlsplit(url or "").hostname or "").lower()
    return host == JOBICY_HOST or host.endswith("." + JOBICY_HOST)


def external(url: str | None) -> str | None:
    """`url` when it is a web page outside Jobicy (the employer's), else None."""
    parts = urlsplit(url or "")
    return url if parts.scheme in ("http", "https") and parts.hostname and not is_jobicy(url) else None


def closed_posting(url: str) -> bool:
    """The employer's page a removed posting lands on: Greenhouse sends it to the company's board
    with ?error=true (Monzo, 2026-12-04)."""
    return parse_qs(urlsplit(url).query).get("error") == ["true"]


def needs_link(job: Any) -> bool:
    return is_jobicy(job.apply_url or job.url)


# What the page offered when no link was found, for the run log: the application block's controls
# (else the page's apply controls) as tag#id.class "text" href, and whether Jobicy showed the
# signed-out gate. No personal data: the header, where a member's name could be, is not read.
_DESCRIBE_JS = """() => {
  const block = document.querySelector('#job-application, [class*=jv-application]');
  const own = e => [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').trim();
  const wanted = e => /apply|continue|employer|application/i.test(own(e))
                      || /apply/i.test((typeof e.className === 'string' ? e.className : '') + ' ' + (e.id || ''));
  const items = [...(block || document).querySelectorAll('*')].filter(wanted)
    .slice(0, 20).map(e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '')
      + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).join('.') : '')
      + ' "' + (own(e) || (e.innerText || '').trim()).slice(0, 40) + '" href=' + (e.getAttribute('href') || '-')
      + (e.onclick || e.getAttribute('onclick') ? ' onclick' : '')
      + (getComputedStyle(e).cursor === 'pointer' ? ' pointer' : '')
      + (e.offsetWidth || e.offsetHeight ? '' : ' hidden'));
  const gate = document.querySelector('#jv-open-apply-auth') ? 'yes' : 'no';
  return (items.join('; ') || 'none') + ' | application block: ' + (block ? 'yes' : 'no')
    + ' | signed-out gate: ' + gate;
}"""


async def _is_bare(control: Any) -> bool:
    return (await control.inner_text()).strip().lower() == "apply now"


async def _apply_controls(page: Any) -> list[Any]:
    """Visible links and buttons that read like the step to the employer's application, a bare
    "Apply Now" first (the job text often ends with an "Apply now >" link back to the same page), and
    before them all an Apply Now inside a shadow root, which the locators cannot see."""
    controls = page.locator("a, button, [role=button]").filter(has_text=_APPLY_TEXT).or_(
        page.locator(_APPLY_STYLED)).or_(page.get_by_text(_BARE_APPLY))     # any element reading "Apply Now"
    found = []
    for i in range(await controls.count()):
        control = controls.nth(i)
        if await control.is_visible():
            found.append((not await _is_bare(control), i, control))
    shadow = await find_shadow_apply(page)      # Apply Now in a closed shadow root (2026-12-04)
    return [*([shadow] if shadow else []), *(control for _, _, control in sorted(found, key=lambda item: item[:2]))]


async def _press_opener(page: Any) -> str:
    """Press "Apply for this job" (a click, else a script click as the agent did); what happened."""
    opener = page.locator("a, button").filter(has_text=_OPEN_BLOCK).first
    if not await opener.count():
        return "no 'Apply for this job'"
    try:
        await opener.click(timeout=_SCROLL_MS)
        return "pressed 'Apply for this job'"
    except Exception as exc:  # noqa: BLE001 - hidden or covered: the page's own click still works
        await opener.evaluate("e => e.click()")
        return f"script-pressed 'Apply for this job' ({type(exc).__name__})"


async def _reveal_application(page: Any) -> None:
    """Press "Apply for this job" and bring the application block on screen, as a member does:
    signed in, Jobicy adds the Apply Now button only after that press (seen 2026-12-03)."""
    try:
        logger.info("Jobicy page: %s", await _press_opener(page))
        block = page.locator(_BLOCK).first
        if await block.count():
            await block.scroll_into_view_if_needed(timeout=_SCROLL_MS)
        else:
            await page.mouse.wheel(0, 20000)
    except Exception as exc:  # noqa: BLE001 - a page that will not scroll is still searched
        logger.info("Could not open the Jobicy application block: %s", type(exc).__name__)


async def _continue_in_dialog(page: Any, pressed: set[str]) -> None:
    """Press the button of a window that opened after Apply Now (safety tips) that goes on to the
    employer; never its close button, and each button once."""
    buttons = page.locator(_DIALOG).locator("a, button, [role=button]").filter(has_text=_CONTINUE)
    for i in range(await buttons.count()):
        button = buttons.nth(i)
        label = (await button.inner_text()).strip()[:60]
        if label not in pressed and not _NEVER_PRESS.search(label) and await button.is_visible():
            pressed.add(label)
            logger.info("Pressing %r in the window Jobicy opened", label)
            await button.click()
            return


async def _controls_when_ready(page: Any, wait_s: float) -> list[Any]:
    """The apply controls once a bare "Apply Now" is there, or whatever there is after `wait_s`;
    scrolling a little now and then, as a reader does (lazy parts of the page load on scroll)."""
    for tick in range(int(wait_s / _POLL_S)):
        controls = await _apply_controls(page)
        if controls and await _is_bare(controls[0]):
            logger.info("Jobicy page: Apply Now after %.1f s", tick * _POLL_S)
            return controls
        if tick % 4 == 3:
            await page.mouse.wheel(0, _WHEEL_PX)
        await asyncio.sleep(_POLL_S)
    return await _apply_controls(page)


async def _followed(context: Any, url: str) -> str | None:
    """Where a Jobicy redirect link ends up (opened in its own tab)."""
    page = await context.new_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=WAIT_S * 1000)
        return external(page.url)
    finally:
        await page.close()


async def _href_target(context: Any, page: Any, control: Any) -> str | None:
    """The employer link straight from an <a href>, following a Jobicy redirect; None for the
    job page itself, an anchor (#) or a button."""
    href = await control.get_attribute("href")
    if not href or href.startswith(("#", "javascript:")):
        return None
    url = urljoin(page.url, href)
    if external(url):
        return url
    same_page = url.split("#")[0].rstrip("/") == page.url.split("#")[0].rstrip("/")
    return None if same_page else await _followed(context, url)


async def _after_click(context: Any, page: Any, before: int, wait_s: float) -> Resolution | None:
    """Watch a pressed Apply Now: a new tab or this tab reaching the employer, the sign-in box, or
    a window in between whose continue button is pressed."""
    pressed: set[str] = set()
    for _ in range(int(wait_s / _POLL_S)):
        for opened in context.pages[before:]:
            if external(opened.url):
                return Resolution(opened.url)
        if external(page.url):
            return Resolution(page.url)
        if await page.get_by_text(_SIGN_IN).first.is_visible():
            return Resolution(None, EXPIRED)
        await _continue_in_dialog(page, pressed)
        await asyncio.sleep(_POLL_S)
    return None


async def _section_link(page: Any) -> str | None:
    links = page.locator(_SECTION_LINKS)
    for i in range(await links.count()):
        url = external(urljoin(page.url, await links.nth(i).get_attribute("href") or ""))
        if url:
            return url
    return None


async def _press(context: Any, page: Any, control: Any, wait_s: float) -> Resolution | None:
    """The employer behind one control: its href, or else what pressing it opens. Links back into
    Jobicy are pressed too, since their click handler may be what opens the employer; a jump to a
    part of the page (#job-application) is not."""
    href = await control.get_attribute("href") or ""
    if href.startswith("#") and len(href) > 1:
        return None
    url = await _href_target(context, page, control)
    if url:
        return Resolution(url)
    before = len(context.pages)
    await control.click()
    return await _after_click(context, page, before, wait_s)


async def find_employer_link(context: Any, job_url: str, wait_s: float = WAIT_S) -> Resolution:
    """Open the Jobicy job page in `context` (signed in) and find the employer's link."""
    page = await context.new_page()
    await page.goto(job_url, wait_until="domcontentloaded", timeout=wait_s * 1000)
    await _reveal_application(page)
    controls = await _controls_when_ready(page, min(APPEAR_S, wait_s))
    linked = await _section_link(page)
    if linked:
        return Resolution(linked)
    for control in controls:
        found = await _press(context, page, control, wait_s)
        if found:
            return found
    if await page.get_by_text(_SIGN_IN).first.is_visible():
        return Resolution(None, EXPIRED)
    path = urlsplit(page.url).path
    logger.info("No Jobicy employer link on %s; apply controls: %s", path, await page.evaluate(_DESCRIBE_JS))
    return Resolution(None, NOT_FOUND)


async def find_with_session(job_url: str, session_file: Path = SESSION_FILE) -> Resolution:
    """find_employer_link in a browser that carries the saved Jobicy session; never raises."""
    if not session_file.exists():
        return Resolution(None, NO_SESSION)
    from playwright.async_api import async_playwright

    from .browser.stealth import _LAUNCH_ARGS, _STEALTH_JS, _USER_AGENT, session_state

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=settings.headless, args=_LAUNCH_ARGS)
            try:
                context = await browser.new_context(
                    storage_state=session_state(session_file), user_agent=_USER_AGENT, locale="en-US",
                    viewport={"width": 1280, "height": 800}, timezone_id="Europe/Istanbul")
                await context.add_init_script(_STEALTH_JS)
                return await find_employer_link(context, job_url)
            finally:
                await browser.close()
    except Exception as exc:  # noqa: BLE001 - a broken page or browser must not stop the run
        logger.warning("Jobicy link lookup failed: %s", type(exc).__name__)
        return Resolution(None, f"{NOT_FOUND} ({type(exc).__name__})")


Find = Callable[[str], Awaitable[Resolution]]


async def find_with_fallback(job_url: str, code: Find = find_with_session, agent: Find | None = None) -> Resolution:
    """Code first; when it finds no link (session fine), the AI agent looks with the same session.
    No session or an expired one goes straight to the owner: the agent could not get in either."""
    found = await code(job_url)
    if found.url or not found.problem.startswith(NOT_FOUND):
        return found
    if agent is None:
        from .jobicy_agent import find_with_agent as agent
    logger.info("No Jobicy employer link by code; the agent looks")
    return await agent(job_url)


def _still_worth_waiting(job: Any) -> bool:
    """As for a letter no model could write: tried again until letter_wait_hours after the press."""
    from .approval_age import still_waiting

    return still_waiting(getattr(job, "approved_at", None), settings.letter_wait_hours, datetime.now(timezone.utc))


async def link_or_hand_over(job: Any, session: Any, find: Find = find_with_fallback) -> str | None:
    """None when the job can go on: not a Jobicy job, or its employer link is now its apply_url.
    LATER when the models were busy: the job is left as it is for a later run. CLOSED when the
    employer's page says the posting is gone: the job is marked closed. Otherwise the job is
    marked manual and the reason for the owner is returned."""
    if not needs_link(job):
        return None
    found = await find(job.url or job.apply_url)
    if found.url and closed_posting(found.url):
        job.apply_status = "closed"
        session.commit()
        logger.info("Jobicy job closed at the employer (%s): %s @ %s", urlsplit(found.url).hostname,
                    job.title, job.company)
        return CLOSED
    if found.url:
        job.apply_url = found.url
        session.commit()
        logger.info("Jobicy employer link found (%s)", urlsplit(found.url).hostname)
        return None
    if found.later and _still_worth_waiting(job):
        logger.info("%s, the job stays approved: %s", found.problem, LATER)
        return LATER
    job.apply_status = "manual"
    session.commit()
    logger.info("Handed to the user (%s): %s @ %s", found.problem, job.title, job.company)
    return found.problem


def main(argv: list[str]) -> int:
    """`python -m src.applicant.jobicy_link <Jobicy job URL>`: code only (no AI, no application),
    with the saved session; for the "Jobicy link check" workflow on the Desktop runner."""
    if len(argv) != 2 or not is_jobicy(argv[1]):
        print("Usage: python -m src.applicant.jobicy_link https://jobicy.com/jobs/<id>-<slug>")
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    found = asyncio.run(find_with_session(argv[1]))
    print(f"Employer link: {found.url}" if found.url else f"No link: {found.problem}")
    return 0 if found.url else 1


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv))
