"""Where tailored documents enter an apply run.

Spec: docs/superpowers/specs/2026-12-03-tailored-cv-cover-letter-design.md

For each job the runner is about to apply to, prepare_documents decides:
- tailoring off → today's behaviour (usual CV, no letter);
- `reviewed` (Send pressed) → apply with the stored documents;
- `approved` with documents reviewed in the last 7 days (a retry) → apply with them;
- `approved`, review on → draft, send the review message, set `awaiting_review`, apply nothing;
- `approved`, review off → draft and apply with the new documents.
A draft whose review message did not go out is sent again for 24 hours instead of drafted again.
When no model could write the letter (all busy), the job waits and later runs draft again, for
letter_wait_hours after the Apply press; then the documents go without a letter.
When drafting crashes or stalls, review mode still sends a review message, offering the usual CV;
nothing is applied without the owner's Send while review is on.
The employer sees First_Last_CV.pdf / First_Last_Cover_Letter.pdf: the stored files are copied
under those names into the job folder's upload/ before applying.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import settings
from src.applicant.apply_status import AWAITING_REVIEW, REVIEWED
from src.applicant.approval_age import as_utc
from src.applicant.base import ApplicantProfile, JobContext
from src.applicant.tailoring.drafting import draft_documents, store_usual_cv
from src.applicant.tailoring.review import send_review
from src.applicant.tailoring.store import (
    StoredDocs,
    employer_file_names,
    load_docs,
    mark_review_sent,
    mark_reviewed,
    reusable,
    safe_job_dir,
    unsent_draft,
)
from src.notifier.telegram import send_alert

logger = logging.getLogger(__name__)

_ALERT_MARKER = ".old_ingest_alert"
_ALERT_EVERY = timedelta(hours=12)
_DRAFT_FAILED = "drafting failed: usual CV"
_OLD_INGEST_ALERT = ("⚠️ Tailored CVs are waiting: the Telegram ingest on the Desktop is not running, or runs old "
                     "code that cannot handle Send / Cancel. Check its scheduled task, and run `git pull --ff-only` "
                     "in C:\\Users\\Berke\\Desktop\\job_finder once.")

Draft = Callable[..., Awaitable[StoredDocs]]
SendReview = Callable[[Any, StoredDocs, ApplicantProfile], bool]


@dataclass(frozen=True)
class Prepared:
    profile: ApplicantProfile
    context: JobContext
    docs: StoredDocs | None = None


def job_context(job: Any) -> JobContext:
    return JobContext(title=job.title or "", company=job.company or "", location=job.location or "",
                      description=job.description or "")


def _with_docs(job: Any, profile: ApplicantProfile, docs: StoredDocs, folder: Path) -> Prepared:
    cv_name, letter_name = employer_file_names(profile)
    upload = folder / "upload"
    upload.mkdir(parents=True, exist_ok=True)
    cv = upload / cv_name
    shutil.copyfile(docs.cv_path, cv)
    letter = ""
    if docs.letter_pdf is not None:
        shutil.copyfile(docs.letter_pdf, upload / letter_name)
        letter = str(upload / letter_name)
    # Without its PDF (printing failed) the letter still goes into text boxes.
    context = replace(job_context(job), cover_letter_text=docs.letter_text, cover_letter_path=letter)
    return Prepared(replace(profile, cv_path=str(cv)), context, docs)


def alert_old_ingest(root: Path, now: datetime, send: Callable[[str], bool] = send_alert) -> bool:
    """Tell the owner to update the Desktop checkout, at most every 12 hours. True when sent."""
    marker = root / _ALERT_MARKER
    try:
        last = datetime.fromisoformat(marker.read_text(encoding="utf-8").strip())
        if now - last < _ALERT_EVERY:
            return False
    except (OSError, ValueError):
        pass  # no marker yet, or unreadable: send
    sent = send(_OLD_INGEST_ALERT)
    if sent:
        root.mkdir(parents=True, exist_ok=True)
        marker.write_text(now.isoformat(), encoding="utf-8")
    return sent


def _reviewed(job: Any, profile: ApplicantProfile, folder: Path, now: datetime) -> Prepared:
    docs = mark_reviewed(folder, now)
    if docs is None:
        logger.warning("Reviewed documents are gone; applying with the usual CV: %s @ %s", job.title, job.company)
        return Prepared(profile, job_context(job))
    return _with_docs(job, profile, docs, folder)


async def _draft(job: Any, profile: ApplicantProfile, root: Path, now: datetime, draft: Draft) -> StoredDocs | None:
    try:
        return await asyncio.wait_for(draft(job, profile, root, now=now), timeout=settings.tailored_docs_timeout_s)
    except Exception as exc:  # a crash or a stall (TimeoutError): fall back rather than stop the run
        logger.error("Drafting failed (%s): %s @ %s", exc.__class__.__name__, job.title, job.company)
        return None


def _usual_cv(profile: ApplicantProfile, folder: Path, now: datetime) -> StoredDocs:
    """After a failed draft in review mode: the usual CV goes to review, stored when the disk allows
    (a Send whose documents are gone applies with the usual CV anyway)."""
    try:
        return store_usual_cv(profile, folder, now, _DRAFT_FAILED)
    except OSError as exc:
        logger.warning("Usual CV not stored for review (%s)", exc.__class__.__name__)
        return StoredDocs(cv_path=Path(profile.cv_path), letter_pdf=None, letter_text="",
                          changes=(_DRAFT_FAILED, "no letter"), fell_back=True, created_at=now)


def _send_for_review(job: Any, profile: ApplicantProfile, session: Any, docs: StoredDocs, folder: Path, *,
                     now: datetime, send: SendReview) -> None:
    if not send(job, docs, profile):
        logger.warning("Review message not sent; the job stays approved: %s @ %s", job.title, job.company)
        return
    try:
        mark_review_sent(folder, now)  # Cancel and then Apply again drafts anew
    except OSError as exc:
        logger.warning("Review sent but not recorded (%s)", exc.__class__.__name__)
    job.apply_status = AWAITING_REVIEW
    session.commit()
    logger.info("Waiting for review: %s @ %s", job.title, job.company)


def _letter_still_due(job: Any, docs: StoredDocs | None, now: datetime) -> bool:
    """True while a letter no model could write (all busy) is worth another try: the job stays
    approved and a later run (the watchdog starts one hourly) drafts again."""
    if docs is None or not docs.letter_pending or job.approved_at is None:
        return False
    return now - as_utc(job.approved_at) < timedelta(hours=settings.letter_wait_hours)


async def prepare_documents(job: Any, profile: ApplicantProfile, session: Any, *, now: datetime, root: Path,
                            enabled: bool, review_on: bool, review_ready: bool, draft: Draft = draft_documents,
                            send: SendReview = send_review) -> Prepared | None:
    """What to apply with, or None when the job now waits (for review, or for the ingest update)."""
    if not enabled:
        return Prepared(profile, job_context(job))
    folder = safe_job_dir(root, job.job_id)
    if (job.apply_status or "").strip() == REVIEWED:
        return _reviewed(job, profile, folder, now)
    stored = load_docs(folder)
    if reusable(stored, now):
        return _with_docs(job, profile, stored, folder)
    if review_on and not review_ready:
        alert_old_ingest(root, now)
        return None
    docs = stored if unsent_draft(stored, now) else await _draft(job, profile, root, now, draft)
    if _letter_still_due(job, docs, now):
        logger.info("No model could write the cover letter; trying again later: %s @ %s", job.title, job.company)
        return None
    if docs is None and not review_on:
        return Prepared(profile, job_context(job))
    if not review_on:
        return _with_docs(job, profile, docs, folder)
    _send_for_review(job, profile, session, docs or _usual_cv(profile, folder, now), folder, now=now, send=send)
    return None
