"""The run's Telegram summary and the headers of the match messages, in words that add up.

Each block splits its number into the lines below it: what was found (LinkedIn apart from the other
boards), what became of the new jobs and of those earlier runs left unscored, and what became of the
matches. Approved by the owner on 2026-12-12.
Telegram shows these in a proportional font, so nothing is padded into columns.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from config import settings
from src.score_report import OriginReport, ScoreReport

_DROPPED_WHY = "(language, work permit or closed)"
_COUNTRY_NAMES = {"us": "the US", "uk": "the UK", "uae": "the UAE", "europe": "Europe-wide jobs",
                  "remote": "remote jobs", "unknown": "jobs with no clear place"}


@dataclass(frozen=True)
class NotifyCounts:
    """What became of this run's scored jobs in Telegram."""
    matched: int = 0          # score >= threshold
    sent: int = 0             # matches sent now
    unclear_wait: int = 0     # matches waiting: abroad, no visa mentioned (a few per country a day)
    quota_wait: int = 0       # matches waiting: notify_per_country
    below: int = 0            # below the threshold
    close_sent: int = 0       # below the threshold, sent as close ones


def country_name(key: str) -> str:
    return _COUNTRY_NAMES.get(key, key.replace("_", " ").title())


def _plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _source_lines(sources: Mapping[str, Mapping]) -> list[str]:
    if not sources:
        return []
    fetched = sum(s.get("fetched", 0) for s in sources.values())
    new = sum(s.get("new", 0) for s in sources.values())
    found = sorted(((n, s) for n, s in sources.items() if s.get("new")), key=lambda item: -item[1]["new"])
    quiet = [name for name, s in sources.items() if not s.get("new") and not s.get("error")]
    lines = [f"• Other boards: {fetched:,} postings, {new:,} new that fit your searches"]
    if found:
        lines.append("  " + " · ".join(f"{name} {s['new']:,}/{s.get('fetched', 0):,}" for name, s in found))
    if quiet:
        lines.append("  nothing new: " + ", ".join(quiet))
    lines += [f"  ⚠️ {name} failed: {s['error'][:60]}" for name, s in sources.items() if s.get("error")]
    return lines


def _found_block(stats: Mapping) -> list[str]:
    return ["🔎 Found",
            f"• LinkedIn: {stats.get('scraped', 0):,} postings, {stats.get('linkedin_new', 0):,} new",
            *_source_lines(stats.get("sources") or {}),
            f"→ {_plural(stats.get('prefiltered', 0), 'new job', 'new jobs')} left after the title filter"]


def _wait_reasons(report: OriginReport) -> str:
    parts = []
    if report.capped:
        places = ", ".join(f"{count:,} in {country_name(country)}" for country, count in report.capped)
        parts.append(f"{places} (at most {settings.scoring_per_country} a country a run)")
    if report.unreadable:
        parts.append(f"{report.unreadable:,} whose LinkedIn page did not open (tried again)")
    if report.day_full:
        parts.append(f"{report.day_full:,} in countries that have their {settings.matches_per_country_day} "
                     "matches today")
    if report.off_target:
        parts.append(f"{report.off_target:,} outside the target countries "
                     f"(dropped after {settings.unscored_max_age_days} days)")
    if report.not_reached:
        minutes = round(settings.scoring_time_budget_s / 60)
        parts.append(f"{report.not_reached:,} not reached ({settings.gemini_max_per_run} jobs or {minutes} "
                     "minutes a run)")
    return ", ".join(parts)


def _outcome_lines(report: OriginReport, wait_label: str) -> list[str]:
    lines = []
    if report.dropped:
        lines.append(f"• {report.dropped:,} dropped on reading the posting {_DROPPED_WHY}")
    if report.scored:
        lines.append(f"• {report.scored:,} scored by AI")
    if report.waiting:
        lines.append(f"• {report.waiting:,} {wait_label}: {_wait_reasons(report)}")
    return lines


def _new_block(stats: Mapping, report: OriginReport) -> list[str]:
    total = stats.get("prefiltered", 0)
    if not total:
        return []
    repeats = stats.get("new_repeats", 0)
    head = [f"🆕 The {total:,} new jobs"]
    if repeats:
        head.append(f"• {repeats:,} {'repeat' if repeats == 1 else 'repeats'} "
                    "(same title and company as a job already seen)")
    return ["", *head, *_outcome_lines(report, "wait for the next runs")]


def _earlier_block(stats: Mapping, report: OriginReport) -> list[str]:
    total = stats.get("earlier_found", 0)
    if not total:
        return []
    gone = [part for part in (f"{stats.get('earlier_repeats', 0):,} repeats" if stats.get("earlier_repeats") else "",
                              f"{report.expired:,} older than {settings.unscored_max_age_days} days"
                              if report.expired else "") if part]
    lines = ["", f"⏮️ {_plural(total, 'job', 'jobs')} left unscored by earlier runs"]
    if gone:
        lines.append(f"• {' · '.join(gone)}, dropped")
    return lines + _outcome_lines(report, "still wait")


def _results_block(report: ScoreReport, counts: NotifyCounts) -> list[str]:
    threshold = settings.score_threshold
    lines = ["", f"🤖 Scored by AI: {report.scored:,} ({report.new.scored:,} new + {report.earlier.scored:,} "
                 f"earlier; at most {settings.gemini_max_per_run} a run)",
             f"✅ {_plural(counts.matched, 'match', 'matches')} (score ≥ {threshold})"]
    if counts.sent:
        lines.append(f"   → {counts.sent:,} sent below")
    if counts.unclear_wait:
        lines.append(f"   → {counts.unclear_wait:,} wait: abroad, no visa mentioned")
    if counts.quota_wait:
        lines.append(f"   → {counts.quota_wait:,} wait: at most {settings.notify_per_country} per country a run")
    close = (f" ({counts.close_sent:,} close {'one' if counts.close_sent == 1 else 'ones'} sent below)"
             if counts.close_sent else "")
    return lines + [f"❌ {counts.below:,} below {threshold}{close}"]


def summary_text(stats: Mapping, report: ScoreReport | None = None, counts: NotifyCounts | None = None) -> str:
    """The run's summary; without a report (nothing to score, or no scoring key) it stops after Found."""
    lines = ["📊 RUN SUMMARY", "", *_found_block(stats)]
    if report is None:
        return "\n".join([*lines, "", "No AI scoring this run."])
    lines += _new_block(stats, report.new) + _earlier_block(stats, report.earlier)
    return "\n".join(lines + _results_block(report, counts or NotifyCounts()))


def matches_header(sent: int, now: int, *, unclear_waiting: int, held_back: int) -> str:
    """Heading of the match messages: where the sent ones come from, and what still waits and why."""
    lines = [f"✅ MATCHING JOBS: {sent:,} sent"]
    if sent > now:
        lines += [f"• {now:,} found this run", f"• {sent - now:,} waited from earlier runs"]
    waits = []
    if unclear_waiting:
        waits.append(f"⏳ {unclear_waiting:,} more {'match waits' if unclear_waiting == 1 else 'matches wait'}: "
                     f"abroad, no visa mentioned.\nEach day the best {settings.notify_unclear_per_country_day} "
                     f"per country are sent; one not sent within {settings.notify_carry_over_days} days is dropped.")
    if held_back:
        waits.append(f"⏳ {held_back:,} more wait: at most {settings.notify_per_country} per country a run.")
    return "\n".join(lines) + "".join(f"\n\n{wait}" for wait in waits)


def below_header(close: int, total: int) -> str:
    """Heading of the close ones below the threshold that are sent."""
    threshold = settings.score_threshold
    rest = total - close
    tail = f"; the other {rest:,} are not sent." if rest else "."
    return (f"❌ BELOW {threshold}: {close:,} close {'one' if close == 1 else 'ones'} of {total:,}\n"
            f"Score {settings.rejected_notify_min_score}-{threshold - 1} and a job you can take{tail}")
