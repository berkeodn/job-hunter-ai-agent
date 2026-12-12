"""The run's Telegram summary and match headers, as approved on 2026-12-12 (numbers of run 48882258611)."""

import pytest

from src import run_summary as rs
from src.run_summary import NotifyCounts
from src.score_report import OriginReport, ScoreReport

STATS = {
    "scraped": 2909, "linkedin_new": 1015, "new": 1028, "prefiltered": 280, "new_repeats": 23,
    "earlier_found": 688, "earlier_repeats": 67,
    "sources": {
        "himalayas": {"fetched": 303, "new": 0}, "arbeitnow": {"fetched": 1707, "new": 9},
        "weworkremotely": {"fetched": 1095, "new": 1}, "jobicy": {"fetched": 914, "new": 0},
        "hn": {"fetched": 219, "new": 0}, "remoteok": {"fetched": 100, "new": 0},
        "indeed": {"fetched": 171, "new": 3}, "workingnomads": {"fetched": 138, "new": 0},
        "jobspresso": {"fetched": 60, "new": 0},
    },
}
REPORT = ScoreReport(
    new=OriginReport(scored=153, dropped=65, unreadable=7, capped=(("us", 32),)),
    earlier=OriginReport(scored=28, dropped=13, unreadable=6, capped=(("us", 560),), off_target=12, expired=2),
)
COUNTS = NotifyCounts(matched=67, sent=19, unclear_wait=48, below=103, close_sent=8)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    for name, value in {"score_threshold": 60, "rejected_notify_min_score": 40, "gemini_max_per_run": 200,
                        "scoring_per_country": 100, "matches_per_country_day": 20, "scoring_time_budget_s": 4500,
                        "unscored_max_age_days": 7, "notify_unclear_per_country_day": 5,
                        "notify_carry_over_days": 2, "notify_per_country": 0}.items():
        monkeypatch.setattr(rs.settings, name, value)


def test_the_summary_accounts_for_every_job() -> None:
    assert rs.summary_text(STATS, REPORT, COUNTS) == """📊 RUN SUMMARY

🔎 Found
• LinkedIn: 2,909 postings, 1,015 new
• Other boards: 4,707 postings, 13 new that fit your searches
  arbeitnow 9/1,707 · indeed 3/171 · weworkremotely 1/1,095
  nothing new: himalayas, jobicy, hn, remoteok, workingnomads, jobspresso
→ 280 new jobs left after the title filter

🆕 The 280 new jobs
• 23 repeats (same title and company as a job already seen)
• 65 dropped on reading the posting (language, work permit or closed)
• 153 scored by AI
• 39 wait for the next runs: 32 in the US (at most 100 a country a run), 7 whose LinkedIn page did not open (tried again)

⏮️ 688 jobs left unscored by earlier runs
• 67 repeats · 2 older than 7 days, dropped
• 13 dropped on reading the posting (language, work permit or closed)
• 28 scored by AI
• 578 still wait: 560 in the US (at most 100 a country a run), 6 whose LinkedIn page did not open (tried again), \
12 outside the target countries (dropped after 7 days)

🤖 Scored by AI: 181 (153 new + 28 earlier; at most 200 a run)
✅ 67 matches (score ≥ 60)
   → 19 sent below
   → 48 wait: abroad, no visa mentioned
❌ 103 below 60 (8 close ones sent below)"""


def test_the_blocks_add_up() -> None:
    new, earlier = REPORT.new, REPORT.earlier
    assert STATS["new_repeats"] + new.dropped + new.scored + new.waiting == STATS["prefiltered"]
    assert STATS["earlier_repeats"] + earlier.expired + earlier.dropped + earlier.scored + earlier.waiting == 688
    assert COUNTS.matched + COUNTS.below == REPORT.scored - 11          # 11: the repeats fixed in d6bb2f4


def test_other_wait_reasons_and_failed_boards_are_named() -> None:
    stats = {**STATS, "earlier_found": 0, "earlier_repeats": 0,
             "sources": {"jobicy": {"fetched": 0, "new": 0, "error": "HTTP 503 from the API"}}}
    report = ScoreReport(new=OriginReport(scored=1, day_full=2, not_reached=3))
    text = rs.summary_text(stats, report, NotifyCounts(matched=1, sent=1))

    assert "⚠️ jobicy failed: HTTP 503 from the API" in text
    assert "2 in countries that have their 20 matches today" in text
    assert "3 not reached (200 jobs or 75 minutes a run)" in text
    assert "✅ 1 match (score ≥ 60)" in text and "❌ 0 below 60" in text
    assert "⏮️" not in text                                     # no earlier jobs: no block


def test_a_run_with_nothing_to_score() -> None:
    text = rs.summary_text({"scraped": 40, "linkedin_new": 0, "new": 0, "prefiltered": 0, "sources": {}})
    assert "• LinkedIn: 40 postings, 0 new" in text and "No AI scoring this run." in text
    assert "🆕" not in text and "Other boards" not in text


def test_the_matches_header_says_where_they_come_from_and_what_waits() -> None:
    assert rs.matches_header(32, 19, unclear_waiting=234, held_back=0) == """✅ MATCHING JOBS: 32 sent
• 19 found this run
• 13 waited from earlier runs

⏳ 234 more matches wait: abroad, no visa mentioned.
Each day the best 5 per country are sent; one not sent within 2 days is dropped."""
    assert rs.matches_header(3, 3, unclear_waiting=0, held_back=0) == "✅ MATCHING JOBS: 3 sent"


def test_the_below_header() -> None:
    assert rs.below_header(8, 103) == ("❌ BELOW 60: 8 close ones of 103\n"
                                       "Score 40-59 and a job you can take; the other 95 are not sent.")
