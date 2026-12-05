"""The Telegram review step: the cover letter PDF (and the CV when it was tailored), then one message
with Send / Cancel.

Telegram cannot put files and buttons in one message, so the files go first and the buttons last;
the buttons go only when every file arrived, so Send never refers to documents the owner did not see.
"""

from __future__ import annotations

import html
from typing import Any

from src.applicant.base import ApplicantProfile
from src.notifier.telegram import send_alert, send_document

from .store import StoredDocs, employer_file_names

_FELL_BACK = "Tailoring failed: Send applies with your usual CV."
# Telegram takes 4,096 characters a message: the letter gets this many, the heading the rest.
_LETTER_ROOM = 3800


def review_buttons(job: Any) -> list[list[dict]]:
    buttons: list[list[dict]] = [[{"text": "✅ Send", "callback_data": f"send:{job.job_id}"},
                                  {"text": "❌ Cancel", "callback_data": f"cancel:{job.job_id}"}]]
    if getattr(job, "url", ""):
        buttons.append([{"text": "🔗 View Job", "url": job.url}])
    return buttons


def review_text(job: Any, docs: StoredDocs) -> str:
    lines = [f"📝 Review before sending: {job.title} @ {job.company}", " · ".join(docs.changes)]
    if docs.fell_back:
        lines.append(_FELL_BACK)
    if docs.letter_pdf is None and docs.letter_text:
        lines += ["The cover letter PDF could not be printed: the letter goes into text boxes only. It reads:",
                  docs.letter_text]
    elif docs.letter_pdf is None:
        lines.append("No cover letter: the application goes without one.")
    return "\n\n".join(line for line in lines if line)


def _send_files(docs: StoredDocs, profile: ApplicantProfile) -> bool:
    cv_name, letter_name = employer_file_names(profile)
    # An untouched CV is the owner's own file: no need to send it again.
    files = ([(docs.cv_path, cv_name)] if docs.cv_tailored else []) + \
        ([(docs.letter_pdf, letter_name)] if docs.letter_pdf else [])
    return all(send_document(path, name) for path, name in files)


def send_review(job: Any, docs: StoredDocs, profile: ApplicantProfile) -> bool:
    """Send the documents and the review message; False when any part did not go."""
    return _send_files(docs, profile) and send_alert(review_text(job, docs), buttons=review_buttons(job))


def send_record(job: Any, docs: StoredDocs, profile: ApplicantProfile) -> bool:
    """Review off: after applying, the documents that went out, for the owner's record."""
    note = f"📎 Sent with the application: {job.title} @ {job.company}\n\n{' · '.join(docs.changes)}"
    return _send_files(docs, profile) and send_alert(note)


def manual_note(job: Any, docs: StoredDocs) -> str:
    """The message after the files when the owner applies, in Telegram HTML: the letter's text in a code
    block, which Telegram copies on a tap, for forms that want the letter typed in a box (a copy button
    holds only 256 characters)."""
    head = html.escape(f"📎 To apply yourself: {job.title} @ {job.company}", quote=False)
    if not docs.letter_text:
        return f"{head}\n\nNo cover letter was written for this job."
    text = docs.letter_text
    text = text if len(text) <= _LETTER_ROOM else text[:_LETTER_ROOM - 1] + "…"
    printed = "" if docs.letter_pdf is not None else "The letter's PDF could not be printed.\n"
    return f"{head}\n\n{printed}Cover letter (tap the block to copy):\n<pre>{html.escape(text, quote=False)}</pre>"


def send_for_manual(job: Any, docs: StoredDocs, profile: ApplicantProfile, apply_url: str = "") -> bool:
    """The bot did not apply: the documents it would have sent (letter PDF, tailored CV), the letter's text,
    and a button to the application page."""
    buttons = [[{"text": "📝 Apply on the site", "url": apply_url}]] if apply_url else None
    return _send_files(docs, profile) and send_alert(manual_note(job, docs), buttons=buttons, html=True)
