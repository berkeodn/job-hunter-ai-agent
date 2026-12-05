"""Generic form engine for single-page ATS forms (Greenhouse, Lever, Ashby, Workable).

Reads every field of the form, answers them all with one model call, fills them with Playwright
and submits. When it cannot finish before submitting (no form, required fields it could not
fill) or the site plainly rejects the submission, it returns a `fallback:` message and the runner
hands the job to the agent. Once the submit button was clicked, nothing else is ever a fallback:
an outcome it cannot read is `unconfirmed:`, so the job is never applied to twice.
"""

from __future__ import annotations

import asyncio
import logging
import re
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.async_api import async_playwright

from config import settings

from ..agent_llm import gemini_models, parse_model_list, shared_limiter
from ..base import (
    ApplicantProfile,
    ApplyResult,
    BaseAdapter,
    JobContext,
    take_screenshot,
)
from ..browser.stealth import create_stealth_context
from ..form_fill import browser as form
from ..form_fill.answers import build_prompt, fixed_answers, letter_answers, parse_answers
from ..form_fill.llm import FormModelBusy, FormModelError, ask_json

if TYPE_CHECKING:
    from playwright.async_api import Frame, Page

    from ..form_fill.fields import FormField

logger = logging.getLogger(__name__)

AskFn = Callable[[str], Awaitable[str]]
SleepFn = Callable[[float], Awaitable[object]]
# Every form model was busy through the retries: the runner leaves the job for a later run.
MODELS_BUSY = "models_busy:"
# Single-page apps (Ashby) draw the form seconds after load: wait for controls, then settle.
_RENDER_TIMEOUT_MS = 15_000
_RENDER_WAIT_MS = 1500
_CONTROLS_JS = "document.querySelectorAll('input, textarea, select').length >= 3"
# Company career pages (`?gh_jid=`) embed the ATS form in an iframe: wait for that frame instead.
_ATS_FRAME_SRC = 'iframe[src*="greenhouse.io"], iframe[src*="lever.co"], iframe[src*="ashbyhq.com"]'
_CONTROLS_DRAWN_JS = f"() => {_CONTROLS_JS} || !!document.querySelector('{_ATS_FRAME_SRC}')"
_ATS_FRAME_URL = re.compile(r"greenhouse\.io|lever\.co|ashbyhq\.com")


async def _ask_gemini(prompt: str) -> str:
    from google import genai

    if not settings.gemini_api_key:
        raise FormModelError("GEMINI_API_KEY is not set")
    client = genai.Client(api_key=settings.gemini_api_key)
    return await ask_json(
        prompt,
        gemini_models(parse_model_list(settings.agent_models)),
        client=client,
        limiter_for=lambda name: shared_limiter(name, settings.model_rate_limits, settings.default_rate_limit),
        answer_timeout_s=settings.model_answer_timeout_s,
    )


def model_failure(error: FormModelError) -> ApplyResult:
    """No model filled the form. The agent uses the same free models: handing over would fail the same way."""
    if isinstance(error, FormModelBusy):
        return ApplyResult(success=False, message=f"{MODELS_BUSY} form models busy: {error}", adapter_used="form")
    return ApplyResult(success=False, message=f"form model unavailable: {error}", adapter_used="form")


class FormAdapter(BaseAdapter):
    name = "form"

    def __init__(self, *, ask: AskFn | None = None, dry_run: bool | None = None,
                 sleep: SleepFn = asyncio.sleep) -> None:
        self._ask = ask or _ask_gemini
        self._dry_run = settings.form_fill_dry_run if dry_run is None else dry_run
        self._sleep = sleep

    async def _ask_patiently(self, prompt: str) -> str:
        """The form answers; when every model is busy, asked again after busy_retry_wait_s."""
        for attempt in range(settings.busy_retries + 1):
            try:
                return await self._ask(prompt)
            except FormModelBusy:
                if attempt == settings.busy_retries:
                    raise
                logger.info("Form models busy; asking again in %.0f s", settings.busy_retry_wait_s)
                await self._sleep(settings.busy_retry_wait_s)
        raise FormModelBusy("no model answered")  # not reached: the last attempt raises

    def _result(self, success: bool, message: str) -> ApplyResult:
        return ApplyResult(success=success, message=message, adapter_used=self.name)

    async def apply(self, url: str, profile: ApplicantProfile, context: JobContext | None = None) -> ApplyResult:
        async with async_playwright() as pw:
            browser, browser_context = await create_stealth_context(pw)
            page = await browser_context.new_page()
            try:
                return await self.run(page, url, profile, context or JobContext())
            except FormModelError as e:
                return model_failure(e)
            except Exception as e:
                # Only the first line: Playwright's call log can quote the values typed in.
                logger.error("Form engine error on %s: %s\n%s", url, form.short_error(e),
                             "".join(traceback.format_tb(e.__traceback__)[-4:]))
                await take_screenshot(page, self.name, "error")
                return self._result(False, f"fallback: form engine error: {form.short_error(e)}")
            finally:
                await browser.close()

    async def run(self, page: Page, url: str, profile: ApplicantProfile, job: JobContext) -> ApplyResult:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        if response is not None and response.status == 404:
            return self._closed()
        await self._wait_for_render(page)
        frame, fields = await self._locate_form(page)
        if not form.looks_like_application(fields):
            # Closed-job wording counts only when there is no form: "similar jobs" teasers say it too.
            if form.is_closed(await form.page_text(page)):
                return self._closed()
            await take_screenshot(page, self.name, "no_form")
            return self._result(False, f"fallback: no application form found ({len(fields)} fields)")
        fields = await form.collect_combobox_options(frame, fields)
        filled = await self._fill(frame, fields, profile, job)
        uploaded = tuple(Path(p).name for p in (profile.cv_path, job.cover_letter_path) if p)
        missing = await form.missing_required(frame, fields, uploaded_names=uploaded)
        if missing:
            await take_screenshot(page, self.name, "missing_required")
            labels = "; ".join(f.label or f.key for f in missing)[:300]
            return self._result(False, f"fallback: required fields left empty: {labels}")
        await take_screenshot(page, self.name, "filled")
        if self._dry_run:
            return self._result(False, f"dry_run: filled {filled} of {len(fields)} fields, not submitted")
        return await self._submit(page, frame, filled)

    def _closed(self) -> ApplyResult:
        return self._result(False, "job_closed: the posting is gone or no longer accepts applications")

    async def _wait_for_render(self, page: Page) -> None:
        try:
            await page.wait_for_function(_CONTROLS_DRAWN_JS, timeout=_RENDER_TIMEOUT_MS)
        except Exception:
            logger.info("Form: no controls drawn after %d ms (embedded or closed?)", _RENDER_TIMEOUT_MS)
        for frame in page.frames[1:]:
            if _ATS_FRAME_URL.search(frame.url or ""):
                try:
                    await frame.wait_for_function(f"() => {_CONTROLS_JS}", timeout=_RENDER_TIMEOUT_MS)
                except Exception:
                    logger.info("Form: embedded ATS frame drew no controls: %s", frame.url)
        await page.wait_for_timeout(_RENDER_WAIT_MS)

    async def _locate_form(self, page: Page) -> tuple[Frame, list[FormField]]:
        frame, fields = await form.find_form(page)
        if not form.looks_like_application(fields) and await form.reveal_form(page):
            frame, fields = await form.find_form(page)
        logger.info("Form: %d fields in %s", len(fields), "main page" if frame == page.main_frame else frame.url)
        return frame, fields

    async def _fill(self, frame: Frame, fields: list[FormField], profile: ApplicantProfile, job: JobContext) -> int:
        letter = letter_answers(fields, job.cover_letter_text)
        if letter:
            logger.info("Form: the cover letter goes into %d text box(es)", len(letter))
        fixed = {**fixed_answers(fields, profile), **letter}
        open_fields = [f for f in fields if f.key not in fixed and f.kind != "file"]
        answers = dict(fixed)
        if open_fields:
            raw = await self._ask_patiently(build_prompt(profile, job, open_fields))
            answers.update(parse_answers(raw, open_fields, profile))
        filled = await form.fill_all(frame, fields, answers, profile.cv_path, hints=form.place_hints(profile.location),
                                     letter_path=job.cover_letter_path)
        logger.info("Form: %d answers, %d fields filled of %d", len(answers), filled, len(fields))
        return filled

    async def _submit(self, page: Page, frame: Frame, filled: int) -> ApplyResult:
        before = await form.before_submit(page, frame)
        clicked = await form.click_submit(frame)
        if clicked == "none":
            return self._result(False, f"fallback: no submit button ({filled} fields filled)")
        if clicked == "blocked":
            return self._result(False, f"fallback: submit button could not be clicked ({filled} fields filled)")
        try:
            return await self._outcome(page, frame, before, filled)
        except Exception as e:
            # The click may have sent it: an error now must not send the job to the agent.
            logger.warning("Form: error after the submit click: %s", form.short_error(e))
            return self._unconfirmed(filled)

    async def _outcome(self, page: Page, frame: Frame, before: form.BeforeSubmit, filled: int) -> ApplyResult:
        outcome = await form.wait_for_outcome(page, frame, before)
        await take_screenshot(page, self.name, f"after_submit_{outcome}")
        if outcome == "submitted":
            return self._result(True, f"Submitted ({filled} fields)")
        if outcome == "captcha":
            return self._result(False, f"captcha challenge after submit ({filled} fields filled)")
        if outcome == "invalid":
            errors = "; ".join(await form.new_errors(frame, before))[:300]
            return self._result(False, f"fallback: site rejected the form: {errors}")
        return self._unconfirmed(filled)

    def _unconfirmed(self, filled: int) -> ApplyResult:
        # Possibly sent: a second attempt by the agent could apply twice, so stop here.
        return self._result(
            False, f"unconfirmed: submit clicked, no confirmation seen ({filled} fields); check your email or the site"
        )
