import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.applicant import tailored_flow as flow
from src.applicant.base import ApplicantProfile
from src.applicant.tailoring.store import (
    StoredDocs,
    load_docs,
    mark_review_sent,
    mark_reviewed,
    safe_job_dir,
    save_docs,
)
from src.db.models import Base, Job

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture
def profile(tmp_path: Path) -> ApplicantProfile:
    (tmp_path / "cv.pdf").write_bytes(b"%PDF usual")
    return ApplicantProfile(first_name="Berke", last_name="Öden", email="", phone="", linkedin_url="", location="",
                            address_line="", city="", postal_code="", district="", education="", university="",
                            current_company="", summary="", cv_path=str(tmp_path / "cv.pdf"))


def _job(session, status: str = "approved") -> Job:
    job = Job(job_id="greenhouse:northwind:1", title="LLM Engineer", company="Northwind", url="https://x/1",
              description="d", apply_status=status, approved_at=NOW)
    session.add(job)
    session.commit()
    return job


def _stored(root: Path, letter: bool = True, reviewed_at=None) -> StoredDocs:
    folder = safe_job_dir(root, "greenhouse:northwind:1")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "cv.pdf").write_bytes(b"%PDF tailored")
    if letter:
        (folder / "cover_letter.pdf").write_bytes(b"%PDF letter")
    docs = StoredDocs(cv_path=folder / "cv.pdf", letter_pdf=folder / "cover_letter.pdf" if letter else None,
                      letter_text="Dear Northwind team,\n\nBody." if letter else "", changes=("summary rewritten",),
                      fell_back=False, created_at=NOW, reviewed_at=reviewed_at)
    save_docs(folder, docs)
    return docs


class _Calls:
    def __init__(self, root: Path, send_ok: bool = True) -> None:
        self.root, self.send_ok = root, send_ok
        self.drafts: list[str] = []
        self.reviews: list[str] = []

    async def draft(self, job, profile, root, *, now):
        self.drafts.append(job.job_id)
        return _stored(root)

    def send(self, job, docs, profile) -> bool:
        self.reviews.append(job.job_id)
        return self.send_ok


def _prepare(session, job, profile, calls: _Calls, *, review_on=True, review_ready=True, enabled=True):
    return asyncio.run(flow.prepare_documents(job, profile, session, now=NOW, root=calls.root, enabled=enabled,
                                              review_on=review_on, review_ready=review_ready,
                                              draft=calls.draft, send=calls.send))


def test_review_on_drafts_and_waits(session, profile, tmp_path) -> None:
    calls = _Calls(tmp_path / "docs")
    job = _job(session)
    assert _prepare(session, job, profile, calls) is None
    assert job.apply_status == "awaiting_review" and calls.drafts == calls.reviews == [job.job_id]


def test_review_send_failure_keeps_the_job_approved(session, profile, tmp_path) -> None:
    job = _job(session)
    assert _prepare(session, job, profile, _Calls(tmp_path / "docs", send_ok=False)) is None
    assert job.apply_status == "approved"


def test_reviewed_job_applies_with_stored_documents(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    _stored(root)
    calls = _Calls(root)
    job = _job(session, "reviewed")
    prepared = _prepare(session, job, profile, calls)
    assert calls.drafts == [] and calls.reviews == []
    assert Path(prepared.profile.cv_path).name == "Berke_Oden_CV.pdf"
    assert Path(prepared.profile.cv_path).read_bytes() == b"%PDF tailored"
    assert Path(prepared.context.cover_letter_path).name == "Berke_Oden_Cover_Letter.pdf"
    assert prepared.context.cover_letter_text.startswith("Dear Northwind team,") and prepared.context.title
    assert load_docs(safe_job_dir(root, job.job_id)).reviewed_at == NOW
    assert profile.cv_path.endswith("cv.pdf") and "Berke_Oden" not in profile.cv_path  # original untouched


def test_reviewed_job_whose_files_are_gone_applies_with_the_usual_cv(session, profile, tmp_path) -> None:
    prepared = _prepare(session, _job(session, "reviewed"), profile, _Calls(tmp_path / "docs"))
    assert prepared.profile is profile and prepared.context.cover_letter_path == ""


def test_review_off_drafts_and_applies_in_one_run(session, profile, tmp_path) -> None:
    calls = _Calls(tmp_path / "docs")
    job = _job(session)
    prepared = _prepare(session, job, profile, calls, review_on=False)
    assert calls.drafts == [job.job_id] and calls.reviews == [] and job.apply_status == "approved"
    assert Path(prepared.profile.cv_path).read_bytes() == b"%PDF tailored" and prepared.docs is not None


def test_old_ingest_leaves_job_approved_without_drafting(session, profile, tmp_path) -> None:
    calls = _Calls(tmp_path / "docs")
    job = _job(session)
    assert _prepare(session, job, profile, calls, review_ready=False) is None
    assert job.apply_status == "approved" and calls.drafts == []


def test_retry_reuses_reviewed_documents_within_seven_days(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    _stored(root, reviewed_at=NOW - timedelta(days=2))
    calls = _Calls(root)
    prepared = _prepare(session, _job(session, "approved"), profile, calls)
    assert calls.drafts == [] and calls.reviews == [] and Path(prepared.profile.cv_path).name == "Berke_Oden_CV.pdf"


def test_documents_sent_for_review_are_drafted_again(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    _stored(root)
    mark_review_sent(safe_job_dir(root, "greenhouse:northwind:1"), NOW)  # then Cancel, then Apply again
    calls = _Calls(root)
    _prepare(session, _job(session, "approved"), profile, calls)
    assert calls.drafts == ["greenhouse:northwind:1"]


def test_a_successful_review_records_when_it_was_sent(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    job = _job(session)
    _prepare(session, job, profile, _Calls(root))
    assert load_docs(safe_job_dir(root, job.job_id)).review_sent_at == NOW


def test_a_failed_review_message_is_sent_again_without_drafting_again(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    job = _job(session)
    failing = _Calls(root, send_ok=False)
    assert _prepare(session, job, profile, failing) is None
    assert job.apply_status == "approved" and failing.drafts == [job.job_id]

    working = _Calls(root)
    assert _prepare(session, job, profile, working) is None
    assert working.drafts == [] and working.reviews == [job.job_id] and job.apply_status == "awaiting_review"


def test_an_unsent_draft_older_than_a_day_is_drafted_again(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    job = _job(session)
    _prepare(session, job, profile, _Calls(root, send_ok=False))
    calls = _Calls(root)
    asyncio.run(flow.prepare_documents(job, profile, session, now=NOW + timedelta(hours=25), root=root, enabled=True,
                                       review_on=True, review_ready=True, draft=calls.draft, send=calls.send))
    assert calls.drafts == [job.job_id]


def _failing_draft(error: BaseException):
    async def draft(job, profile, root, *, now):
        raise error
    return draft


def test_a_draft_crash_in_review_mode_sends_the_usual_cv_for_review(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    job = _job(session)
    sent: list = []
    result = asyncio.run(flow.prepare_documents(
        job, profile, session, now=NOW, root=root, enabled=True, review_on=True, review_ready=True,
        draft=_failing_draft(RuntimeError("aiohttp went away")), send=lambda j, d, p: sent.append(d) or True))
    assert result is None and job.apply_status == "awaiting_review"
    [docs] = sent
    assert docs.fell_back and docs.letter_pdf is None and Path(docs.cv_path).read_bytes() == b"%PDF usual"
    assert docs.changes[0].startswith("drafting failed")
    assert load_docs(safe_job_dir(root, job.job_id)).review_sent_at == NOW  # a Send finds these documents


def test_a_draft_crash_on_a_broken_disk_still_sends_the_usual_cv(session, profile, tmp_path) -> None:
    root = tmp_path / "blocked"
    root.write_text("", encoding="utf-8")  # a file where the documents folder should be
    job = _job(session)
    sent: list = []
    asyncio.run(flow.prepare_documents(
        job, profile, session, now=NOW, root=root, enabled=True, review_on=True, review_ready=True,
        draft=_failing_draft(OSError("disk")), send=lambda j, d, p: sent.append(d) or True))
    assert [Path(d.cv_path) for d in sent] == [Path(profile.cv_path)] and job.apply_status == "awaiting_review"


def test_a_draft_crash_with_review_off_applies_with_the_usual_cv(session, profile, tmp_path) -> None:
    job = _job(session)
    prepared = asyncio.run(flow.prepare_documents(
        job, profile, session, now=NOW, root=tmp_path / "docs", enabled=True, review_on=False, review_ready=True,
        draft=_failing_draft(RuntimeError("x")), send=lambda j, d, p: True))
    assert prepared.profile is profile and prepared.context.cover_letter_path == ""


def test_a_stalled_draft_times_out(session, profile, tmp_path, monkeypatch) -> None:
    async def stalled(job, profile, root, *, now):
        await asyncio.sleep(30)

    monkeypatch.setattr(flow.settings, "tailored_docs_timeout_s", 0.05)
    job = _job(session)
    sent: list = []
    asyncio.run(flow.prepare_documents(job, profile, session, now=NOW, root=tmp_path / "docs", enabled=True,
                                       review_on=True, review_ready=True, draft=stalled,
                                       send=lambda j, d, p: sent.append(d) or True))
    assert len(sent) == 1 and sent[0].fell_back


def test_tailoring_disabled_keeps_todays_behaviour(session, profile, tmp_path) -> None:
    calls = _Calls(tmp_path / "docs")
    prepared = _prepare(session, _job(session), profile, calls, enabled=False)
    assert prepared.profile is profile and prepared.docs is None and calls.drafts == []
    assert prepared.context.cover_letter_text == "" and prepared.context.description == "d"


def test_letterless_documents_leave_the_letter_fields_empty(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    _stored(root, letter=False)
    mark_reviewed(safe_job_dir(root, "greenhouse:northwind:1"), NOW)
    prepared = _prepare(session, _job(session, "reviewed"), profile, _Calls(root))
    assert prepared.context.cover_letter_path == "" and prepared.context.cover_letter_text == ""


def test_a_letter_without_its_pdf_still_goes_as_text(session, profile, tmp_path) -> None:
    root = tmp_path / "docs"
    folder = safe_job_dir(root, "greenhouse:northwind:1")
    folder.mkdir(parents=True)
    (folder / "cv.pdf").write_bytes(b"%PDF tailored")
    save_docs(folder, StoredDocs(cv_path=folder / "cv.pdf", letter_pdf=None,
                                 letter_text="Dear Northwind team,\n\nBody.", changes=("letter 240 words",),
                                 fell_back=False, created_at=NOW, reviewed_at=NOW))
    prepared = _prepare(session, _job(session, "reviewed"), profile, _Calls(root))
    assert prepared.context.cover_letter_path == ""
    assert prepared.context.cover_letter_text == "Dear Northwind team,\n\nBody."


def test_old_ingest_alert_goes_at_most_twice_a_day(tmp_path) -> None:
    sent: list[str] = []
    for hours in (0, 1, 11, 13):
        flow.alert_old_ingest(tmp_path, NOW + timedelta(hours=hours), send=lambda text: sent.append(text) or True)
    assert len(sent) == 2 and "git pull" in sent[0]


def _pending_letter_draft(calls: list):
    async def draft(job, profile, root, *, now):
        calls.append(job.job_id)
        docs = _stored(root, letter=False)
        pending = StoredDocs(**{**docs.__dict__, "letter_pending": True, "changes": ("no letter (models busy)",)})
        save_docs(safe_job_dir(root, job.job_id), pending)
        return pending
    return draft


@pytest.mark.parametrize("review_on", [True, False])
def test_busy_letter_models_hold_the_job_for_a_later_run(session, profile, tmp_path, monkeypatch, review_on) -> None:
    monkeypatch.setattr(flow.settings, "letter_wait_hours", 6)
    job = _job(session)
    job.approved_at = NOW - timedelta(hours=1)
    drafts: list = []
    sent: list = []
    result = asyncio.run(flow.prepare_documents(job, profile, session, now=NOW, root=tmp_path / "docs", enabled=True,
                                                review_on=review_on, review_ready=True,
                                                draft=_pending_letter_draft(drafts),
                                                send=lambda j, d, p: sent.append(d) or True))
    assert result is None and sent == [] and job.apply_status == "approved" and drafts == [job.job_id]


def test_after_the_wait_the_letterless_documents_go_to_review(session, profile, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(flow.settings, "letter_wait_hours", 6)
    job = _job(session)
    job.approved_at = NOW - timedelta(hours=7)
    sent: list = []
    asyncio.run(flow.prepare_documents(job, profile, session, now=NOW, root=tmp_path / "docs", enabled=True,
                                       review_on=True, review_ready=True, draft=_pending_letter_draft([]),
                                       send=lambda j, d, p: sent.append(d) or True))
    assert len(sent) == 1 and job.apply_status == "awaiting_review"


def test_a_held_job_is_drafted_again_on_the_next_run(session, profile, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(flow.settings, "letter_wait_hours", 6)
    root = tmp_path / "docs"
    job = _job(session)
    job.approved_at = NOW
    drafts: list = []
    for _ in range(2):
        asyncio.run(flow.prepare_documents(job, profile, session, now=NOW, root=root, enabled=True, review_on=True,
                                           review_ready=True, draft=_pending_letter_draft(drafts),
                                           send=lambda j, d, p: True))
    assert drafts == [job.job_id, job.job_id]
