"""Telegram ingest: Send / Cancel presses on a review message, and Apply presses around them."""

import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.applicant import telegram_poll
from src.db.models import Base, Job

JOB_ID = "greenhouse:acme-123"
# The owner's chat (TELEGRAM_CHAT_ID): the bot sends its buttons only there.
OWNER_CHAT = 4242
OLD_PRESS = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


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


def _add_job(session, status: str) -> None:
    session.add(Job(job_id=JOB_ID, title="Data Engineer", company="Acme", url="https://e.com/x",
                    apply_status=status, approved_at=OLD_PRESS))
    session.commit()


def _fake_telegram(monkeypatch, updates: list[dict]) -> tuple[list[str], list[dict]]:
    """One getUpdates batch holding `updates`, then an empty queue. Returns (answers, get params)."""
    batches = [{"ok": True, "result": updates}]
    answers: list[str] = []
    calls: list[dict] = []

    def fake_get(url, params=None, timeout=None):
        calls.append(dict(params or {}))
        if "offset" in (params or {}):
            return _Response({"ok": True, "result": []})
        return _Response(batches.pop(0) if batches else {"ok": True, "result": []})

    monkeypatch.setattr(telegram_poll.settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(telegram_poll.settings, "telegram_chat_id", str(OWNER_CHAT))
    monkeypatch.setattr(telegram_poll.httpx, "get", fake_get)
    monkeypatch.setattr(telegram_poll, "answer_callback", lambda _qid, text: answers.append(text))
    return answers, calls


def _callback(qid: str, data: str, chat: int = OWNER_CHAT) -> dict:
    """A button press on one of the bot's messages in `chat`."""
    return {"id": qid, "data": data, "from": {"id": chat}, "message": {"message_id": 1, "chat": {"id": chat}}}


def _presses(*callback_data: str) -> list[dict]:
    return [{"update_id": 10 + i, "callback_query": _callback(f"q{i}", data)} for i, data in enumerate(callback_data)]


def _drain(session, monkeypatch, *callback_data: str) -> tuple[int, list[str]]:
    answers, _ = _fake_telegram(monkeypatch, _presses(*callback_data))
    return telegram_poll.drain_telegram_callbacks_to_db(session), answers


def _job(session) -> Job:
    session.expire_all()
    return session.query(Job).one()


def test_send_on_awaiting_review_marks_reviewed_and_counts(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")
    before = datetime.now(timezone.utc).replace(tzinfo=None)

    count, answers = _drain(session, monkeypatch, f"send:{JOB_ID}")

    job = _job(session)
    assert count == 1
    assert job.apply_status == "reviewed"
    # A fresh press time: the runner's 48 h press-age rule counts from the Send press.
    assert job.approved_at.replace(tzinfo=None) >= before - timedelta(seconds=1)
    assert answers == ["Sending — applying now."]


def test_send_on_a_job_found_too_long_ago_expires_it(session, monkeypatch) -> None:
    monkeypatch.setattr(telegram_poll.settings, "approval_max_age_days", 30)
    _add_job(session, "awaiting_review")
    _job(session).created_at = datetime.now(timezone.utc) - timedelta(days=31)
    session.commit()

    count, answers = _drain(session, monkeypatch, f"send:{JOB_ID}")

    assert count == 0 and _job(session).apply_status == "expired"
    assert answers == ["Not sent: the job was found more than 30 days ago."]


def test_send_twice_answers_nothing_to_send(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")

    count, answers = _drain(session, monkeypatch, f"send:{JOB_ID}", f"send:{JOB_ID}")

    assert count == 1
    assert answers == ["Sending — applying now.", "Nothing to send."]
    assert _job(session).apply_status == "reviewed"


def test_send_again_in_a_later_run_answers_nothing_to_send(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")
    _drain(session, monkeypatch, f"send:{JOB_ID}")
    first_press = _job(session).approved_at

    count, answers = _drain(session, monkeypatch, f"send:{JOB_ID}")

    job = _job(session)
    assert count == 0
    assert answers == ["Nothing to send."]
    assert job.apply_status == "reviewed" and job.approved_at == first_press


@pytest.mark.parametrize("status", ["applied", "unconfirmed", "approved", "not_applied", "failed",
                                    "cancelled", "reviewed", "expired"])
def test_send_after_applied_does_nothing(session, monkeypatch, status: str) -> None:
    _add_job(session, status)

    count, answers = _drain(session, monkeypatch, f"send:{JOB_ID}")

    job = _job(session)
    assert count == 0
    assert answers == ["Nothing to send."]
    assert job.apply_status == status
    assert job.approved_at.replace(tzinfo=None) == OLD_PRESS.replace(tzinfo=None)


def test_cancel_on_awaiting_review(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")

    count, answers = _drain(session, monkeypatch, f"cancel:{JOB_ID}")

    assert count == 0
    assert answers == ["Cancelled."]
    assert _job(session).apply_status == "cancelled"


def test_cancel_twice_in_one_run_cancels_once(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")

    count, answers = _drain(session, monkeypatch, f"cancel:{JOB_ID}", f"cancel:{JOB_ID}")

    assert count == 0
    assert answers == ["Cancelled.", "Nothing to cancel."]
    assert _job(session).apply_status == "cancelled"


@pytest.mark.parametrize("status", ["applied", "approved", "reviewed", "cancelled", "failed"])
def test_cancel_on_another_status_changes_nothing(session, monkeypatch, status: str) -> None:
    _add_job(session, status)

    count, answers = _drain(session, monkeypatch, f"cancel:{JOB_ID}")

    assert count == 0
    assert answers == ["Nothing to cancel."]
    assert _job(session).apply_status == status


def test_cancel_after_send_in_the_same_run_is_too_late(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")

    count, answers = _drain(session, monkeypatch, f"send:{JOB_ID}", f"cancel:{JOB_ID}")

    assert count == 1
    assert answers == ["Sending — applying now.", "Nothing to cancel."]
    assert _job(session).apply_status == "reviewed"


def test_apply_on_awaiting_review_is_not_queued(session, monkeypatch) -> None:
    # The documents are drafted and waiting: drafting again would spend model calls for nothing.
    _add_job(session, "awaiting_review")

    count, answers = _drain(session, monkeypatch, f"apply:{JOB_ID}")

    assert count == 0
    assert answers == ["Waiting for your review above."]
    assert _job(session).apply_status == "awaiting_review"


def test_apply_on_reviewed_is_not_queued(session, monkeypatch) -> None:
    # The old notification's Apply button after Send: going back to `approved` would draft and ask
    # for review again instead of sending what was reviewed.
    _add_job(session, "reviewed")

    count, answers = _drain(session, monkeypatch, f"apply:{JOB_ID}")

    assert count == 0
    assert len(answers) == 1 and "Queued" not in answers[0]
    assert _job(session).apply_status == "reviewed"


def test_apply_on_cancelled_is_queued_again(session, monkeypatch) -> None:
    _add_job(session, "cancelled")

    count, answers = _drain(session, monkeypatch, f"apply:{JOB_ID}")

    assert count == 1
    assert answers == ["Queued — applying now."]
    assert _job(session).apply_status == "approved"


def test_duplicate_apply_in_one_run_is_queued_once(session, monkeypatch) -> None:
    _add_job(session, "not_applied")

    count, answers = _drain(session, monkeypatch, f"apply:{JOB_ID}", f"apply:{JOB_ID}")

    assert count == 1
    assert answers == ["Queued — applying now.", "Already queued."]


@pytest.mark.parametrize("action", ["apply", "send", "cancel"])
def test_unknown_job_is_answered_not_found(session, monkeypatch, action: str) -> None:
    count, answers = _drain(session, monkeypatch, f"{action}:nowhere:1")

    assert count == 0
    assert answers == ["Job not found in database."]


def test_other_updates_are_acked_without_an_answer(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")
    updates = [
        {"update_id": 5, "message": {"text": "hi"}},
        {"update_id": 6, "callback_query": _callback("q6", f"view:{JOB_ID}")},
        {"update_id": 7, "callback_query": _callback("q7", "send")},
        {"update_id": 8, "callback_query": _callback("q8", f"send:{JOB_ID}")},
    ]
    answers, calls = _fake_telegram(monkeypatch, updates)

    assert telegram_poll.drain_telegram_callbacks_to_db(session) == 1
    assert answers == ["Sending — applying now."]
    assert {"offset": 9} in calls


def test_a_failed_ack_stops_the_run_and_keeps_the_count(session, monkeypatch) -> None:
    _add_job(session, "awaiting_review")
    answers, _ = _fake_telegram(monkeypatch, _presses(f"send:{JOB_ID}"))
    real_get = telegram_poll.httpx.get

    def get_failing_ack(url, params=None, timeout=None):
        if "offset" in (params or {}):
            raise httpx.ConnectError("network down")
        return real_get(url, params=params, timeout=timeout)

    monkeypatch.setattr(telegram_poll.httpx, "get", get_failing_ack)

    assert telegram_poll.drain_telegram_callbacks_to_db(session) == 1
    assert _job(session).apply_status == "reviewed"


def test_press_logs_carry_no_job_ids(session, monkeypatch, caplog) -> None:
    _add_job(session, "awaiting_review")
    caplog.set_level(logging.INFO, logger=telegram_poll.__name__)

    _drain(session, monkeypatch, f"apply:{JOB_ID}", f"send:{JOB_ID}", f"send:{JOB_ID}", f"cancel:{JOB_ID}",
           "send:secret-unknown-id")

    assert caplog.records
    assert JOB_ID not in caplog.text and "secret-unknown-id" not in caplog.text


def test_a_jobicy_job_handed_over_can_be_queued_again(session, monkeypatch) -> None:
    session.add(Job(job_id="jobicy:1", title="Data Engineer", company="Acme",
                    url="https://jobicy.com/jobs/1-data-engineer", apply_status="manual"))
    session.add(Job(job_id="weworkremotely:1", title="Data Engineer", company="Acme",
                    url="https://weworkremotely.com/remote-jobs/acme-1", apply_status="manual"))
    session.commit()
    queued, answers = _drain(session, monkeypatch, "apply:jobicy:1", "apply:weworkremotely:1")
    session.expire_all()
    statuses = {j.job_id: j.apply_status for j in session.query(Job)}
    assert statuses == {"jobicy:1": "approved", "weworkremotely:1": "manual"}
    assert any("Apply on the site yourself" in a for a in answers)


def test_a_press_from_another_chat_is_ignored(session, monkeypatch) -> None:
    # Only the owner's chat has the bot's buttons; a press from anywhere else changes nothing.
    _add_job(session, "")
    stranger = 999
    answers, calls = _fake_telegram(monkeypatch, [{"update_id": 20, "callback_query": _callback("q", f"apply:{JOB_ID}", stranger)}])

    assert telegram_poll.drain_telegram_callbacks_to_db(session) == 0
    assert _job(session).apply_status == ""
    assert answers == []
    assert {"offset": 21} in calls  # still acked, so it is not read again


def test_a_press_without_a_chat_counts_its_sender(session, monkeypatch) -> None:
    # In a private chat the sender is the chat; Telegram may leave out an old message.
    _add_job(session, "")
    press = {"id": "q", "data": f"apply:{JOB_ID}", "from": {"id": OWNER_CHAT}}
    _fake_telegram(monkeypatch, [{"update_id": 20, "callback_query": press}])

    assert telegram_poll.drain_telegram_callbacks_to_db(session) == 1
    assert _job(session).apply_status == "approved"


def test_no_owner_chat_set_ignores_every_press(session, monkeypatch) -> None:
    _add_job(session, "")
    _fake_telegram(monkeypatch, _presses(f"apply:{JOB_ID}"))
    monkeypatch.setattr(telegram_poll.settings, "telegram_chat_id", "")

    assert telegram_poll.drain_telegram_callbacks_to_db(session) == 0
    assert _job(session).apply_status == ""
