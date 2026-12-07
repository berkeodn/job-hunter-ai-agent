from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.models import Base, Job
from src.notify_quota import cap_unclear, carried_over, per_country_quota, unclear_sent

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def _job(title: str, location: str, score: float, *, days: float = 0, notified: bool = False,
         company: str = "c", status: str | None = None, eligibility: str | None = None) -> Job:
    return Job(job_id=f"linkedin:{title}:{location}:{score}", title=title, company=company, location=location,
               url=f"https://example.com/{title}", match_score=score, notified=notified, passed_prefilter=True,
               apply_status=status or "not_applied", eligibility=eligibility,
               created_at=(NOW - timedelta(days=days)).replace(tzinfo=None))


def _titles(jobs: list[Job]) -> list[str]:
    return [j.title for j in jobs]


def test_matches_go_first_and_eliminated_fill_what_is_left_of_each_country() -> None:
    matches = [_job("US 65", "Austin, TX", 65), _job("US 90", "Austin, TX", 90), _job("US 80", "Austin, TX", 80),
               _job("US 70", "Austin, TX", 70), _job("DE 75", "Berlin, Germany", 75)]
    eliminated = [_job("US 55", "Austin, TX", 55), _job("DE 45", "Berlin, Germany", 45),
                  _job("DE 50", "Berlin, Germany", 50), _job("TR 50", "Istanbul", 50)]
    sent, shown = per_country_quota(matches, eliminated, 3)
    assert _titles(sent) == ["US 90", "US 80", "DE 75", "US 70"]   # best score first
    assert _titles(shown) == ["DE 50", "TR 50", "DE 45"]          # the US is full


def test_zero_means_no_country_limit() -> None:
    matches = [_job(f"US {s}", "Austin, TX", s) for s in (61, 62, 63, 64)]
    sent, shown = per_country_quota(matches, [], 0)
    assert len(sent) == 4 and shown == []


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_matches_held_back_lately_come_back(session) -> None:
    held = _job("Held", "Austin, TX", 80, days=1)
    session.add_all([
        held,
        _job("Sent already", "Austin, TX", 85, notified=True),
        _job("Too old", "Austin, TX", 85, days=3),
        _job("Below threshold", "Austin, TX", 55),
        _job("Pressed", "Austin, TX", 85, status="approved"),
        _job("This run", "Austin, TX", 85),
        _job("Dup of sent", "Berlin, Germany", 80, days=1, company="Sent co"),
        _job("Dup of sent", "Berlin, Germany", 90, notified=True, company="Sent co"),
    ])
    session.commit()
    this_run = session.query(Job).filter(Job.title == "This run").all()
    found = carried_over(session, now=NOW, days=2, threshold=60, exclude=this_run)
    assert _titles(found) == ["Held"]


def test_unclear_matches_are_capped_per_country_a_day() -> None:
    unclear = "relocation_unclear"
    jobs = [_job("US u80", "Austin, TX", 80, eligibility=unclear), _job("US u90", "Austin, TX", 90, eligibility=unclear),
            _job("US u85", "Austin, TX", 85, eligibility=unclear), _job("US visa", "Austin, TX", 70, eligibility="relocation_visa"),
            _job("DE u75", "Berlin, Germany", 75, eligibility=unclear), _job("US old", "Austin, TX", 65)]
    sent, held = cap_unclear(jobs, already=Counter({"us": 1}), per_country=2)
    assert _titles(sent) == ["US u90", "US visa", "DE u75", "US old"]     # one US slot was used today
    assert _titles(held) == ["US u85", "US u80"]
    assert cap_unclear(jobs, already=Counter(), per_country=0) == (jobs, [])


def test_remote_matches_without_turkey_share_the_unclear_cap() -> None:
    jobs = [_job("US remote ?", "Austin, TX", 90, eligibility="remote_unclear"),
            _job("US visa ?", "Austin, TX", 80, eligibility="relocation_unclear"),
            _job("US remote ok", "Austin, TX", 70, eligibility="remote_ok")]
    sent, held = cap_unclear(jobs, already=Counter(), per_country=1)
    assert _titles(sent) == ["US remote ?", "US remote ok"]
    assert _titles(held) == ["US visa ?"]


def test_unclear_sent_counts_the_last_24_hours(session) -> None:
    def sent(title: str, location: str, hours_ago: float, eligibility: str = "relocation_unclear") -> Job:
        job = _job(title, location, 80, notified=True, eligibility=eligibility)
        job.notified_at = (NOW - timedelta(hours=hours_ago)).replace(tzinfo=None)
        return job

    session.add_all([sent("a", "Austin, TX", 2), sent("b", "Austin, TX", 30), sent("c", "Berlin, Germany", 1),
                     sent("d", "Berlin, Germany", 1, "relocation_visa"), _job("e", "Austin, TX", 80, eligibility="relocation_unclear"),
                     sent("f", "London, UK", 3, "remote_unclear")])
    session.commit()
    assert unclear_sent(session, now=NOW, threshold=60) == Counter({"us": 1, "germany": 1, "uk": 1})
