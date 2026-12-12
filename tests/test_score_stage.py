from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from src import score_stage as stage
from src.db.models import Job
from src.matcher.gemini import ScoringUnavailable
from src.matcher.profile import Profile
from src.scraper.linkedin_detail import DetailResult

PROFILE = Profile(deal_breakers=["security clearance"])


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def _job(title: str, location: str, age_days: float = 0, source: str = "linkedin", description: str = "d") -> Job:
    found = (datetime.now(timezone.utc) - timedelta(days=age_days)).replace(tzinfo=None)
    return Job(title=title, company="c", location=location, source=source, description=description,
               url=f"https://www.linkedin.com/jobs/view/{abs(hash(title + location))}", created_at=found)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 2)
    monkeypatch.setattr(stage.settings, "scoring_overshoot", 0.0)
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 2)
    monkeypatch.setattr(stage.settings, "scoring_source_share", 1.0)
    monkeypatch.setattr(stage.settings, "unscored_max_age_days", 7)
    monkeypatch.setattr(stage.settings, "scoring_per_country", 0)
    monkeypatch.setattr(stage.settings, "matches_per_country_day", 0)
    monkeypatch.setattr(stage.settings, "score_threshold", 60)
    monkeypatch.setattr(stage.settings, "scoring_time_budget_s", 3600)
    monkeypatch.setattr(stage.settings, "uk_sponsor_register", False)
    monkeypatch.setattr(stage, "send_alert", lambda *a, **k: None)


def _result(score: int) -> dict:
    return {"score": score, "reasons": ["r"], "missing_skills": [], "rejection_reason": "", "eligibility": "relocation_visa"}


def _pages(monkeypatch, pages: dict[str, DetailResult]) -> list[str]:
    read: list[str] = []

    def fake_fetch(client, url, title, **kw) -> DetailResult:
        read.append(title)
        return pages[title]

    monkeypatch.setattr(stage, "fetch_detail", fake_fetch)
    return read


def test_best_jobs_are_scored_and_saved(monkeypatch) -> None:
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(70 if "AI" in kw["title"] else 50))
    stale = _job("AI Engineer", "Berlin, Germany", age_days=10)
    retry = _job("Veri Mühendisi", "Istanbul", age_days=1)
    new = [_job("AI Engineer", "Berlin, Germany"), _job("Data Engineer", "Austin, TX"), _job("AI Engineer", "Ankara")]
    session = FakeSession()

    scored = stage.score_stage(session, PROFILE, retries=[stale, retry], candidates=new).scored

    assert scored == 2
    assert stale.match_score == -1.0 and stale.notified           # too old: dropped, not scored late
    assert new[0].match_score == 70 and new[1].match_score == 50   # abroad AI / data engineer first
    assert new[0].eligibility == "relocation_visa"
    assert retry.match_score is None and new[2].match_score is None   # deferred to the next run


def test_unavailable_models_stop_scoring_and_alert(monkeypatch) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(stage, "send_alert", lambda text, **k: alerts.append(text))
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 1)

    def unavailable(**kw):
        raise ScoringUnavailable("quota used")

    monkeypatch.setattr(stage, "score_job", unavailable)
    jobs = [_job("AI Engineer", "Berlin, Germany"), _job("Data Engineer", "Berlin, Germany")]
    assert stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=jobs).scored == 0
    assert all(j.match_score is None for j in jobs)
    assert len(alerts) == 1 and "2 jobs stay unscored" in alerts[0]


def test_linkedin_page_is_read_only_for_picked_jobs(monkeypatch) -> None:
    descriptions: list[str] = []

    def score(**kw) -> dict:
        descriptions.append(kw["description"])
        return _result(80)

    monkeypatch.setattr(stage, "score_job", score)
    read = _pages(monkeypatch, {"AI Engineer": DetailResult("ok", "Python and LLMs", "Remote"),
                                "Data Engineer": DetailResult("ok", "Spark", "")})
    picked = [_job("AI Engineer", "Berlin, Germany", description=""), _job("Data Engineer", "Paris, France", description="")]
    later = _job("Veri Mühendisi", "Istanbul", description="")                   # ranks third: cap is 2

    assert stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[*picked, later]).scored == 2
    assert sorted(read) == ["AI Engineer", "Data Engineer"]                     # the third page is not read
    assert picked[0].description == "Python and LLMs" and picked[0].work_type == "Remote"
    assert sorted(descriptions) == ["Python and LLMs", "Spark"]
    assert later.description == "" and later.match_score is None


def test_description_deal_breaker_frees_the_slot_for_the_next_job(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "scoring_overshoot", 0.5)            # picks 3 for a cap of 2
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 1)
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(75))
    _pages(monkeypatch, {"AI Engineer": DetailResult("ok", "US security clearance required", ""),
                         "Data Engineer": DetailResult("ok", "Spark", ""),
                         "Senior AI Engineer": DetailResult("ok", "PyTorch", "")})
    jobs = [_job("AI Engineer", "Berlin, Germany", description=""), _job("Data Engineer", "Berlin, Germany", description=""),
            _job("Senior AI Engineer", "Berlin, Germany", age_days=1, description="")]   # ranks third

    assert stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=jobs).scored == 2
    assert jobs[0].passed_prefilter is False and jobs[0].match_score is None
    assert jobs[1].match_score == 75 and jobs[2].match_score == 75


def test_closed_and_unreadable_pages(monkeypatch) -> None:
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(75))
    _pages(monkeypatch, {"AI Engineer": DetailResult("closed", reason="HTTP 404"),
                         "Data Engineer": DetailResult("failed", reason="HTTP 429")})
    closed = _job("AI Engineer", "Berlin, Germany", description="")
    unreadable = _job("Data Engineer", "Berlin, Germany", description="")
    unreadable.passed_prefilter = True

    report = stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[closed, unreadable])
    assert report.scored == 0
    assert closed.passed_prefilter is False and "closed" in closed.rejection_reason
    assert unreadable.passed_prefilter is True and unreadable.match_score is None   # tried again next run
    assert report.new.dropped == 1 and report.new.unreadable == 1


def test_alert_when_no_linkedin_page_can_be_read(monkeypatch) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(stage, "send_alert", lambda text, **k: alerts.append(text))
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 20)
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(75))
    monkeypatch.setattr(stage, "fetch_detail", lambda *a, **k: DetailResult("failed", reason="HTTP 429"))
    jobs = [_job(f"Data Engineer {i}", "Berlin, Germany", description="") for i in range(12)]

    stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=jobs)
    assert len(alerts) == 1 and "No LinkedIn job page could be read" in alerts[0]


def test_other_sources_are_never_fetched(monkeypatch) -> None:
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(75))
    read = _pages(monkeypatch, {})
    job = _job("AI Engineer", "Remote", source="himalayas", description="")
    assert stage.needs_description(job) is False
    assert stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[job]).scored == 1
    assert read == []


def test_the_scorer_is_told_where_the_job_came_from(monkeypatch) -> None:
    sources: list[str] = []
    monkeypatch.setattr(stage, "score_job", lambda **kw: sources.append(kw["source"]) or _result(80))
    job = _job("Data Engineer", "Remote", source="himalayas", description="Python and Spark.")

    assert stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[job]).scored == 1
    assert sources == ["himalayas"]


def test_hard_requirement_filters_before_scoring_and_keeps_the_reason(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 3)
    calls: list[str] = []
    monkeypatch.setattr(stage, "score_job", lambda **kw: calls.append(kw["title"]) or _result(80))
    german = _job("Data Engineer", "Berlin, Germany", source="arbeitnow",
                  description="Python and Spark. Fluent German (C1) is required.")
    us_only = _job("AI Engineer", "Austin, TX", source="greenhouse", description="Python. US citizens only.")
    fine = _job("Senior Data Engineer", "Amsterdam", source="greenhouse", description="Spark. Visa sponsorship available.")

    assert stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[german, us_only, fine]).scored == 1
    assert calls == ["Senior Data Engineer"]
    assert german.passed_prefilter is False and german.rejection_reason == "Filtered: requires German"
    assert us_only.passed_prefilter is False and "only" in us_only.rejection_reason


def test_each_country_gets_at_most_its_share_of_scoring_calls(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 10)
    monkeypatch.setattr(stage.settings, "scoring_per_country", 2)
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(70))
    us = [_job(f"AI Engineer {i}", "Austin, TX", age_days=i) for i in range(5)]
    germany = _job("AI Engineer DE", "Berlin, Germany")
    greece = _job("AI Engineer GR", "Athens, Greece")

    report = stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[*us, germany, greece])
    scored = report.scored

    assert scored == 3
    assert [j.match_score for j in us] == [70, 70, None, None, None]   # the rest wait for the next run
    assert germany.match_score == 70 and greece.match_score is None    # not a target: never scored
    assert report.new.capped == (("us", 3),) and report.new.off_target == 1 and report.new.waiting == 4


def test_a_country_stops_once_its_day_has_its_matches(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 20)
    monkeypatch.setattr(stage.settings, "scoring_per_country", 10)
    monkeypatch.setattr(stage.settings, "matches_per_country_day", 2)
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 1)
    monkeypatch.setattr(stage, "recent_matches", lambda session, now: Counter({"germany": 2}))
    scores = {"AI Engineer 1": 70, "AI Engineer 2": 30, "AI Engineer 3": 75}
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(scores.get(kw["title"], 90)))
    us = [_job(f"AI Engineer {i}", "Austin, TX", age_days=i) for i in range(1, 5)]
    germany = _job("AI Engineer DE", "Berlin, Germany")

    stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[*us, germany])

    assert [j.match_score for j in us] == [70, 30, 75, None]       # two matches: the US is done today
    assert germany.match_score is None                             # Germany had its two already
    assert us[0].scored_at is not None and us[3].scored_at is None


def test_pages_are_read_first_and_a_visa_offer_is_scored_first(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 20)
    monkeypatch.setattr(stage.settings, "scoring_per_country", 10)
    monkeypatch.setattr(stage.settings, "matches_per_country_day", 1)
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 1)
    monkeypatch.setattr(stage, "recent_matches", lambda session, now: Counter())
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(80))
    newer = _job("AI Engineer A", "Berlin, Germany", description="")
    older = _job("AI Engineer B", "Berlin, Germany", age_days=2, description="")
    read = _pages(monkeypatch, {"AI Engineer A": DetailResult("ok", "Great team.", ""),
                                "AI Engineer B": DetailResult("ok", "We sponsor visas and help with relocation.", "")})

    stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[newer, older])

    assert sorted(read) == ["AI Engineer A", "AI Engineer B"]
    assert older.match_score == 80 and newer.match_score is None   # the visa offer went first


def test_a_uk_job_at_a_licensed_sponsor_is_scored_first(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 20)
    monkeypatch.setattr(stage.settings, "scoring_per_country", 10)
    monkeypatch.setattr(stage.settings, "matches_per_country_day", 1)
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 1)
    monkeypatch.setattr(stage.settings, "uk_sponsor_register", True)
    monkeypatch.setattr(stage, "recent_matches", lambda session, now: Counter())
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(80))
    loads: list[int] = []
    monkeypatch.setattr(stage, "load_sponsors", lambda client: loads.append(1) or frozenset({"acme analytics"}))
    newer = _job("AI Engineer A", "London, United Kingdom")
    sponsor = _job("AI Engineer B", "London, United Kingdom", age_days=2)
    sponsor.company = "Acme Analytics Ltd"

    stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[newer, sponsor])

    assert sponsor.match_score == 80 and newer.match_score is None
    assert loads == [1]


def test_the_sponsor_register_is_read_only_when_a_uk_job_waits(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "uk_sponsor_register", True)
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(80))
    monkeypatch.setattr(stage, "load_sponsors", lambda client: pytest.fail("no UK job in the queue"))
    stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=[_job("AI Engineer", "Berlin, Germany")])


def test_a_match_without_a_visa_offer_does_not_fill_the_countrys_day(monkeypatch) -> None:
    monkeypatch.setattr(stage.settings, "gemini_max_per_run", 20)
    monkeypatch.setattr(stage.settings, "scoring_per_country", 10)
    monkeypatch.setattr(stage.settings, "matches_per_country_day", 1)
    monkeypatch.setattr(stage.settings, "scoring_concurrency", 1)
    monkeypatch.setattr(stage, "recent_matches", lambda session, now: Counter())
    answers = {"AI Engineer 1": "relocation_unclear", "AI Engineer 2": "relocation_visa"}
    monkeypatch.setattr(stage, "score_job", lambda **kw: {**_result(90), "eligibility": answers.get(kw["title"], "relocation_visa")})
    us = [_job(f"AI Engineer {i}", "Austin, TX", age_days=i) for i in range(1, 4)]

    stage.score_stage(FakeSession(), PROFILE, retries=[], candidates=us)

    assert [j.match_score for j in us] == [90, 90, None]     # the unclear match did not end the day


def test_the_report_tells_new_jobs_from_earlier_ones(monkeypatch) -> None:
    monkeypatch.setattr(stage, "score_job", lambda **kw: _result(70))
    stale = _job("AI Engineer", "Berlin, Germany", age_days=10)
    retry = _job("Veri Mühendisi", "Istanbul", age_days=1)
    new = [_job("AI Engineer", "Berlin, Germany"), _job("Data Engineer", "Austin, TX"), _job("AI Engineer", "Ankara")]

    report = stage.score_stage(FakeSession(), PROFILE, retries=[stale, retry], candidates=new)

    assert report.new.scored == 2 and report.new.not_reached == 1          # the run's limit (2) came first
    assert report.earlier.expired == 1 and report.earlier.not_reached == 1
