"""Draft one job's documents: the CV (the usual one unless tailor_cv is on) and the cover letter.

Anything that fails falls back step by step: no cv.yaml or a failed tailoring call → the owner's
usual cv.pdf; a letter that fails its checks → no letter; a PDF that cannot be printed → the usual
CV (and the letter only as text). Nothing here logs document content.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from config import settings
from src.applicant.agent_llm import parse_model_list, shared_limiter
from src.applicant.base import ApplicantProfile, JobContext
from src.applicant.form_fill.llm import FormModelError, ask_json
from src.private_files import CV_DATA_NAME, PRIVATE_DIR, VOICE_NAME

from . import render
from .cv_data import CvDataError, CvDocument, load_cv
from .cv_tailor import Ask, tailor_cv
from .letter import Letter, full_text, write_letter
from .store import CV_FILE, LETTER_PDF, StoredDocs, safe_job_dir, save_docs

logger = logging.getLogger(__name__)


def make_ask(models_setting: str | None = None) -> Ask:
    """A writing call over `models_setting` (default writing_models), tried in order and paced with the
    agent's free-tier limiters. When every model is busy it tries the list again after a wait
    (writing_retries); any failure becomes FormModelError."""
    models = parse_model_list(models_setting or settings.writing_models)
    client: Any = None
    if settings.gemini_api_key:
        from google import genai

        client = genai.Client(api_key=settings.gemini_api_key)

    async def once(prompt: str, temperature: float) -> str:
        try:
            return await ask_json(prompt, models, client=client, temperature=temperature,
                                  answer_timeout_s=settings.model_answer_timeout_s,
                                  limiter_for=lambda name: shared_limiter(name, settings.model_rate_limits,
                                                                          settings.default_rate_limit))
        except FormModelError:
            raise
        except Exception as exc:  # google-genai's aiohttp errors get past ask_json
            raise FormModelError(f"model call failed ({exc.__class__.__name__})") from exc

    async def with_retries(prompt: str, temperature: float) -> str:
        for attempt in range(settings.writing_retries + 1):
            try:
                return await once(prompt, temperature)
            except FormModelError:
                if attempt == settings.writing_retries:
                    raise
                wait = settings.writing_retry_wait_s * 2 ** attempt
                logger.info("Writing models busy; trying again in %.0f s", wait)
                await asyncio.sleep(wait)
        raise FormModelError("no model answered")  # not reached: the last attempt raises

    async def ask(prompt: str, temperature: float) -> str:
        if client is None:
            raise FormModelError("GEMINI_API_KEY is not set")
        try:
            return await asyncio.wait_for(with_retries(prompt, temperature), timeout=settings.writing_call_timeout_s)
        except asyncio.TimeoutError as exc:
            raise FormModelError(f"no answer in {settings.writing_call_timeout_s} s") from exc
    return ask


def _job_context(job: Any) -> JobContext:
    return JobContext(title=job.title or "", company=job.company or "", location=job.location or "",
                      description=job.description or "")


def _copy_original(profile: ApplicantProfile, folder: Path) -> Path:
    target = folder / CV_FILE
    shutil.copyfile(profile.cv_path, target)
    return target


async def _render_cv(doc: CvDocument, folder: Path) -> tuple[bool, list[str]]:
    """Print the tailored CV; (False, []) when it cannot be printed."""
    try:
        printed, _pages = await render.render_cv_pdf(doc, folder / CV_FILE)
    except Exception as exc:  # Playwright raises its own error types; the usual CV goes instead.
        logger.warning("Tailored CV could not be printed (%s); using the usual CV", exc.__class__.__name__)
        return False, []
    cut = len(doc.bullet_ids()) + len(doc.projects) - len(printed.bullet_ids()) - len(printed.projects)
    return True, [f"{cut} cut to fit 2 pages"] if cut else []


async def _render_letter(doc: CvDocument, text: str, folder: Path, now: datetime) -> Path | None:
    try:
        await render.html_to_pdf(render.render_letter_html(doc.header, text, now.date()), folder / LETTER_PDF)
    except Exception as exc:  # Without a PDF the letter still goes into text boxes.
        logger.warning("Cover letter PDF could not be printed (%s)", exc.__class__.__name__)
        return None
    return folder / LETTER_PDF


def _voice(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError:
        return ""


def store_usual_cv(profile: ApplicantProfile, folder: Path, now: datetime, reason: str) -> StoredDocs:
    """Store the owner's usual CV, without a letter, as this job's documents. Raises OSError."""
    folder.mkdir(parents=True, exist_ok=True)
    docs = StoredDocs(cv_path=_copy_original(profile, folder), letter_pdf=None, letter_text="",
                      changes=(reason, "no letter"), fell_back=True, created_at=now)
    save_docs(folder, docs)
    return docs


async def _cv_part(doc: CvDocument, profile: ApplicantProfile, context: JobContext, folder: Path,
                   ask: Ask | None) -> tuple[list[str], bool]:
    """The CV for this job in folder/cv.pdf: (changes, tailored). Untouched unless tailor_cv is on."""
    if not settings.tailor_cv:
        _copy_original(profile, folder)
        return ["CV unchanged"], False
    tailored = await tailor_cv(doc, context, ask or make_ask(settings.writing_models))
    printed, notes = (False, []) if tailored.fell_back else await _render_cv(tailored.document, folder)
    if not printed:
        _copy_original(profile, folder)
    failed_print = [] if printed or tailored.fell_back else ["CV print failed: usual CV"]
    return [*tailored.changes, *notes, *failed_print], printed


async def _letter_part(doc: CvDocument, profile: ApplicantProfile, context: JobContext, ask: Ask | None,
                       voice: str) -> tuple[Letter | None, bool]:
    """(letter, pending): pending when no model answered, so a later run can try again."""
    try:
        return await write_letter(doc, profile, context, ask or make_ask(settings.letter_models), voice=voice), False
    except FormModelError as exc:
        logger.warning("Cover letter not written: %s", exc)
        return None, True


async def draft_documents(job: Any, profile: ApplicantProfile, root: Path, *, now: datetime, ask: Ask | None = None,
                          cv_yaml: Path = PRIVATE_DIR / CV_DATA_NAME,
                          voice_path: Path = PRIVATE_DIR / VOICE_NAME) -> StoredDocs:
    """The CV (usual, or tailored when tailor_cv is on) and the cover letter, printed and stored."""
    folder = safe_job_dir(root, job.job_id)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        doc = load_cv(cv_yaml)
    except CvDataError as exc:
        logger.warning("No letter: %s", exc)
        return store_usual_cv(profile, folder, now, "no cv.yaml: usual CV")
    context = _job_context(job)
    cv_changes, tailored = await _cv_part(doc, profile, context, folder, ask)
    letter, pending = await _letter_part(doc, profile, context, ask, _voice(voice_path))
    text = full_text(letter.body, context.company, profile.full_name) if letter else ""
    letter_pdf = await _render_letter(doc, text, folder, now) if letter else None
    letter_note = f"letter {letter.words} words" if letter else ("no letter (models busy)" if pending else "no letter")
    docs = StoredDocs(cv_path=folder / CV_FILE, letter_pdf=letter_pdf, letter_text=text,
                      changes=(*cv_changes, letter_note), fell_back=settings.tailor_cv and not tailored,
                      created_at=now, cv_tailored=tailored, letter_pending=pending)
    save_docs(folder, docs)
    return docs
