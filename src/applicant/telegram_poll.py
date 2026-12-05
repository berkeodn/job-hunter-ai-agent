"""Telegram Bot API: getUpdates for Apply / Send / Cancel presses, optional DB-backed drain."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, NamedTuple

import httpx

from config import settings
from src.applicant.apply_status import AWAITING_REVIEW as _AWAITING_REVIEW
from src.applicant.approval_age import job_too_old
from src.applicant.jobicy_link import is_jobicy

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}"

# Safety cap so one run cannot loop forever if Telegram keeps sending updates.
_MAX_DRAIN_BATCHES = 50

# An Apply press on a job in one of these states must not queue it again. Finished jobs: the old
# notification's Apply button still works and the runner would apply twice. Review states: the
# documents are drafted and waiting for Send (`awaiting_review`), or Send was pressed and the runner
# applies with them (`reviewed`); going back to `approved` would draft and ask again. Failed,
# captcha, expired, needs_salary, duplicate and cancelled jobs stay pressable: their alerts ask for
# Retry / Apply again, and Apply on a cancelled review drafts new documents. An expired job found
# more than approval_max_age_days ago is refused in _queue_job: it stays too old.
_FINISHED_ANSWERS: dict[str, str] = {
    "applied": "Already applied.",
    "unconfirmed": "Already submitted (no confirmation seen): check your email.",
    "closed": "This job was found closed.",
    "manual": "Apply on the site yourself.",
    "awaiting_review": "Waiting for your review above.",
    "reviewed": "Already sending your reviewed documents.",
}



class _Press(NamedTuple):
    """One button press from Telegram: `<action>:<job_id>` callback data."""

    action: str
    job_id: str
    callback_query_id: str


def _status(job) -> str:
    return (job.apply_status or "").strip()


def _jobicy_retry(job, status: str) -> bool:
    """A Jobicy job handed to the owner (no session yet, an expired one, or the account wall the
    agent met before sessions existed) may be queued again: a newly saved session opens it."""
    return status == "manual" and is_jobicy(job.apply_url or job.url)


def _queue_job(session: "Session", job, callback_query_id: str) -> bool:
    """Approve the job unless it is finished, and answer the press. True when it was queued."""
    status = _status(job)
    finished = _FINISHED_ANSWERS.get(status)
    if finished and not _jobicy_retry(job, status):
        answer_callback(callback_query_id, finished)
        logger.info("Ingest: not queued again (already %s): %s @ %s", status, job.title, job.company)
        return False
    max_age_days = settings.approval_max_age_days
    if job_too_old(job.created_at, max_age_days, datetime.now(timezone.utc)):
        # The runner would expire it at once, however often Apply is pressed.
        answer_callback(callback_query_id, f"Not queued: the job was found more than {max_age_days} days ago.")
        logger.info("Ingest: not queued (found over %s days ago): %s @ %s", max_age_days, job.title, job.company)
        return False
    job.apply_status = "approved"
    job.approved_at = datetime.now(timezone.utc)
    session.commit()
    # The ingest starts apply.yml right after the drain when trigger_apply_on_press is on.
    answer = "Queued — applying now." if settings.trigger_apply_on_press else "Queued — applying on schedule."
    answer_callback(callback_query_id, answer)
    logger.info("Ingest: queued apply for %s @ %s", job.title, job.company)
    return True


def _send_job(session: "Session", job, callback_query_id: str) -> bool:
    """Send on a review message: the runner applies with the reviewed documents. A fresh press time,
    so the press-age rule counts from Send. True when the job became `reviewed`."""
    status = _status(job)
    if status != _AWAITING_REVIEW:
        answer_callback(callback_query_id, "Nothing to send.")
        logger.info("Ingest: nothing to send (job is %s): %s @ %s", status, job.title, job.company)
        return False
    max_age_days = settings.approval_max_age_days
    if job_too_old(job.created_at, max_age_days, datetime.now(timezone.utc)):
        # The runner would expire it at once; say so now instead of "applying now".
        job.apply_status = "expired"
        session.commit()
        answer_callback(callback_query_id, f"Not sent: the job was found more than {max_age_days} days ago.")
        logger.info("Ingest: not sent (found over %s days ago): %s @ %s", max_age_days, job.title, job.company)
        return False
    job.apply_status = "reviewed"
    job.approved_at = datetime.now(timezone.utc)
    session.commit()
    answer_callback(callback_query_id, "Sending — applying now.")
    logger.info("Ingest: send pressed for %s @ %s", job.title, job.company)
    return True


def _cancel_job(session: "Session", job, callback_query_id: str) -> bool:
    """Cancel on a review message. True when the job became `cancelled`."""
    status = _status(job)
    if status != _AWAITING_REVIEW:
        answer_callback(callback_query_id, "Nothing to cancel.")
        logger.info("Ingest: nothing to cancel (job is %s): %s @ %s", status, job.title, job.company)
        return False
    job.apply_status = "cancelled"
    session.commit()
    answer_callback(callback_query_id, "Cancelled.")
    logger.info("Ingest: review cancelled for %s @ %s", job.title, job.company)
    return True


_HANDLERS: dict[str, Callable[["Session", object, str], bool]] = {
    "apply": _queue_job,
    "send": _send_job,
    "cancel": _cancel_job,
}
# Presses that start an apply: the ingest returns their count and starts apply.yml when it is > 0.
_COUNTED_ACTIONS = frozenset({"apply", "send"})
# A second press of the same kind for the same job in one drain (Telegram retries, double taps).
_DUPLICATE_ANSWERS: dict[str, str] = {
    "apply": "Already queued.",
    "send": "Nothing to send.",
    "cancel": "Nothing to cancel.",
}


def _parse_press(update: object) -> _Press | None:
    """The Apply / Send / Cancel press in an update; None for messages and other callbacks."""
    if not isinstance(update, dict):
        return None
    cb = update.get("callback_query")
    if not isinstance(cb, dict):
        return None
    data = cb.get("data")
    action, sep, job_id = data.partition(":") if isinstance(data, str) else ("", "", "")
    if not sep or action not in _HANDLERS:
        return None
    return _Press(action, job_id, str(cb.get("id", "")))


def _handle_press(session: "Session", press: _Press) -> bool:
    """Route one press to its handler. True when it changed the job."""
    from src.db.models import Job

    job = session.query(Job).filter(Job.job_id == press.job_id).first()
    if job is None:
        answer_callback(press.callback_query_id, "Job not found in database.")
        logger.warning("Ingest: a %s press for a job that is not in jobs.db", press.action)
        return False
    return _HANDLERS[press.action](session, job, press.callback_query_id)


def _fetch_updates(base: str) -> list:
    """One getUpdates batch; empty on any error (the drain stops)."""
    try:
        # Do NOT pass allowed_updates here. If the queue has message/edited_message/etc.
        # ahead of callbacks, filtering to callback_query only can return empty batches forever
        # while pending_update_count stays > 0 — those updates must be acked with offset.
        data = httpx.get(f"{base}/getUpdates", params={"timeout": 5}, timeout=15).json()
    except Exception as e:  # network, bad JSON: this run stops, the next one retries
        # Type only: some httpx errors quote the request URL, which holds the bot token.
        logger.error("getUpdates failed: %s", type(e).__name__)
        return []
    if not isinstance(data, dict) or not data.get("ok"):
        logger.error("getUpdates API error: %s", data)
        return []
    updates = data.get("result", [])
    return updates if isinstance(updates, list) else []


def _ack_updates(base: str, updates: list) -> bool:
    """Tell Telegram the batch is handled. False when nothing could be acked (the drain stops)."""
    ids = [u.get("update_id") for u in updates if isinstance(u, dict)]
    max_update_id = max((i for i in ids if isinstance(i, int)), default=0)
    if not max_update_id:
        return False
    try:
        httpx.get(f"{base}/getUpdates", params={"offset": max_update_id + 1}, timeout=10)
    except httpx.HTTPError as e:
        # Not acked: the next run gets the same presses again and answers them from the job state.
        logger.error("getUpdates ack failed: %s", type(e).__name__)
        return False
    return True


def drain_telegram_callbacks_to_db(session: "Session") -> int:
    """
    Repeatedly call getUpdates until a batch is empty. Each Apply / Send / Cancel press updates the
    job's apply_status in the DB (commit), is answered (answerCallbackQuery), then the batch is
    acked. Telegram is only the signal source; DB is the queue. Returns how many presses start an
    apply: Apply presses that queued a job and Send presses that marked it `reviewed`.
    """
    if not settings.telegram_bot_token:
        return 0

    base = TELEGRAM_API.format(token=settings.telegram_bot_token)
    total = 0
    # One Telegram button tap can produce duplicate updates (queued retries, double delivery).
    # Change the DB and count once per (action, job_id) per drain.
    seen: set[tuple[str, str]] = set()

    for _ in range(_MAX_DRAIN_BATCHES):
        updates = _fetch_updates(base)
        if not updates:
            break
        presses = [p for p in map(_parse_press, updates) if p is not None]
        if len(presses) < len(updates):
            logger.info(
                "Ingest: %s update(s) in batch were not button presses (messages/other); acked to advance queue",
                len(updates) - len(presses),
            )
        for press in presses:
            key = (press.action, press.job_id)
            if key in seen:
                answer_callback(press.callback_query_id, _DUPLICATE_ANSWERS[press.action])
                logger.info("Ingest: duplicate %s press in this run (ignored)", press.action)
            elif _handle_press(session, press):
                seen.add(key)
                total += int(press.action in _COUNTED_ACTIONS)
        if not _ack_updates(base, updates):
            break
    else:
        logger.warning("drain_telegram_callbacks_to_db: hit max batches (%s)", _MAX_DRAIN_BATCHES)

    return total


def get_pending_applications() -> list[dict]:
    """Legacy: single-batch getUpdates without DB (unused by runner when using ingest+apply split)."""
    if not settings.telegram_bot_token:
        return []

    base = TELEGRAM_API.format(token=settings.telegram_bot_token)
    results: list[dict] = []

    try:
        resp = httpx.get(
            f"{base}/getUpdates",
            params={"timeout": 5},
            timeout=15,
        )
        data = resp.json()
        if not data.get("ok"):
            logger.error("getUpdates failed: %s", data)
            return []

        updates = data.get("result", [])
        max_update_id = 0

        for update in updates:
            uid = update.get("update_id", 0)
            if uid > max_update_id:
                max_update_id = uid

            cb = update.get("callback_query")
            if not cb:
                continue

            cb_data = cb.get("data", "")
            if not cb_data.startswith("apply:"):
                continue

            job_id = cb_data.split(":", 1)[1]
            results.append({
                "job_id": job_id,
                "callback_query_id": cb["id"],
            })

        if max_update_id:
            httpx.get(
                f"{base}/getUpdates",
                params={"offset": max_update_id + 1},
                timeout=10,
            )

    except Exception as e:
        logger.error("Error polling Telegram: %s", e)

    return results


def answer_callback(callback_query_id: str, text: str) -> None:
    if not settings.telegram_bot_token:
        return
    base = TELEGRAM_API.format(token=settings.telegram_bot_token)
    try:
        r = httpx.post(
            f"{base}/answerCallbackQuery",
            json={"callback_query_id": callback_query_id, "text": text},
            timeout=10,
        )
        if r.status_code != 200:
            # Common: 400 if already answered or query expired (duplicate ingest / old click)
            logger.warning(
                "answerCallbackQuery HTTP %s: %s",
                r.status_code,
                (r.text or "")[:500],
            )
    except Exception as e:
        logger.error("Error answering callback: %s", e)
