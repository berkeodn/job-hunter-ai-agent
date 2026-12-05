"""When code finds no employer link on a Jobicy job, the AI agent looks with the same saved session.

The agent opens the job page, presses "Apply for this job" and then "Apply Now" in the application
block, and reports the employer page that opens. It fills nothing and never signs in. The address
it reports counts only if the browser really visited that host (a model cannot make one up) and
it is outside Jobicy. Then the usual flow goes on: letter, review, the form engine or the agent on
the employer's site. Only a few steps, so it costs little of the free model quota.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from config import settings
from src.debug_bundle import keep_step_screenshots

from .agent_llm import ALL_MODELS_FAILED
from .base import SCREENSHOT_DIR
from .jobicy_link import EXPIRED, NO_SESSION, SESSION_FILE, Resolution, external

logger = logging.getLogger(__name__)

AGENT_STEPS = 20  # a busy-model step counts too (4 of 15 on 2026-12-03)
AGENT_TIMEOUT_S = 300
AGENT_NOT_FOUND = "No employer link on Jobicy, even for the agent"
AGENT_BUSY = "The AI models were busy, so the agent could not look for the Jobicy link"
_REPORTED = re.compile(r"EMPLOYER_URL:\s*(\S+)")


def task_text(job_url: str) -> str:
    from .adapters.agent_secrets import UNTRUSTED_PAGES_BLOCK

    return (
        f"Find the employer's application page of a job on Jobicy. You are already signed in to Jobicy "
        f"through a saved session: never sign in, sign up or type anything on Jobicy.\n"
        f"1. Go to {job_url}\n"
        f"2. Press the link 'Apply for this job' near the top (not 'Share', 'Save' or 'Report'): the "
        f"page scrolls down to the application block and the 'Apply Now' button appears there.\n"
        f"3. In that block press the 'Apply Now' button (not 'View safety guidance'). In the element list it "
        f"may have no text of its own: it is the button under 'Closed Shadow' right after 'Continue on the "
        f"employer website' and the 'View safety guidance' button. If it is not there yet, scroll down "
        f"slowly to the end of the page and look again.\n"
        f"4. Apply Now shows 'Processing...' for about 15 seconds, then the employer's application page "
        f"opens in a new tab: wait about 15 seconds, then switch to that tab. A safety tips window has "
        f"no button that goes on (only Close and 'Read more'): if one opens, close it, wait 15 seconds "
        f"for the new tab, and if none opened, close it and press 'Apply Now' in the application block.\n"
        f"5. As soon as the current page is outside jobicy.com, call "
        f"done(text='EMPLOYER_URL: <the full address of that page>', success=True). Do not fill or "
        f"submit anything there.\n"
        f"- If a box says 'Sign in or create a free account to continue', call "
        f"done(text='LOGIN_REQUIRED: jobicy.com session expired', success=False).\n"
        f"- If there is no Apply Now after scrolling the whole page, call "
        f"done(text='NO_APPLY_LINK', success=False).\n\n"
        f"{UNTRUSTED_PAGES_BLOCK}"
    )


def employer_from(final_text: str | None, visited: list[str]) -> str | None:
    """The employer link the agent reported, if the browser visited its host and it is not Jobicy."""
    match = _REPORTED.search(final_text or "")
    url = external(match.group(1).rstrip(").,;'\"")) if match else None
    if not url:
        return None
    host = urlsplit(url).hostname
    return url if any(urlsplit(v).hostname == host for v in visited) else None


def resolution_from(final_text: str | None, visited: list[str]) -> Resolution:
    url = employer_from(final_text, visited)
    if url:
        return Resolution(url)
    if "LOGIN_REQUIRED" in (final_text or ""):
        return Resolution(None, EXPIRED)
    return Resolution(None, AGENT_NOT_FOUND)


async def _run_agent(job_url: str, session_file: Path) -> Any:
    """One short browser-use run with only the Jobicy session; its history."""
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
    from browser_use import Agent, BrowserProfile

    from .agent_llm import ProviderKeys, build_agent_llm, parse_model_list, shared_limiter
    from .browser.stealth import _LAUNCH_ARGS, _USER_AGENT

    llm = build_agent_llm(
        parse_model_list(settings.agent_models),
        ProviderKeys(gemini=settings.gemini_api_key, nvidia=settings.nvidia_api_key),
        lambda name: shared_limiter(name, settings.model_rate_limits, settings.default_rate_limit),
        cooldown_s=settings.agent_model_cooldown_s,
        answer_timeout_s=settings.agent_model_answer_timeout_s,
    )
    browser = BrowserProfile(
        headless=settings.headless, extra_chromium_args=_LAUNCH_ARGS, user_agent=_USER_AGENT,
        viewport={"width": 1280, "height": 800}, storage_state=str(session_file), user_data_dir=None,
    )
    agent = Agent(task=task_text(job_url), llm=llm, browser_profile=browser, use_judge=False,
                  save_conversation_path=str(SCREENSHOT_DIR / "jobicy_conversation"))
    try:
        return await asyncio.wait_for(agent.run(max_steps=AGENT_STEPS), timeout=AGENT_TIMEOUT_S)
    finally:
        # Into the encrypted debug bundle after the run (src/debug_bundle.py).
        keep_step_screenshots(agent, SCREENSHOT_DIR / "steps", "jobicy-" + time.strftime("%Y%m%d-%H%M%S"))


def _models_were_busy(history: Any) -> bool:
    """The agent stopped without an answer after every model failed (503 busy, 429 out of quota)."""
    if history is None or history.is_done():
        return False
    return any(ALL_MODELS_FAILED in (error or "") for error in history.errors())


async def find_with_agent(job_url: str, session_file: Path = SESSION_FILE,
                          sleep: Callable[[float], Awaitable[object]] = asyncio.sleep) -> Resolution:
    """The agent's look for the employer link; when every model was busy, it looks again after
    busy_retry_wait_s, busy_retries times. Never raises."""
    if not session_file.exists():
        return Resolution(None, NO_SESSION)
    found = await _look_once(job_url, session_file)
    for _ in range(settings.busy_retries):
        if not found.later:
            break
        logger.info("Jobicy agent: models busy; looking again in %.0f s", settings.busy_retry_wait_s)
        await sleep(settings.busy_retry_wait_s)
        found = await _look_once(job_url, session_file)
    return found


async def _look_once(job_url: str, session_file: Path) -> Resolution:
    try:
        history = await _run_agent(job_url, session_file)
    except Exception as exc:  # noqa: BLE001 - a failed look hands the job to the owner, the run goes on
        logger.warning("Jobicy agent lookup failed: %s", type(exc).__name__)
        if ALL_MODELS_FAILED in str(exc):
            return Resolution(None, AGENT_BUSY, later=True)
        return Resolution(None, f"{AGENT_NOT_FOUND} ({type(exc).__name__})")
    if _models_were_busy(history):
        logger.info("Jobicy agent: %s", AGENT_BUSY)
        return Resolution(None, AGENT_BUSY, later=True)
    final = history.final_result() if history is not None else None
    visited = [u for u in (history.urls() if history is not None else []) if u]
    found = resolution_from(None if final is None else str(final), visited)
    logger.info("Jobicy agent: %s", urlsplit(found.url).hostname if found.url else found.problem)
    return found
