"""Orchestrator: apply to jobs marked approved in DB (Telegram ingest runs separately)."""

from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from sqlalchemy import func

from config import settings
from src.actions_log import emit_masks, owner_values
from src.db.database import engine, get_session, init_db
from src.db.models import Job
from src.notifier.telegram import send_alert
from src.sources.apply_support import auto_apply_blocker
from src.sources.filters import names_turkey

from .adapters import AgentAdapter, FormAdapter
from .adapters.form_adapter import MODELS_BUSY
from .apply_status import AWAITING_REVIEW, PENDING_STATUSES
from .approval_age import as_utc, job_too_old, still_waiting
from .base import ApplicantProfile, ApplyResult, JobContext, load_applicant_profile
from .form_fill.ats import engine_handles, form_url
from .ingest_features import features_path, review_buttons_supported
from .jobicy_link import CLOSED, LATER, link_or_hand_over
from .run_lock import LOCK_PATH, single_run
from .salary.regions import salary_for_region, salary_region
from .tailored_flow import prepare_documents
from .tailoring.review import send_for_manual, send_record
from .tailoring.store import KEEP_DAYS, load_docs, prune, safe_job_dir

logger = logging.getLogger(__name__)

# _apply_to_job: the models were busy, the job keeps its status for a later run (no alert).
WAITS = "waits:"

# LinkedIn URLs use AgentAdapter (see _apply_to_job); rule-based LinkedInAdapter is unused here.
# "form" is the generic form engine for single-page ATS forms; it hands over to "agent".
_ADAPTERS = {
    "form": FormAdapter(),
    "agent": AgentAdapter(),
}


def _unwrap_linkedin_redirect(url: str) -> str:
    """Extract the real destination URL from LinkedIn's /safety/go/ redirect wrapper."""
    parsed = urlparse(url)
    if "linkedin.com" in parsed.netloc and "/safety/go" in parsed.path:
        qs = parse_qs(parsed.query)
        real_urls = qs.get("url", [])
        if real_urls:
            return real_urls[0]
    return url


_JOB_ID_PARAMS = frozenset({"gh_jid", "jobid", "job_id", "jk", "currentjobid", "posting_id", "id"})


def _normalize_url_for_apply_dedup(url: str) -> str:
    """Stable key so duplicate scrape rows for the same posting match before we run the agent."""
    u = (url or "").strip()
    if not u:
        return ""
    u = _unwrap_linkedin_redirect(u)
    parsed = urlparse(u)
    netloc = (parsed.netloc or "").lower()
    path = (parsed.path or "").rstrip("/") or "/"
    scheme = (parsed.scheme or "https").lower()
    # Some boards name the posting in the query (".../jobs/search?gh_jid=123"): keep those keys.
    ids = sorted(
        (k.lower(), v)
        for k, values in parse_qs(parsed.query).items()
        if k.lower() in _JOB_ID_PARAMS
        for v in values[:1]
    )
    query = "?" + "&".join(f"{k}={v}" for k, v in ids) if ids else ""
    return f"{scheme}://{netloc}{path}{query}"


# Statuses of a job whose application was (probably) sent: never apply to it again.
_SENT_STATUSES = ("applied", "unconfirmed")


def _applied_job_ids_by_norm_url(session) -> dict[str, set[int]]:
    rows = (
        session.query(Job.id, Job.url)
        .filter(func.trim(Job.apply_status).in_(_SENT_STATUSES))
        .all()
    )
    out: dict[str, set[int]] = {}
    for jid, u in rows:
        nu = _normalize_url_for_apply_dedup(u or "")
        if not nu:
            continue
        out.setdefault(nu, set()).add(jid)
    return out


def _best_applied_at_by_norm_url(session) -> dict[str, datetime | None]:
    rows = (
        session.query(Job.url, Job.applied_at)
        .filter(func.trim(Job.apply_status).in_(_SENT_STATUSES))
        .all()
    )
    best: dict[str, datetime | None] = {}
    for u, at in rows:
        nu = _normalize_url_for_apply_dedup(u or "")
        if not nu:
            continue
        cur = best.get(nu)
        if at is not None and (cur is None or at > cur):
            best[nu] = at
        elif nu not in best:
            best[nu] = at
    return best


def is_abroad(job: Job) -> bool:
    """True unless the job is known to be in Türkiye: the scorer said so, or, when the scorer gave
    no verdict (old rows, failed scoring), the location names Türkiye."""
    eligibility = job.eligibility or ""
    if eligibility:
        return eligibility != "turkey"
    return not names_turkey(job.location or "")


def profile_for_job(profile: ApplicantProfile, job: Job) -> ApplicantProfile | None:
    """The profile to fill this job's form with, or None if it must wait.

    Jobs outside Türkiye use the salary line of their region (`salary_by_region`, then
    `salary_expectation_international`): converting the TL net monthly figure would undersell
    abroad. Without any such line the job is held back.
    """
    if not is_abroad(job):
        return profile
    region = salary_region(job)
    salary = salary_for_region(region, profile.salary_by_region, legacy=profile.salary_expectation_international)
    if not salary:
        return None
    logger.info("Salary region for %s @ %s: %s", job.title, job.company, region)
    return replace(profile, salary_expectation=salary)


def _hold_for_salary(job: Job, session) -> None:
    job.apply_status = "needs_salary"
    session.commit()
    logger.warning("Held back (no salary for its region): %s @ %s", job.title, job.company)
    send_alert(
        f"⏸️ Not applied yet: {job.title} @ {job.company}\n\n"
        "This job is outside Türkiye. Set salary_by_region (or salary_expectation_international) in "
        "private/profile.private.yaml (then encrypt), and press Retry.",
        buttons=[
            [{"text": "\U0001f504 Retry", "callback_data": f"apply:{job.job_id}"}],
            *([[{"text": "\U0001f517 View Job", "url": job.url}]] if job.url else []),
        ],
    )


def missing_private_data(profile: ApplicantProfile) -> list[str]:
    """Names of the personal inputs a form needs but the profile lacks."""
    missing: list[str] = []
    if not profile.first_name or not profile.last_name:
        missing.append("personal details (private/profile.private.yaml)")
    if not profile.cv_path or not Path(profile.cv_path).is_file():
        missing.append(f"CV file ({profile.cv_path or 'cv_path not set'})")
    return missing


def _stale_reason(job: Job, max_age_days: int, max_press_age_hours: int, now: datetime) -> str | None:
    """Why an approval is too old to act on, or None. 0 turns a limit off."""
    if job_too_old(job.created_at, max_age_days, now):
        return f"the job was found more than {max_age_days} days ago"
    if max_press_age_hours <= 0:
        return None
    if job.approved_at is None:
        return "Apply was pressed before press times were kept"
    if as_utc(job.approved_at) < now - timedelta(hours=max_press_age_hours):
        return f"Apply was pressed more than {max_press_age_hours} hours ago"
    return None


def _send_expired_alert(job: Job, reason: str, job_is_too_old: bool) -> None:
    """A press that is too old can be made again; a job found too long ago stays too old, so
    pressing again would only expire it again: that alert points to the site instead."""
    url = job.url or ""
    if job_is_too_old:
        text = (f"\u231b Not applied: the job is too old\n\n{job.title} @ {job.company}\n"
                f"{reason}, so it is most likely filled. If it is still open, apply on the site.")
    else:
        text = (f"\u231b Not applied: the approval is too old\n\n{job.title} @ {job.company}\n"
                f"{reason}. Press Apply again if you still want it.")
    send_alert(text, buttons=[[{"text": "\U0001f517 View Job", "url": url}]] if url else None)


def _expire_stale_approvals(
    session, jobs: list[Job], max_age_days: int, max_press_age_hours: int
) -> list[Job]:
    """Mark approvals too old to act on as `expired`, tell the user, and return the rest.

    A press left in the queue while the runner was off (for weeks once) must not turn into an
    application the user no longer expects.
    """
    now = datetime.now(timezone.utc)
    fresh: list[Job] = []
    for job in jobs:
        reason = _stale_reason(job, max_age_days, max_press_age_hours, now)
        if reason is None:
            fresh.append(job)
            continue
        job.apply_status = "expired"
        session.commit()
        logger.info("Skipping apply (%s): %s @ %s", reason, job.title, job.company)
        _send_expired_alert(job, reason, job_too_old(job.created_at, max_age_days, now))
    return fresh


def _drop_already_sent(session, jobs: list[Job]) -> list[Job]:
    """Approved rows that were never sent. A row with applied_at was sent (applied or unconfirmed)
    and got queued again, e.g. by an ingest running older code: mark it applied, do not resend."""
    unsent: list[Job] = []
    for job in jobs:
        if job.applied_at is None:
            unsent.append(job)
            continue
        job.apply_status = "applied"
        session.commit()
        logger.info("Skipping apply (this row was already sent): %s @ %s", job.title, job.company)
    return unsent


def prepare_pending_apply_jobs(
    session,
    pending_jobs: list[Job],
    max_age_days: int | None = None,
    max_press_age_hours: int | None = None,
) -> list[Job]:
    """
    Drop work that would waste an agent run or that the user no longer expects:
    - this row was already sent (it has applied_at);
    - the job was scraped more than `max_age_days` ago (default: settings.approval_max_age_days);
    - Apply was pressed more than `max_press_age_hours` ago, or at an unknown time
      (default: settings.approval_max_age_hours);
    - another row with the same normalized URL is already applied;
    - multiple approved rows share the same URL (only the first by id is kept).
    """
    applied_ids = _applied_job_ids_by_norm_url(session)
    applied_at_by_nu = _best_applied_at_by_norm_url(session)
    still: list[Job] = []
    seen_approved_url: set[str] = set()
    fresh_jobs = _expire_stale_approvals(
        session,
        _drop_already_sent(session, pending_jobs),
        settings.approval_max_age_days if max_age_days is None else max_age_days,
        settings.approval_max_age_hours if max_press_age_hours is None else max_press_age_hours,
    )

    for job in sorted(fresh_jobs, key=lambda j: j.id):
        nu = _normalize_url_for_apply_dedup(job.url or "")
        if not nu:
            still.append(job)
            continue

        ids_applied = applied_ids.get(nu)
        if ids_applied is not None and job.id not in ids_applied:
            job.apply_status = "applied"
            job.applied_at = applied_at_by_nu.get(nu) or datetime.now(timezone.utc)
            session.commit()
            logger.info(
                "Skipping apply (URL already applied on another row): %s @ %s",
                job.title,
                job.company,
            )
            continue

        if nu in seen_approved_url:
            job.apply_status = "duplicate"
            session.commit()
            logger.info(
                "Skipping apply (duplicate approved URL in queue): %s @ %s",
                job.title,
                job.company,
            )
            continue

        seen_approved_url.add(nu)
        still.append(job)

    return still


def pending_apply_job_count() -> int:
    """How many jobs would run after URL dedup (for CI / scripts). Commits skip/duplicate updates."""
    init_db()
    session = get_session()
    try:
        pending = (
            session.query(Job)
            .filter(func.trim(Job.apply_status).in_(PENDING_STATUSES))
            .all()
        )
        return len(prepare_pending_apply_jobs(session, pending))
    finally:
        session.close()


def _looks_like_already_applied(message: str) -> bool:
    """LinkedIn / ATS says the user already applied; treat as done, not a retryable failure."""
    m = (message or "").lower()
    return any(
        phrase in m
        for phrase in (
            "already applied",
            "already submitted",
            "applied ",  # 'Applied 2 days ago'
            "başvurdunuz",
            "başvurunuz gönderildi",
            "you've applied",
            "you have applied",
        )
    )


def _pick_adapter(url: str, job: Job | None = None) -> str:
    """'agent' for LinkedIn and unknown sites, 'form' for the ATS forms the engine knows."""
    if "linkedin.com" in url.lower():
        return "agent"
    source, job_id = (job.source or "", job.job_id or "") if job else ("", "")
    return "form" if engine_handles(url, source=source, job_id=job_id) else "agent"


def _job_context(job: Job) -> JobContext:
    return JobContext(
        title=job.title or "", company=job.company or "", location=job.location or "",
        description=job.description or "",
    )


async def _run_adapter(
    adapter_key: str, url: str, job: Job, profile: ApplicantProfile, context: JobContext | None = None,
) -> ApplyResult:
    """The chosen adapter; when the form engine cannot finish, the agent takes the job over. An adapter
    that raises fails this job only ("crashed: ..."), so the run goes on to the next one."""
    context = context or _job_context(job)
    if adapter_key == "form":
        page_url = form_url(url, source=job.source or "", job_id=job.job_id or "")
        result = await _guarded("form", _ADAPTERS["form"].apply(page_url, profile, context))
        if result.success or not result.message.startswith("fallback:"):
            return result
        logger.info("Form engine handed over to the agent: %s", result.message)
    return await _guarded("agent", _ADAPTERS["agent"].apply(url, profile, context))


async def _guarded(adapter_key: str, call: Any) -> ApplyResult:
    """The adapter's result; an exception becomes a failed result (it may have come after submit, so no
    other adapter tries the job on its own: the user gets Retry)."""
    try:
        return await call
    except Exception as exc:  # noqa: BLE001 - one job's crash must not stop the others (run 47391650410)
        logger.exception("The %s adapter crashed", adapter_key)
        return ApplyResult(success=False, message=f"crashed: {type(exc).__name__}: {str(exc)[:200]}",
                           adapter_used=adapter_key)


def owner_applies(result: ApplyResult) -> bool:
    """The bot did not apply, or cannot tell: the owner may apply themselves (a closed job or one that waits: no)."""
    return not result.success and not result.message.startswith(("job_closed", WAITS))


def apply_link(job: Job, result: ApplyResult | None) -> str:
    """Where the owner applies: the form the bot stopped on at a captcha, else the job's application page."""
    if result is not None and result.message.startswith("captcha:"):
        return result.message.split("captcha:", 1)[1].strip()
    return job.apply_url or job.url or ""


def _send_docs_to_owner(job: Job, prepared: Any, result: ApplyResult) -> None:
    """The cover letter (and the tailored CV) for the owner to apply with; nothing when none was drafted."""
    if prepared.docs is not None and not send_for_manual(job, prepared.docs, prepared.profile,
                                                         apply_url=apply_link(job, result)):
        logger.warning("Documents not sent for applying by hand: %s @ %s", job.title, job.company)


def _send_stored_docs_to_owner(job: Job, profile: ApplicantProfile, docs_root: Path) -> None:
    """Before this run drafted anything (a Jobicy handover): the documents an earlier run stored, if any,
    with the job's own salary line (none for a job abroad without one: never the TRY figure)."""
    docs = load_docs(safe_job_dir(docs_root, job.job_id))
    job_profile = profile_for_job(profile, job) or replace(profile, salary_expectation="")
    if docs is not None and not send_for_manual(job, docs, job_profile, apply_url=apply_link(job, None)):
        logger.warning("Documents not sent for applying by hand: %s @ %s", job.title, job.company)


def _send_manual_alert(job: Job, reason: str, retry: bool = False) -> None:
    """The user applies on the site. No Retry unless asked (the bot would stop at the same wall);
    a Jobicy session problem gets one, for after the session is saved again."""
    link = job.apply_url or job.url or ""
    buttons = [[{"text": "\U0001f4dd Apply on the site", "url": link}]] if link else []
    if retry:
        buttons = [*buttons, [{"text": "\U0001f504 Retry", "callback_data": f"apply:{job.job_id}"}]]
    send_alert(
        f"\U0001f510 Apply on the site yourself\n\n{job.title} @ {job.company}\n{reason}",
        buttons=buttons or None,
    )


def hand_to_user_if_blocked(job: Job, session) -> bool:
    """A source the bot cannot apply on (members-only board, no form): mark the job `manual`,
    tell the user, and return True; no adapter runs and the daily budget is untouched."""
    reason = auto_apply_blocker(job.source)
    if not reason:
        return False
    job.apply_status = "manual"
    session.commit()
    logger.info("Handed to the user (%s): %s @ %s", reason, job.title, job.company)
    _send_manual_alert(job, reason)
    return True


def _waits_for_models(job: Job) -> bool:
    return still_waiting(job.approved_at, settings.letter_wait_hours, datetime.now(timezone.utc))


async def _apply_to_job(
    job: Job, profile: ApplicantProfile, session, context: JobContext | None = None,
) -> ApplyResult:
    """Run the appropriate adapter. Falls back to agent if rule-based fails."""
    # Other sources keep the employer's application link apart from the listing page.
    target_url = job.apply_url or job.url
    # LinkedIn jobs go directly to the AI agent (rule-based adapter
    # struggles with login security checks that the agent can handle)
    adapter_key = _pick_adapter(target_url, job)
    logger.info("Applying to '%s' @ %s via %s", job.title, job.company, adapter_key)

    result = await _run_adapter(adapter_key, target_url, job, profile, context)

    # Handle LinkedIn external redirect -> re-route to the right adapter
    if not result.success and result.message.startswith("external:"):
        external_url = result.message.split("external:", 1)[1]
        target_url = _unwrap_linkedin_redirect(external_url)
        logger.info("External redirect to: %s", target_url)
        adapter_key = _pick_adapter(target_url, job)
        logger.info("Re-routing to %s adapter", adapter_key)
        result = await _run_adapter(adapter_key, target_url, job, profile, context)

    # Every model was busy through the retries: nothing was sent, a later run tries again.
    if not result.success and result.message.startswith(MODELS_BUSY) and _waits_for_models(job):
        logger.info("Models busy; the job waits for a later run: %s @ %s", job.title, job.company)
        return ApplyResult(success=False, message=f"{WAITS} {result.message}", adapter_used=result.adapter_used)

    # The form engine clicked submit but saw no confirmation: maybe sent, so never retried.
    if not result.success and result.message.startswith("unconfirmed:"):
        job.apply_status = "unconfirmed"
        job.applied_at = datetime.now(timezone.utc)
        session.commit()
        logger.warning("Submitted without confirmation: %s @ %s", job.title, job.company)
        return result

    # The site wants an account: the agent never signs up, so the user applies there.
    if not result.success and result.message.startswith("login_required:"):
        job.apply_status = "manual"
        session.commit()
        detail = result.message.split(":", 1)[1].strip() or "The site asks for an account"
        logger.info("Account needed, handed to the user: %s @ %s (%s)", job.title, job.company, detail)
        return ApplyResult(success=False, message=f"manual:{detail}", adapter_used=result.adapter_used)

    # After all attempts, if captcha is the final result, mark accordingly
    if not result.success and "captcha" in result.message.lower():
        job.apply_status = "captcha"
        session.commit()
        return ApplyResult(
            success=False,
            message=f"captcha:{target_url}",
            adapter_used=result.adapter_used,
        )

    if not result.success and "job_closed" in result.message.lower():
        # Listing gone vs "you already applied" — already-applied counts as applied (not closed).
        if _looks_like_already_applied(result.message):
            job.apply_status = "applied"
            job.applied_at = datetime.now(timezone.utc)
            session.commit()
            logger.info(
                "Already applied on site (job_closed text): %s @ %s", job.title, job.company
            )
            return ApplyResult(
                success=True,
                message="already_applied_on_site",
                adapter_used=result.adapter_used,
            )
        job.apply_status = "closed"
        session.commit()
        logger.info("Job closed/expired: %s @ %s", job.title, job.company)
        return result

    # Agent said failure but page shows prior application — same outcome as success for the DB.
    if not result.success and _looks_like_already_applied(result.message):
        job.apply_status = "applied"
        job.applied_at = datetime.now(timezone.utc)
        session.commit()
        logger.info("Marked applied (already applied on site): %s @ %s", job.title, job.company)
        return ApplyResult(
            success=True,
            message="already_applied_on_site",
            adapter_used=result.adapter_used,
        )

    # Update DB
    if result.success:
        job.apply_status = "applied"
        job.applied_at = datetime.now(timezone.utc)
    else:
        job.apply_status = "failed"
    session.commit()

    return result


async def run_applicant() -> None:
    """Process jobs with apply_status=approved (set by telegram-ingest or test workflow)."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    # Suppress noisy browser-use storage_state+user_data_dir warnings
    logging.getLogger("browser_use.utils").setLevel(logging.ERROR)

    logger.info("=== Auto-Apply Runner Starting ===")
    init_db()
    logger.info("Using SQLite: %s", engine.url)
    profile = load_applicant_profile()
    # The phone (a secret the model rewrites without its 0) and names as sites show them ("Öden").
    emit_masks(owner_values(profile))
    session = get_session()

    # trim() avoids missing rows if the column ever has accidental whitespace
    pending_jobs = (
        session.query(Job)
        .filter(func.trim(Job.apply_status).in_(PENDING_STATUSES))
        .all()
    )
    pending_jobs = prepare_pending_apply_jobs(session, pending_jobs)

    if not pending_jobs:
        total = session.query(Job).count()
        by_status = dict(
            session.query(Job.apply_status, func.count(Job.id))
            .group_by(Job.apply_status)
            .all()
        )
        logger.info(
            "No pending applications (approved or reviewed). "
            "total_jobs=%s by_status=%s",
            total,
            by_status,
        )
        session.close()
        return

    # Only now: a misconfigured runner with nothing to do should not alert every 30 minutes.
    missing = missing_private_data(profile)
    if missing:
        msg = f"Auto-apply stopped: missing {', '.join(missing)} (run `python -m src.private_files decrypt`)"
        logger.error("%s", msg)
        send_alert(f"⚠️ {msg}")
        session.close()
        raise SystemExit(1)

    # Check daily limit
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    applied_today = (
        session.query(Job)
        .filter(Job.apply_status.in_(_SENT_STATUSES), Job.applied_at >= today_start)
        .count()
    )
    remaining_budget = max(0, settings.max_daily_applications - applied_today)

    if remaining_budget == 0:
        logger.warning(
            "Daily application limit reached: %d/%d applied today (UTC). "
            "Pending approved jobs wait until UTC midnight or higher max_daily_applications.",
            applied_today,
            settings.max_daily_applications,
        )
        session.close()
        return

    logger.info(
        "Processing %d applications (budget: %d/%d)",
        min(len(pending_jobs), remaining_budget),
        remaining_budget,
        settings.max_daily_applications,
    )

    applied_count = 0
    # Review messages count against the day's budget too: no more drafts than applications left.
    drafted_count = 0
    docs_root = Path(settings.tailored_docs_dir)
    pruned = prune(docs_root, datetime.now(timezone.utc))
    if pruned:
        logger.info("Deleted %d tailored-docs folders older than %d days", pruned, KEEP_DAYS)
    review_ready = review_buttons_supported(features_path(settings.db_url),
                                            max_age=timedelta(minutes=settings.ingest_stale_minutes))
    try:
        for job in pending_jobs:
            if applied_count + drafted_count >= remaining_budget:
                break

            if hand_to_user_if_blocked(job, session):
                continue

            # Jobicy shows the employer's link only to members: found with the owner's saved session.
            jobicy_problem = await link_or_hand_over(job, session)
            if jobicy_problem == LATER:
                continue
            if jobicy_problem == CLOSED:
                send_alert(f"\U0001f6ab Job closed\n\n{job.title} @ {job.company}\nThe employer's posting is gone.")
                continue
            if jobicy_problem:
                _send_manual_alert(job, jobicy_problem, retry=True)
                _send_stored_docs_to_owner(job, profile, docs_root)
                continue

            job_profile = profile_for_job(profile, job)
            if job_profile is None:
                _hold_for_salary(job, session)
                continue

            prepared = await prepare_documents(
                job, job_profile, session, now=datetime.now(timezone.utc), root=docs_root,
                enabled=settings.tailored_docs_enabled, review_on=settings.tailored_docs_review,
                review_ready=review_ready,
            )
            if prepared is None:
                drafted_count += job.apply_status == AWAITING_REVIEW
                continue

            result = await _apply_to_job(job, prepared.profile, session, prepared.context)
            if result.message.startswith(WAITS):
                continue
            if result.message.startswith("manual:"):
                _send_manual_alert(job, result.message.split(":", 1)[1].strip())
                _send_docs_to_owner(job, prepared, result)
                continue
            applied_count += 1

            job_url = job.url or ""

            if result.message.startswith("job_closed"):
                reason = result.message.split(":", 1)[1].strip() if ":" in result.message else "Job is no longer available"
                logger.info("Job closed: %s @ %s — %s", job.title, job.company, reason)
                send_alert(
                    f"\U0001f6ab Job unavailable\n\n"
                    f"{job.title} @ {job.company}\n"
                    f"{reason}",
                    buttons=[[{"text": "\U0001f517 View Job", "url": job_url}]] if job_url else None,
                )
                continue
            elif result.success:
                logger.info("Applied: %s @ %s via %s", job.title, job.company, result.adapter_used)
                send_alert(
                    f"\u2705 Applied successfully!\n\n"
                    f"{job.title} @ {job.company}\n"
                    f"via {result.adapter_used}",
                    buttons=[[{"text": "\U0001f517 View Job", "url": job_url}]] if job_url else None,
                )
                if prepared.docs is not None and not settings.tailored_docs_review:
                    send_record(job, prepared.docs, prepared.profile)
            elif result.message.startswith("captcha:"):
                captcha_url = result.message.split("captcha:", 1)[1]
                logger.warning("Captcha blocked: %s @ %s", job.title, job.company)
                send_alert(
                    f"\U0001f512 Captcha detected\n\n"
                    f"{job.title} @ {job.company}\n"
                    f"Form filled but captcha blocked submission.",
                    buttons=[[{"text": "\U0001f4dd Apply Manually", "url": captcha_url}]],
                )
            elif result.message.startswith("unconfirmed:"):
                # No Retry button: the application may have gone through.
                send_alert(
                    f"\u26a0\ufe0f Submitted, but no confirmation seen\n\n"
                    f"{job.title} @ {job.company}\n"
                    f"Check your email or the site before applying again.",
                    buttons=[[{"text": "\U0001f517 View Job", "url": job_url}]] if job_url else None,
                )
            elif result.message.startswith("browser_loop_detected:"):
                detail = result.message.split("browser_loop_detected:", 1)[1].strip()
                logger.warning(
                    "Browser loop (repetition/stagnation): %s @ %s — %s",
                    job.title,
                    job.company,
                    detail,
                )
                loop_buttons = [
                    [{"text": "\U0001f504 Retry", "callback_data": f"apply:{job.job_id}"}],
                ]
                if job_url:
                    loop_buttons.append([{"text": "\U0001f517 View Job", "url": job_url}])
                send_alert(
                    f"\U0001f501 Loop detected (repetition/stagnation threshold)\n\n"
                    f"{job.title} @ {job.company}\n"
                    f"{detail}\n"
                    f"Apply run stopped automatically.",
                    buttons=loop_buttons,
                )
            else:
                logger.warning("Failed: %s @ %s - %s", job.title, job.company, result.message)
                buttons = [
                    [{"text": "\U0001f504 Retry", "callback_data": f"apply:{job.job_id}"}],
                ]
                if job_url:
                    buttons.append([{"text": "\U0001f517 View Job", "url": job_url}])
                send_alert(
                    f"\u274c Application failed\n\n"
                    f"{job.title} @ {job.company}\n"
                    f"{result.message[:200]}",
                    buttons=buttons,
                )

            if owner_applies(result):
                _send_docs_to_owner(job, prepared, result)
            # No pause before the next job: each application takes minutes already, and a pause here
            # only kept the next run waiting (owner, 2026-12-05). The daily budget still caps the pace.

    finally:
        session.close()

    # applied_count counts tries (the budget), whatever their outcome: a timed-out run is one.
    logger.info("=== Auto-Apply Runner Finished (%d tried) ===", applied_count)


def main(lock_path: Path = LOCK_PATH) -> None:
    """Entry point. Skips the run while another one on this machine is still applying."""
    with single_run(lock_path) as acquired:
        if not acquired:
            logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                                handlers=[logging.StreamHandler(sys.stdout)])
            logger.info("Another apply run is in progress on this machine; skipped this one.")
            return
        asyncio.run(run_applicant())


if __name__ == "__main__":
    main()
