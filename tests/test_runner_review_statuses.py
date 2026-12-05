from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.applicant import runner
from src.db.models import Base, Job


@pytest.fixture
def session(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(runner, "init_db", lambda: None)
    monkeypatch.setattr(runner, "get_session", lambda: s)
    monkeypatch.setattr(s, "close", lambda: None)
    yield s


def test_pending_count_includes_reviewed_jobs_only_with_approved(session) -> None:
    now = datetime.now(timezone.utc)
    for i, status in enumerate(("approved", "reviewed", "awaiting_review", "cancelled", "applied")):
        session.add(Job(job_id=f"j{i}", title="T", company="C", url=f"https://x/{i}", apply_status=status,
                        created_at=now, approved_at=now))
    session.commit()
    assert runner.pending_apply_job_count() == 2
    assert runner.PENDING_STATUSES == ("approved", "reviewed")
