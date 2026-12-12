import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src import main
from src.db.models import Base, Job
from src.matcher.profile import Profile
from src.score_report import OriginReport, ScoreReport


def _job(title: str, location: str, *, days: float = 0, score: float | None = None, eligibility: str | None = None) -> Job:
    found = (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None)
    return Job(job_id=f"arbeitnow:{title}", title=title, company=f"{title} co", location=location,
               url=f"https://example.com/{title.replace(' ', '-')}", source="arbeitnow", passed_prefilter=True,
               match_score=score, created_at=found, eligibility=eligibility)


@pytest.fixture
def session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    monkeypatch.setattr(main, "get_session", lambda: s)
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(main, "load_profile", lambda: Profile())
    monkeypatch.setattr(main.settings, "gemini_api_key", "test")
    monkeypatch.setattr(main.settings, "score_threshold", 60)
    monkeypatch.setattr(main.settings, "notify_per_country", 2)
    monkeypatch.setattr(main.settings, "notify_carry_over_days", 2)
    monkeypatch.setattr(main.settings, "notify_unclear_per_country_day", 0)
    yield s
    s.close()


def test_a_run_sends_at_most_its_quota_per_country_and_held_matches_come_back(session, monkeypatch) -> None:
    held = _job("Held DE 88", "Berlin, Germany", days=1, score=88)   # scored by a run that was cancelled
    session.add(held)
    session.commit()
    found = [_job(f"US {s}", "Austin, TX") for s in (91, 81, 71, 66)] + [_job("DE 75", "Berlin, Germany")]

    async def collect(session_, profile, sources):
        session_.add_all(found)
        session_.commit()
        return found, {}

    def score(session_, profile, retries, candidates):
        for job in candidates:
            job.match_score = float(job.title.split()[-1])
        session_.commit()
        return ScoreReport(new=OriginReport(scored=len(candidates)))

    sent: list[str] = []
    alerts: list[str] = []
    monkeypatch.setattr(main, "collect_from_sources", collect)
    monkeypatch.setattr(main, "score_stage", score)
    monkeypatch.setattr(main, "send_job_notification", lambda **kw: sent.append(kw["title"]) or True)
    monkeypatch.setattr(main, "send_rejected_notification", lambda **kw: True)
    monkeypatch.setattr(main, "send_alert", lambda text, **kw: alerts.append(text) or True)

    asyncio.run(main.run())

    assert sorted(sent) == ["DE 75", "Held DE 88", "US 81", "US 91"]
    assert held.notified and not found[2].notified and not found[3].notified   # US 71 / 66 wait
    assert any("2 more wait" in text for text in alerts)


def test_matches_without_a_visa_word_go_out_a_few_per_country_a_day(session, monkeypatch) -> None:
    monkeypatch.setattr(main.settings, "notify_per_country", 0)
    monkeypatch.setattr(main.settings, "notify_unclear_per_country_day", 1)
    unclear = "relocation_unclear"
    found = [_job("US u91", "Austin, TX", eligibility=unclear), _job("US u81", "Austin, TX", eligibility=unclear),
             _job("US visa 71", "Austin, TX", eligibility="relocation_visa")]

    async def collect(session_, profile, sources):
        session_.add_all(found)
        session_.commit()
        return found, {}

    def score(session_, profile, retries, candidates):
        for job in candidates:
            job.match_score = float(job.title.split()[-1][-2:])
        session_.commit()
        return ScoreReport(new=OriginReport(scored=len(candidates)))

    sent: list[str] = []
    alerts: list[str] = []
    monkeypatch.setattr(main, "collect_from_sources", collect)
    monkeypatch.setattr(main, "score_stage", score)
    monkeypatch.setattr(main, "send_job_notification", lambda **kw: sent.append(kw["title"]) or True)
    monkeypatch.setattr(main, "send_rejected_notification", lambda **kw: True)
    monkeypatch.setattr(main, "send_alert", lambda text, **kw: alerts.append(text) or True)

    asyncio.run(main.run())

    assert sorted(sent) == ["US u91", "US visa 71"]
    assert found[0].notified_at is not None and not found[1].notified
    assert any("1 more" in text and "no visa mentioned" in text for text in alerts)


def _run_with(monkeypatch, found: list[Job], scores_retries: list[Job] | None = None) -> tuple[list[str], list[str]]:
    async def collect(session_, profile, sources):
        session_.add_all(found)
        session_.commit()
        return found, {}

    def score(session_, profile, retries, candidates):
        if scores_retries is not None:
            scores_retries.extend(retries)
        jobs = [j for j in retries + candidates if j.match_score is None]
        for job in jobs:
            job.match_score = float(job.title.split()[-1][-2:])
        session_.commit()
        return ScoreReport(new=OriginReport(scored=len(jobs)))

    sent: list[str] = []
    alerts: list[str] = []
    monkeypatch.setattr(main, "collect_from_sources", collect)
    monkeypatch.setattr(main, "score_stage", score)
    monkeypatch.setattr(main, "send_job_notification", lambda **kw: sent.append(kw["title"]) or True)
    monkeypatch.setattr(main, "send_rejected_notification", lambda **kw: True)
    monkeypatch.setattr(main, "send_alert", lambda text, **kw: alerts.append(text) or True)
    asyncio.run(main.run())
    return sent, alerts


def test_a_job_hidden_as_a_duplicate_is_never_scored_later(session, monkeypatch) -> None:
    # Run 48882258611 (2026-12-11) scored 11 such jobs: 181 scored, 67 matched + 103 eliminated.
    hidden = _job("Repost 75", "Berlin, Germany", days=0.5)
    hidden.notified = True                                        # a same-run duplicate of an earlier run
    leftover = _job("Leftover 70", "Berlin, Germany", days=0.5)     # an earlier run's unscored job
    session.add_all([hidden, leftover])
    session.commit()
    retried: list[Job] = []
    monkeypatch.setattr(main, "drop_other_roles", lambda session_, jobs, profile: jobs)   # any title is wanted

    _run_with(monkeypatch, [], scores_retries=retried)

    assert retried == [leftover] and hidden.match_score is None


def test_the_summary_adds_up_and_says_how_many_matches_wait(session, monkeypatch) -> None:
    monkeypatch.setattr(main.settings, "notify_per_country", 0)
    monkeypatch.setattr(main.settings, "notify_unclear_per_country_day", 1)
    earlier = _job("Earlier 88", "Berlin, Germany", days=1, score=88, eligibility="relocation_visa")
    session.add(earlier)
    session.commit()
    unclear = "relocation_unclear"
    found = [_job("US u91", "Austin, TX", eligibility=unclear), _job("US u81", "Austin, TX", eligibility=unclear),
             _job("US visa 71", "Austin, TX", eligibility="relocation_visa"), _job("US low 40", "Austin, TX")]

    sent, alerts = _run_with(monkeypatch, found)

    summary = next(text for text in alerts if "RUN SUMMARY" in text)
    assert "🤖 Scored by AI: 4 (4 new + 0 earlier" in summary and "❌ 1 below 60" in summary
    assert "✅ 3 matches (score ≥ 60)\n   → 2 sent below\n   → 1 wait: abroad, no visa mentioned" in summary
    header = next(text for text in alerts if "MATCHING JOBS" in text)
    assert header.startswith("✅ MATCHING JOBS: 3 sent\n• 2 found this run\n• 1 waited from earlier runs")
    assert sorted(sent) == ["Earlier 88", "US u91", "US visa 71"]
