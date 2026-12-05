"""When Apply was pressed is kept: by Telegram ingest, and through the jobs.db sync and backups."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.applicant import telegram_poll
from src.db.apply_backup_merge import (
    apply_backup_rows,
    restore_apply_statuses_from_backup,
)
from src.db.models import Base, Job


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


class _Response:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def test_ingest_records_when_apply_was_pressed(session, monkeypatch) -> None:
    session.add(Job(job_id="arbeitnow:x", title="Data Engineer", company="C", url="https://e.com/x"))
    session.commit()
    batches = [
        {"ok": True, "result": [{"update_id": 7, "callback_query": {"id": "q", "data": "apply:arbeitnow:x", "message": {"chat": {"id": 4242}}}}]},
        {"ok": True, "result": []},
    ]
    monkeypatch.setattr(telegram_poll.settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(telegram_poll.settings, "telegram_chat_id", "4242")
    monkeypatch.setattr(telegram_poll.httpx, "get",
                        lambda url, params=None, timeout=None: _Response(batches.pop(0) if batches else {"ok": True}))
    monkeypatch.setattr(telegram_poll, "answer_callback", lambda *_: None)

    before = datetime.now(timezone.utc).replace(tzinfo=None)
    assert telegram_poll.drain_telegram_callbacks_to_db(session) == 1

    job = session.query(Job).one()
    assert job.apply_status == "approved"
    assert job.approved_at is not None and job.approved_at.replace(tzinfo=None) >= before - timedelta(seconds=1)


def test_backup_and_restore_keep_the_press_time(session, tmp_path) -> None:
    pressed = datetime(2026, 12, 3, 8, 10, tzinfo=timezone.utc)
    session.add(Job(job_id="a", title="T", company="C", url="u", apply_status="approved", approved_at=pressed))
    session.commit()
    backup = tmp_path / "backup.json"
    backup.write_text(json.dumps(apply_backup_rows(session)), encoding="utf-8")

    # The sync copies a fresh scrape DB over the local one: the row comes back without a status.
    job = session.query(Job).one()
    job.apply_status, job.approved_at = "not_applied", None
    session.commit()

    restore_apply_statuses_from_backup(session, str(backup))

    job = session.query(Job).one()
    assert job.apply_status == "approved"
    assert job.approved_at.replace(tzinfo=None) == pressed.replace(tzinfo=None)


def _press(session, monkeypatch, status: str, age_days: int = 0) -> tuple[int, list[str]]:
    """Press Apply once on a job in `status`, found `age_days` ago; returns the ingest count and
    the callback answers."""
    session.add(Job(job_id="arbeitnow:x", title="Data Engineer", company="C", url="https://e.com/x",
                    apply_status=status, created_at=datetime.now(timezone.utc) - timedelta(days=age_days)))
    session.commit()
    batches = [
        {"ok": True, "result": [{"update_id": 7, "callback_query": {"id": "q", "data": "apply:arbeitnow:x", "message": {"chat": {"id": 4242}}}}]},
        {"ok": True, "result": []},
    ]
    answers: list[str] = []
    monkeypatch.setattr(telegram_poll.settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(telegram_poll.settings, "telegram_chat_id", "4242")
    monkeypatch.setattr(telegram_poll.httpx, "get",
                        lambda url, params=None, timeout=None: _Response(batches.pop(0) if batches else {"ok": True}))
    monkeypatch.setattr(telegram_poll, "answer_callback", lambda _qid, text: answers.append(text))
    return telegram_poll.drain_telegram_callbacks_to_db(session), answers


@pytest.mark.parametrize("status", ["applied", "unconfirmed", "closed", "manual"])
def test_a_second_press_on_a_finished_job_does_not_queue_it_again(session, monkeypatch, status: str) -> None:
    # The runner would apply twice: the old notification's Apply button still works.
    count, answers = _press(session, monkeypatch, status)

    job = session.query(Job).one()
    assert count == 0
    assert job.apply_status == status and job.approved_at is None
    assert len(answers) == 1 and "Queued" not in answers[0]


@pytest.mark.parametrize("status", ["not_applied", "failed", "captcha", "expired", "needs_salary", "duplicate"])
def test_jobs_with_a_retry_button_can_be_pressed_again(session, monkeypatch, status: str) -> None:
    # Failure, captcha, too-old and salary alerts ask the user to press Retry / Apply again.
    count, answers = _press(session, monkeypatch, status)

    assert count == 1
    assert session.query(Job).one().apply_status == "approved"
    assert answers == ["Queued — applying now."]


def test_runner_skips_a_requeued_row_that_was_already_sent(session) -> None:
    # The Desktop ingest may run older code than the runner: a sent row must not be applied twice.
    from src.applicant.runner import prepare_pending_apply_jobs

    sent_at = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    job = Job(job_id="a", title="T", company="C", url="https://e.com/a", apply_status="approved",
              applied_at=sent_at, approved_at=datetime.now(timezone.utc))
    session.add(job)
    session.commit()

    assert prepare_pending_apply_jobs(session, [job], max_age_days=0, max_press_age_hours=0) == []
    job = session.query(Job).one()
    assert job.apply_status == "applied"
    assert job.applied_at.replace(tzinfo=None) == sent_at.replace(tzinfo=None)


def test_a_press_on_a_job_found_too_long_ago_is_not_queued(session, monkeypatch) -> None:
    # The runner would expire it again at once: pressing again can never make it apply.
    monkeypatch.setattr(telegram_poll.settings, "approval_max_age_days", 30)
    count, answers = _press(session, monkeypatch, "expired", age_days=31)

    job = session.query(Job).one()
    assert count == 0
    assert job.apply_status == "expired" and job.approved_at is None
    assert len(answers) == 1 and "30 days" in answers[0]


def test_zero_job_age_limit_lets_an_old_job_be_queued(session, monkeypatch) -> None:
    monkeypatch.setattr(telegram_poll.settings, "approval_max_age_days", 0)
    count, _ = _press(session, monkeypatch, "not_applied", age_days=400)

    assert count == 1 and session.query(Job).one().apply_status == "approved"


def test_queued_answer_says_schedule_when_presses_do_not_start_a_run(session, monkeypatch) -> None:
    monkeypatch.setattr(telegram_poll.settings, "trigger_apply_on_press", False)
    _count, answers = _press(session, monkeypatch, "not_applied")
    assert answers == ["Queued — applying on schedule."]


JOBICY = "https://jobicy.com/jobs/165297-senior-data-scientist"
EMPLOYER = "https://job-boards.greenhouse.io/monzo/jobs/6180814"


def _sync(session, tmp_path, fresh_apply_url: str) -> Job:
    """Back up, let a fresh scrape DB overwrite the row (no status, the source's link), restore."""
    backup = tmp_path / "backup.json"
    backup.write_text(json.dumps(apply_backup_rows(session)), encoding="utf-8")
    job = session.query(Job).one()
    job.apply_status, job.apply_url = "not_applied", fresh_apply_url
    session.commit()
    restore_apply_statuses_from_backup(session, str(backup))
    return session.query(Job).one()


def test_an_employer_link_found_on_the_job_page_survives_the_sync(session, tmp_path) -> None:
    session.add(Job(job_id="jobicy:1", title="T", company="Monzo", url=JOBICY, apply_url=EMPLOYER,
                    apply_status="approved"))
    session.commit()

    job = _sync(session, tmp_path, fresh_apply_url=JOBICY)

    assert (job.apply_status, job.apply_url) == ("approved", EMPLOYER)


def test_a_link_the_source_gives_is_not_replaced_by_an_older_one(session, tmp_path) -> None:
    session.add(Job(job_id="wn:1", title="T", company="C", url="https://www.workingnomads.com/jobs/x",
                    apply_url="https://jobs.lever.co/c/old", apply_status="approved"))
    session.commit()

    job = _sync(session, tmp_path, fresh_apply_url="https://jobs.lever.co/c/new")

    assert job.apply_url == "https://jobs.lever.co/c/new"


def test_only_rows_with_their_own_link_carry_it_in_the_backup(session) -> None:
    session.add_all([
        Job(job_id="a", title="T", company="C", url=JOBICY, apply_url=JOBICY, apply_status="approved"),
        Job(job_id="b", title="T", company="C", url=JOBICY, apply_url=EMPLOYER, apply_status="approved"),
    ])
    session.commit()

    rows = {r["jid"]: r for r in apply_backup_rows(session)}

    assert "au" not in rows["a"] and rows["b"]["au"] == EMPLOYER
