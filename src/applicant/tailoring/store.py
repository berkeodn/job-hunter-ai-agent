"""Where a job's tailored documents live on the runner machine, and how long they are kept.

One folder per job under `tailored_docs_dir` (outside the runner workspace, under the gitignored
private/): cv.pdf, cover_letter.pdf, cover_letter.txt and meta.json. Folders are named from the job
id made path-safe, never from the company. Documents the owner reviewed are reused for 7 days when
a failed application is retried; a draft whose review message never went out is sent again (not
drafted again) for 24 hours; folders older than 7 days are deleted (owner, 2026-12-05).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from src.applicant.base import ApplicantProfile

logger = logging.getLogger(__name__)

CV_FILE = "cv.pdf"
LETTER_PDF = "cover_letter.pdf"
LETTER_TXT = "cover_letter.txt"
META = "meta.json"
REUSE_DAYS = 7
RESEND_HOURS = 24
KEEP_DAYS = 7
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
_TURKISH = str.maketrans({"ı": "i", "İ": "I"})


@dataclass(frozen=True)
class StoredDocs:
    cv_path: Path
    letter_pdf: Path | None
    letter_text: str
    changes: tuple[str, ...]
    fell_back: bool
    created_at: datetime
    reviewed_at: datetime | None = None
    review_sent_at: datetime | None = None
    cv_tailored: bool = False  # False: the owner's usual cv.pdf, untouched
    letter_pending: bool = False  # no model could write the letter (busy): try again later


def safe_job_dir(root: Path, job_id: str) -> Path:
    digest = hashlib.sha1(job_id.encode("utf-8")).hexdigest()[:8]
    return root / f"{_UNSAFE.sub('_', job_id).strip('_')[:60]}-{digest}"


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


def _when(raw: object) -> datetime | None:
    return datetime.fromisoformat(raw) if isinstance(raw, str) and raw else None


def save_docs(directory: Path, docs: StoredDocs) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / LETTER_TXT).write_text(docs.letter_text, encoding="utf-8")
    meta = {"changes": list(docs.changes), "fell_back": docs.fell_back, "has_letter_pdf": docs.letter_pdf is not None,
            "created_at": docs.created_at.isoformat(),
            "reviewed_at": _iso(docs.reviewed_at), "review_sent_at": _iso(docs.review_sent_at),
            "cv_tailored": docs.cv_tailored, "letter_pending": docs.letter_pending}
    (directory / META).write_text(json.dumps(meta, indent=2), encoding="utf-8")


def load_docs(directory: Path) -> StoredDocs | None:
    """The stored documents, or None when the folder, its meta.json or its CV is missing or broken."""
    try:
        meta = json.loads((directory / META).read_text(encoding="utf-8"))
        letter_text = (directory / LETTER_TXT).read_text(encoding="utf-8")
        docs = StoredDocs(cv_path=directory / CV_FILE,
                          letter_pdf=directory / LETTER_PDF if meta.get("has_letter_pdf") else None,
                          letter_text=letter_text, changes=tuple(meta.get("changes") or ()),
                          fell_back=bool(meta.get("fell_back")), created_at=datetime.fromisoformat(meta["created_at"]),
                          reviewed_at=_when(meta.get("reviewed_at")), review_sent_at=_when(meta.get("review_sent_at")),
                          cv_tailored=bool(meta.get("cv_tailored")), letter_pending=bool(meta.get("letter_pending")))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    missing_letter = docs.letter_pdf is not None and not docs.letter_pdf.is_file()
    return None if not docs.cv_path.is_file() or missing_letter else docs


def _mark(directory: Path, field: str, when: datetime) -> StoredDocs | None:
    docs = load_docs(directory)
    if docs is None:
        return None
    marked = replace(docs, **{field: when})
    save_docs(directory, marked)
    return marked


def mark_reviewed(directory: Path, when: datetime) -> StoredDocs | None:
    """Send pressed: the stored documents, now marked reviewed; None when they are gone."""
    return _mark(directory, "reviewed_at", when)


def mark_review_sent(directory: Path, when: datetime) -> StoredDocs | None:
    """The review message went out; None when the documents are gone."""
    return _mark(directory, "review_sent_at", when)


def reusable(docs: StoredDocs | None, now: datetime, days: int = REUSE_DAYS) -> bool:
    return docs is not None and docs.reviewed_at is not None and now - docs.reviewed_at <= timedelta(days=days)


def unsent_draft(docs: StoredDocs | None, now: datetime, hours: int = RESEND_HOURS) -> bool:
    """A draft whose review message never went out, young enough to send instead of drafting again."""
    return (docs is not None and docs.reviewed_at is None and docs.review_sent_at is None
            and not docs.letter_pending and now - docs.created_at <= timedelta(hours=hours))


def prune(root: Path, now: datetime, days: int = KEEP_DAYS) -> int:
    """Delete job folders not modified for `days`; returns how many were deleted."""
    if not root.is_dir():
        return 0
    cutoff = (now - timedelta(days=days)).timestamp()
    removed = 0
    for folder in root.iterdir():
        try:
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder)
                removed += 1
        except OSError as exc:
            logger.warning("Could not delete an old tailored-docs folder: %s", exc.__class__.__name__)
    return removed


def _ascii_part(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.translate(_TURKISH))
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    return _UNSAFE.sub("_", plain.encode("ascii", "ignore").decode()).strip("_")


def employer_file_names(profile: ApplicantProfile) -> tuple[str, str]:
    """The names employers see: First_Last_CV.pdf and First_Last_Cover_Letter.pdf, ASCII only."""
    base = "_".join(p for p in (_ascii_part(profile.first_name), _ascii_part(profile.last_name)) if p) or "Candidate"
    return f"{base}_CV.pdf", f"{base}_Cover_Letter.pdf"
