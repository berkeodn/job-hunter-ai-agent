from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.applicant.runner import prepare_pending_apply_jobs
from src.db.models import Base, Job


@pytest.fixture(autouse=True)
def alerts(monkeypatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr("src.applicant.runner.send_alert", lambda text, buttons=None: sent.append(text))
    return sent


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _job(job_id: str, url: str, age_days: int, status: str = "approved",
         pressed_hours_ago: float | None = 1) -> Job:
    now = datetime.now(timezone.utc)
    return Job(
        job_id=job_id,
        title="T",
        company="C",
        url=url,
        apply_status=status,
        created_at=now - timedelta(days=age_days),
        approved_at=None if pressed_hours_ago is None else now - timedelta(hours=pressed_hours_ago),
    )


def test_old_approvals_are_expired_not_applied(session) -> None:
    fresh = _job("1", "https://example.com/a", age_days=2)
    stale = _job("2", "https://example.com/b", age_days=90)
    session.add_all([fresh, stale])
    session.commit()

    still = prepare_pending_apply_jobs(session, [fresh, stale], max_age_days=30)

    assert [j.job_id for j in still] == ["1"]
    assert stale.apply_status == "expired"


def test_zero_max_age_disables_expiry(session) -> None:
    stale = _job("2", "https://example.com/b", age_days=90)
    session.add(stale)
    session.commit()

    still = prepare_pending_apply_jobs(session, [stale], max_age_days=0)

    assert [j.job_id for j in still] == ["2"]


def test_an_apply_press_older_than_the_limit_expires(session) -> None:
    fresh = _job("1", "https://example.com/a", age_days=3, pressed_hours_ago=2)
    old_press = _job("2", "https://example.com/b", age_days=3, pressed_hours_ago=72)
    session.add_all([fresh, old_press])
    session.commit()

    still = prepare_pending_apply_jobs(session, [fresh, old_press], max_age_days=30, max_press_age_hours=48)

    assert [j.job_id for j in still] == ["1"]
    assert old_press.apply_status == "expired"


def test_the_user_is_told_when_a_press_expires(session, alerts) -> None:
    old_press = _job("2", "https://example.com/b", age_days=3, pressed_hours_ago=72)
    session.add(old_press)
    session.commit()

    prepare_pending_apply_jobs(session, [old_press], max_age_days=30, max_press_age_hours=48)

    assert len(alerts) == 1 and "Press Apply again" in alerts[0]


def test_a_job_found_too_long_ago_is_not_offered_again(session, alerts) -> None:
    # Pressing again could not help: the job stays too old. The alert points to the site instead.
    old_job = _job("3", "https://example.com/c", age_days=31)
    session.add(old_job)
    session.commit()

    prepare_pending_apply_jobs(session, [old_job], max_age_days=30, max_press_age_hours=48)

    assert old_job.apply_status == "expired"
    assert len(alerts) == 1
    assert "Press Apply again" not in alerts[0] and "30 days" in alerts[0]


def test_an_approval_with_no_press_time_never_applies(session) -> None:
    """Approvals from before press times were kept (e.g. one left over for weeks) do not run."""
    unknown = _job("1", "https://example.com/a", age_days=3, pressed_hours_ago=None)
    session.add(unknown)
    session.commit()

    still = prepare_pending_apply_jobs(session, [unknown], max_age_days=30, max_press_age_hours=48)

    assert still == []
    assert unknown.apply_status == "expired"


def test_zero_press_age_disables_the_press_limit(session) -> None:
    unknown = _job("1", "https://example.com/a", age_days=3, pressed_hours_ago=None)
    session.add(unknown)
    session.commit()

    still = prepare_pending_apply_jobs(session, [unknown], max_age_days=30, max_press_age_hours=0)

    assert [j.job_id for j in still] == ["1"]


def test_missing_private_data_reports_profile_and_cv(tmp_path) -> None:
    from src.applicant.base import ApplicantProfile
    from src.applicant.runner import missing_private_data

    blank = ApplicantProfile(**{f: "" for f in (
        "first_name last_name email phone linkedin_url location address_line city "
        "postal_code district education university current_company summary"
    ).split()}, cv_path=str(tmp_path / "nope.pdf"))
    assert len(missing_private_data(blank)) == 2

    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF")
    ok = ApplicantProfile(**{**blank.__dict__, "first_name": "A", "last_name": "B", "cv_path": str(cv)})
    assert missing_private_data(ok) == []
