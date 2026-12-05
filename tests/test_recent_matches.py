from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src import score_stage as stage
from src.db.models import Base, Job

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(stage.settings, "score_threshold", 60)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _scored(title: str, location: str, score: float, hours_ago: float, eligibility: str = "relocation_visa") -> Job:
    return Job(job_id=title, title=title, company="c", location=location, url=f"https://example.com/{title}",
               match_score=score, eligibility=eligibility,
               scored_at=(NOW - timedelta(hours=hours_ago)).replace(tzinfo=None))


def test_recent_matches_count_only_jobs_the_owner_can_take(session) -> None:
    session.add_all([_scored("visa", "Berlin, Germany", 80, 1), _scored("unclear", "Berlin, Germany", 90, 1, "relocation_unclear"),
                     _scored("unknown", "Berlin, Germany", 90, 1, ""), _scored("remote", "Remote", 70, 1, "remote_ok"),
                     _scored("tr", "Istanbul, Türkiye", 70, 1, "turkey")])
    session.commit()
    assert stage.recent_matches(session, NOW) == Counter({"germany": 1, "remote": 1, "turkey": 1})


def test_recent_matches_count_the_last_24_hours_per_country(session) -> None:
    session.add_all([_scored("us-match", "Austin, TX", 70, 1), _scored("us-low", "Austin, TX", 50, 1),
                     _scored("uk-old", "London, UK", 80, 30), _scored("de-match", "Berlin, Germany", 65, 2)])
    session.commit()
    assert stage.recent_matches(session, NOW) == Counter({"us": 1, "germany": 1})


def test_save_score_records_when_the_job_was_scored() -> None:
    class Session:
        def commit(self) -> None:
            pass

    job = Job(title="t", company="c", location="x", url="u")
    stage.save_score(Session(), job, {"score": 70, "reasons": [], "missing_skills": []})
    assert job.scored_at is not None
