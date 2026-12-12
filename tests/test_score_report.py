"""The score stage says what became of every job it was given (run summary, 2026-12-12)."""

from src.db.models import Job
from src.score_report import OriginReport, ScoreReport, origin_report


def _job(location: str, *, score: float | None = None, dropped: bool = False, url: str = "") -> Job:
    return Job(title="Data Engineer", company="c", location=location, url=url or f"https://x/{location}",
               match_score=score, passed_prefilter=False if dropped else True)


def test_each_job_is_scored_dropped_or_waits_for_one_reason() -> None:
    jobs = [
        _job("Berlin, Germany", score=70), _job("Austin, TX", score=40),
        _job("Paris, France", dropped=True),
        _job("Dublin, Ireland", url="https://linkedin/1"),          # its page did not open
        _job("Austin, TX"), _job("New York, NY"),                    # the US reached its cap
        _job("Doha, Qatar"),                                         # Qatar has its matches today
        _job("Athens, Greece"),                                      # not a target country
        _job("Lisbon, Portugal"),                                    # the run's limit came first
    ]

    report = origin_report(jobs, unreadable_urls=frozenset({"https://linkedin/1"}), capped=frozenset({"us"}),
                           full=frozenset({"qatar"}))

    assert report == OriginReport(scored=2, dropped=1, unreadable=1, capped=(("us", 2),), day_full=1,
                                  off_target=1, not_reached=1)
    assert report.waiting == 6


def test_an_unreadable_page_is_the_reason_even_in_a_capped_country() -> None:
    report = origin_report([_job("Austin, TX", url="u")], unreadable_urls=frozenset({"u"}), capped=frozenset({"us"}))
    assert report.unreadable == 1 and report.capped == ()


def test_the_run_report_adds_both_origins() -> None:
    report = ScoreReport(new=OriginReport(scored=153), earlier=OriginReport(scored=28))
    assert report.scored == 181
