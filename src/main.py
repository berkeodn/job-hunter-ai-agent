import asyncio
import json
import logging
import sys
from dataclasses import replace

from sqlalchemy import func, or_

from config import settings
from src.db.database import get_session, init_db
from src.db.models import Job
from src.matcher.priority import notify_order
from src.matcher.profile import (
    is_blacklisted,
    load_profile,
    passes_location_postfilter,
    passes_prefilter,
)
from src.notifier.telegram import (
    eligibility_badge,
    send_alert,
    send_job_notification,
    send_rejected_notification,
)
from src.notify_quota import cap_unclear, carried_over, per_country_quota, unclear_sent
from src.score_stage import drop_other_roles, score_stage
from src.scraper.linkedin import scrape_all_pages, search_window, seconds_since
from src.sources.apply_support import auto_apply_blocker
from src.sources.filters import outside_targets
from src.sources.pipeline import collect_from_sources
from src.untrusted_text import find_injection_lines

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


async def run() -> None:
    logger.info("=== Job Hunter AI Agent: pipeline starting ===")
    init_db()
    profile = load_profile()

    session = get_session()
    stats = {"scraped": 0, "new": 0, "prefiltered": 0, "scored": 0, "notified": 0}

    try:
        # ── Stage 0: Retry un-scored jobs from previous runs ─────
        # Not the ones hidden as duplicates (notified, never scored): run 48882258611 scored 11 of them,
        # and their scores went nowhere.
        retry_jobs = drop_other_roles(session, (
            session.query(Job)
            .filter(Job.passed_prefilter == True, Job.match_score == None, Job.notified == False)  # noqa: E711, E712
            .all()
        ), profile)
        if retry_jobs:
            logger.info("Found %d un-scored jobs from previous runs", len(retry_jobs))

        # ── Stage 1a: other sources first (remote boards, company career pages, HN) ──
        # About 10 s and few jobs: saved before LinkedIn's long, throttled scrape.
        # A failure here (DB, bad regex in profile.yaml) must not stop the LinkedIn scrape.
        try:
            source_jobs, stats["sources"] = await collect_from_sources(session, profile, profile.sources)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Other sources failed; continuing with LinkedIn only")
            session.rollback()
            send_alert(f"⚠️ Other job sources failed this run, LinkedIn results still go out.\n\n{exc}"[:500])
            source_jobs, stats["sources"] = [], {}
        stats["new"] += len(source_jobs)
        candidates: list[Job] = list(source_jobs)

        # ── Stages 1-3: Scrape → Dedup → Pre-filter ────────────
        # For each search query, scrape ALL available pages using
        # LinkedIn's seeMoreJobPostings API (infinite scroll).
        since_last = seconds_since(
            session.query(func.max(Job.created_at))
            .filter(or_(Job.source.is_(None), Job.source == "linkedin"))
            .scalar()
        )
        for search in profile.searches:
            query = replace(search, time_posted=search_window(
                search.time_posted, since_last,
                margin_s=settings.linkedin_window_margin_s, min_s=settings.linkedin_window_min_s,
            ))
            logger.info("Searching: %s (%s, window %s)", query.keywords, query.location, query.time_posted)

            raw_jobs = await scrape_all_pages(query)
            postfilter = profile.location_postfilter if search.location_postfilter else []
            _before_pf = len(raw_jobs)
            raw_jobs = [
                r
                for r in raw_jobs
                if passes_location_postfilter(r.location, postfilter) and not outside_targets(r.location)
            ]
            if _before_pf != len(raw_jobs):
                # Türkiye-only post-filter, and Greece / Eastern Europe (not targets) for every search.
                logger.info(
                    "Location post-filter: %d -> %d jobs",
                    _before_pf,
                    len(raw_jobs),
                )
            stats["scraped"] += len(raw_jobs)

            # Dedup & store
            new_jobs: list[Job] = []
            for raw in raw_jobs:
                existing = session.query(Job).filter(Job.job_id == raw.job_id).first()
                if existing:
                    continue
                job = Job(
                    job_id=raw.job_id,
                    title=raw.title,
                    company=raw.company,
                    location=raw.location,
                    url=raw.url,
                    posted_time=raw.posted_time,
                )
                session.add(job)
                new_jobs.append(job)

            session.commit()
            stats["new"] += len(new_jobs)

            if not new_jobs:
                logger.info("No new jobs for query '%s'", search.keywords)
                continue

            # Blacklist + title pre-filter
            title_passed = [
                j for j in new_jobs
                if not is_blacklisted(j.company, profile)
                and passes_prefilter(j.title, "", profile)
            ]
            logger.info(
                "Query '%s': %d scraped, %d new, %d passed title filter",
                search.keywords, len(raw_jobs), len(new_jobs), len(title_passed),
            )

            if not title_passed:
                continue

            # The description is read in the score stage, only for jobs picked for scoring.
            for job in title_passed:
                job.passed_prefilter = True
            candidates.extend(title_passed)
            session.commit()

        stats["prefiltered"] = len(candidates)
        stats["retried"] = len(retry_jobs)
        logger.info("Total scraped: %d, new: %d, filtered: %d, retried: %d", stats["scraped"], stats["new"], stats["prefiltered"], stats["retried"])

        if not candidates and not retry_jobs:
            logger.info("No jobs to score. Done.")
            _log_summary(stats)
            _send_summary(stats)
            return

        # ── Stage 3.5: Content-based dedup (same title+company within N days) ──
        from datetime import datetime, timedelta, timezone
        dedup_cutoff = datetime.now(timezone.utc) - timedelta(days=settings.dedup_days)

        def _is_duplicate(job: Job) -> bool:
            """Check if we notified a same title+company job within the dedup window."""
            normalised_title = job.title.strip().lower()
            normalised_company = job.company.strip().lower()
            return (
                session.query(Job)
                .filter(
                    Job.id != job.id,
                    Job.notified == True,  # noqa: E712
                    Job.created_at >= dedup_cutoff,
                    Job.title.ilike(normalised_title),
                    Job.company.ilike(normalised_company),
                )
                .first()
                is not None
            )

        seen_pairs: set[tuple[str, str]] = set()

        deduped_candidates: list[Job] = []
        for job in candidates:
            key = (job.title.strip().lower(), job.company.strip().lower())
            if key in seen_pairs or _is_duplicate(job):
                job.notified = True
                logger.info("Duplicate (already notified): %s @ %s", job.title, job.company)
            else:
                seen_pairs.add(key)
                deduped_candidates.append(job)
        session.commit()

        deduped_retries: list[Job] = []
        for job in retry_jobs:
            key = (job.title.strip().lower(), job.company.strip().lower())
            if key in seen_pairs or _is_duplicate(job):
                job.notified = True
                job.match_score = -1.0
                logger.info("Duplicate retry (already notified): %s @ %s", job.title, job.company)
            else:
                seen_pairs.add(key)
                deduped_retries.append(job)
        session.commit()

        logger.info(
            "Content dedup: %d candidates → %d, %d retries → %d",
            len(candidates), len(deduped_candidates),
            len(retry_jobs), len(deduped_retries),
        )

        # ── Stage 4: AI Scoring ──────────────────────────────────
        if not settings.gemini_api_key:
            logger.warning("GEMINI_API_KEY not set — skipping AI scoring")
        else:
            stats["scored"] = score_stage(session, profile, deduped_retries, deduped_candidates)

        # ── Stage 5: Notify ──────────────────────────────────────
        all_to_notify = deduped_retries + deduped_candidates
        above_threshold: list[Job] = []
        below_threshold: list[Job] = []
        for job in all_to_notify:
            if job.notified or job.match_score is None:
                continue
            if job.match_score >= settings.score_threshold:
                above_threshold.append(job)
            else:
                below_threshold.append(job)

        # At most notify_per_country per country: matches first, held-back matches of earlier runs too.
        held = carried_over(session, now=datetime.now(timezone.utc), days=settings.notify_carry_over_days,
                            threshold=settings.score_threshold, exclude=all_to_notify)
        matches, worth_showing = per_country_quota(
            above_threshold + held, [j for j in below_threshold if _show_eliminated(j)], settings.notify_per_country)
        held_back = len(above_threshold) + len(held) - len(matches)
        now = datetime.now(timezone.utc)
        matches, unclear_held = cap_unclear(
            matches, already=unclear_sent(session, now=now, threshold=settings.score_threshold),
            per_country=settings.notify_unclear_per_country_day)
        # Jobs in Türkiye go out after all the others; each part from the best score down.
        matches.sort(key=notify_order)
        worth_showing.sort(key=notify_order)
        this_run = {id(job) for job in above_threshold}
        sent_now = sum(id(job) in this_run for job in matches)

        _send_summary(stats, len(above_threshold), len(below_threshold), sent=sent_now)

        if matches:
            wait = _origin_line(sent_now, len(matches) - sent_now)
            wait += (f"\n{held_back} more wait: at most {settings.notify_per_country} per country a run"
                     if held_back else "")
            if unclear_held:
                wait += (f"\n{len(unclear_held)} more wait (abroad, visa not mentioned): at most "
                         f"{settings.notify_unclear_per_country_day} per country a day")
            send_alert(f"✅ MATCHING JOBS ({len(matches)})\nScore >= {settings.score_threshold}{wait}")
            for job in matches:
                reasons = json.loads(job.match_reasons or "[]")
                missing = json.loads(job.missing_skills or "[]")
                sent = send_job_notification(
                    title=job.title,
                    company=job.company,
                    location=job.location,
                    url=job.url,
                    score=int(job.match_score),
                    reasons=reasons,
                    missing_skills=missing,
                    posted_time=job.posted_time,
                    work_type=job.work_type,
                    job_id=_apply_button_id(job),
                    badge=_badge(job),
                    source=job.source or "linkedin",
                )
                if sent:
                    job.notified = True
                    job.notified_at = now.replace(tzinfo=None)
                    stats["notified"] += 1

        if worth_showing:
            send_alert(
                f"🚫 AI ELIMINATED ({len(below_threshold)}, showing {len(worth_showing)})\n"
                f"Score < {settings.score_threshold}; shown if ≥ {settings.rejected_notify_min_score} and eligible"
            )
            for job in worth_showing:
                missing = json.loads(job.missing_skills or "[]")
                send_rejected_notification(
                    title=job.title,
                    company=job.company,
                    location=job.location,
                    url=job.url,
                    score=int(job.match_score),
                    rejection_reason=job.rejection_reason or "",
                    missing_skills=missing,
                    posted_time=job.posted_time,
                    work_type=job.work_type,
                    job_id=_apply_button_id(job),
                )

        _log_summary(stats)

        session.commit()

    finally:
        session.close()


# HN links point at a forum comment, not an application form: no Apply button for them.
def _apply_button_id(job: Job) -> str:
    """The job id for the Telegram Apply button, or "" to send the message without one."""
    return "" if auto_apply_blocker(job.source) else job.job_id


HIDDEN_INSTRUCTIONS_NOTE = "\u26a0\ufe0f hidden instructions for AI in this posting"


def _badge(job: Job) -> str:
    """Eligibility badge, a note when the user has to apply on the site, and a warning when the
    posting hides lines aimed at a model (they were left out of every prompt)."""
    note = "\U0001f510 apply on the site" if auto_apply_blocker(job.source) else ""
    warning = HIDDEN_INSTRUCTIONS_NOTE if find_injection_lines(job.description) else ""
    return "  ".join(part for part in (eligibility_badge(job.eligibility), note, warning) if part)


def _show_eliminated(job: Job) -> bool:
    """One Telegram message per eliminated job only when it is close and takeable."""
    return (job.match_score or 0) >= settings.rejected_notify_min_score and job.eligibility != "not_eligible"


def _source_lines(stats: dict) -> list[str]:
    lines = []
    for name, s in (stats.get("sources") or {}).items():
        tail = f" ⚠️ {s['error'][:60]}" if s.get("error") else ""
        lines.append(f"  {name}: {s.get('new', 0)} new / {s.get('fetched', 0)}{tail}")
    return lines


def _log_summary(stats: dict) -> None:
    logger.info("=== Pipeline Summary ===")
    logger.info("  Scraped:      %d", stats["scraped"])
    logger.info("  New:           %d", stats["new"])
    logger.info("  Pre-filtered:  %d", stats["prefiltered"])
    logger.info("  Retried:       %d", stats.get("retried", 0))
    logger.info("  AI scored:     %d", stats["scored"])
    logger.info("  Notified:      %d", stats["notified"])
    logger.info("========================")


def _origin_line(now: int, earlier: int) -> str:
    """Where the matches sent come from, when some waited from earlier runs."""
    return f"\n{now} from this run, {earlier} from earlier runs" if earlier else ""


def _matched_line(matched: int, sent: int | None) -> str:
    """This run's matches; how many go out now and how many wait, when not all of them go."""
    line = f"Matched:       {matched}"
    if sent is None or sent >= matched:
        return line
    waiting = matched - sent
    return f"{line} ({sent} sent, {waiting} {'waits' if waiting == 1 else 'wait'})"


def _send_summary(stats: dict, matched: int = 0, eliminated: int = 0, sent: int | None = None) -> None:
    """AI scored = Matched + Eliminated: every job the run scored, by its score."""
    icon = "✅" if matched > 0 else "📭"
    lines = [
        f"{icon} Pipeline Summary\n",
        f"Scraped:       {stats['scraped']}",
        f"New:           {stats['new']}",
        f"Pre-filtered:  {stats['prefiltered']}",
        f"AI scored:     {stats['scored']}",
        _matched_line(matched, sent),
        f"Eliminated:    {eliminated}",
    ]
    if stats.get("sources"):
        lines += ["", "Other sources:", *_source_lines(stats)]
    send_alert("\n".join(lines))


if __name__ == "__main__":
    asyncio.run(run())
