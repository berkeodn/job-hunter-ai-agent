"""Merge _apply_backup.json into jobs.db after artifact download (CI apply / ingest).

Without this, a local backup from a previous run (e.g. apply_status=failed after Retry)
overwrites apply_status=approved coming from the telegram-ingest artifact.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from sqlalchemy.orm import Session

from src.db.models import Job

# Do not clobber a fresh Telegram approval with stale *failure* states from the same machine.
# "applied" must NOT be here: after artifact overlay the row is often approved (from ingest) while
# the backup still has applied from the last runner — we must merge to applied or the runner retries.
_SKIP_WHEN_CURRENT_APPROVED = frozenset(
    {"failed", "captcha", "closed", "expired", "needs_salary", "not_applied", ""}
)


def apply_backup_rows(session: Session) -> list[dict]:
    """Every row with an apply status, as backed up before jobs.db is replaced or merged.

    jid = job_id, st = apply_status, at = applied_at, ap = approved_at (when Apply was pressed),
    au = apply_url, only when it is a link of its own (not the job page itself): e.g. the employer's
    link the runner found on a Jobicy page, which a fresh scrape DB does not have.
    """
    rows = (
        session.query(Job.job_id, Job.apply_status, Job.applied_at, Job.approved_at, Job.url, Job.apply_url)
        .filter(Job.apply_status.notin_(["not_applied", ""]))
        .all()
    )
    return [_backup_row(*row) for row in rows]


def _backup_row(jid: str, st: str, at: object, ap: object, url: str | None, apply_url: str | None) -> dict:
    row = {"jid": jid, "st": st, "at": str(at) if at else None, "ap": str(ap) if ap else None}
    return {**row, "au": apply_url} if apply_url and apply_url != url else row


def _restore_link(job: Job, link: str | None) -> None:
    """A link found later comes back only where the fresh row has just the job page (or nothing):
    a link the source itself gives now stays."""
    if link and (job.apply_url or "") in ("", job.url):
        job.apply_url = link


def _parse_time(value: object) -> datetime | None:
    if not value or str(value) in ("None", ""):
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def restore_apply_statuses_from_backup(
    session: Session,
    backup_path: str = "_apply_backup.json",
    *,
    merged_backup: bool = False,
) -> str:
    """
    Apply backed-up rows onto the current DB (post-artifact).

    Local sync (merged_backup=False): If the DB already has apply_status='approved' and the
    backup would replace it with failed/captcha/closed/not_applied, skip — so a fresh Telegram
    approval is not overwritten by an older failure from the same machine.

    CI apply workflow (merged_backup=True): always apply each backup row — runner outcomes
    must not be skipped when the DB row is still 'approved' from Telegram/desktop.
    """
    if not os.path.exists(backup_path):
        return "restore: no _apply_backup.json"

    rows = json.loads(open(backup_path, encoding="utf-8").read())
    merged = 0
    skipped = 0

    for r in rows:
        jid = r.get("jid")
        if not jid:
            continue
        j = session.query(Job).filter(Job.job_id == jid).first()
        if not j:
            continue

        _restore_link(j, r.get("au"))
        st = r.get("st") or "not_applied"
        cur = (j.apply_status or "").strip() or "not_applied"

        if (
            not merged_backup
            and cur == "approved"
            and st in _SKIP_WHEN_CURRENT_APPROVED
        ):
            skipped += 1
            continue

        j.apply_status = st
        applied_at = _parse_time(r.get("at"))
        if applied_at:
            j.applied_at = applied_at
        approved_at = _parse_time(r.get("ap"))
        if approved_at:
            j.approved_at = approved_at
        merged += 1

    fixed = (
        session.query(Job)
        .filter((Job.apply_status == "") | (Job.apply_status.is_(None)))
        .update({Job.apply_status: "not_applied"})
    )
    session.commit()
    tail = f"merged={merged} skipped_keep_approved={skipped} fixed_empty={fixed}"
    if merged_backup:
        tail += " (merged_backup=True)"
    return f"restore: {tail}"
