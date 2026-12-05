import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.applicant.base import ApplicantProfile
from src.applicant.tailoring.store import (
    StoredDocs,
    employer_file_names,
    load_docs,
    mark_review_sent,
    mark_reviewed,
    prune,
    reusable,
    safe_job_dir,
    save_docs,
    unsent_draft,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def _profile(first: str, last: str) -> ApplicantProfile:
    return ApplicantProfile(first_name=first, last_name=last, email="", phone="", linkedin_url="", location="",
                            address_line="", city="", postal_code="", district="", education="", university="",
                            current_company="", summary="")


def _docs(directory: Path, letter: bool = True, reviewed_at=None) -> StoredDocs:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cv.pdf").write_bytes(b"%PDF cv")
    if letter:
        (directory / "cover_letter.pdf").write_bytes(b"%PDF letter")
    return StoredDocs(cv_path=directory / "cv.pdf", letter_pdf=directory / "cover_letter.pdf" if letter else None,
                      letter_text="Dear X team,\n\nBody." if letter else "", changes=("summary rewritten",),
                      fell_back=False, created_at=NOW, reviewed_at=reviewed_at)


def test_safe_dir_is_stable_and_path_safe(tmp_path: Path) -> None:
    d = safe_job_dir(tmp_path, "greenhouse:acme/x:123")
    assert d.parent == tmp_path and "/" not in d.name and ":" not in d.name
    assert d == safe_job_dir(tmp_path, "greenhouse:acme/x:123") != safe_job_dir(tmp_path, "greenhouse:acme/x:124")
    assert len(safe_job_dir(tmp_path, "x" * 200).name) <= 69


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    docs = _docs(tmp_path / "job")
    save_docs(tmp_path / "job", docs)
    assert load_docs(tmp_path / "job") == docs
    assert (tmp_path / "job" / "cover_letter.txt").read_text(encoding="utf-8") == docs.letter_text


def test_load_without_meta_or_cv_is_none(tmp_path: Path) -> None:
    assert load_docs(tmp_path / "nothing") is None
    docs = _docs(tmp_path / "job", letter=False)
    save_docs(tmp_path / "job", docs)
    (tmp_path / "job" / "cv.pdf").unlink()
    assert load_docs(tmp_path / "job") is None


def test_mark_reviewed_and_reuse_window(tmp_path: Path) -> None:
    save_docs(tmp_path / "job", _docs(tmp_path / "job"))
    assert not reusable(load_docs(tmp_path / "job"), NOW)
    mark_reviewed(tmp_path / "job", NOW)
    docs = load_docs(tmp_path / "job")
    assert docs.reviewed_at == NOW and reusable(docs, NOW + timedelta(days=6))
    assert not reusable(docs, NOW + timedelta(days=8)) and not reusable(None, NOW)


def test_prune_removes_only_old_folders(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    save_docs(old, _docs(old))
    save_docs(new, _docs(new))
    stale = time.time() - 61 * 86400
    for path in (old, *old.iterdir()):
        os.utime(path, (stale, stale))
    assert prune(tmp_path, datetime.now(timezone.utc), days=60) == 1
    assert not old.exists() and new.exists()
    assert prune(tmp_path / "missing", NOW) == 0


def test_letters_are_kept_for_a_week(tmp_path: Path) -> None:
    # Owner, 2026-12-05: the PC keeps a job's letter and CV folder for 7 days.
    week_old, day_old = tmp_path / "week_old", tmp_path / "day_old"
    save_docs(week_old, _docs(week_old))
    save_docs(day_old, _docs(day_old))
    for folder, days in ((week_old, 8), (day_old, 1)):
        stamp = time.time() - days * 86400
        for path in (folder, *folder.iterdir()):
            os.utime(path, (stamp, stamp))
    assert prune(tmp_path, datetime.now(timezone.utc)) == 1
    assert not week_old.exists() and day_old.exists()


def test_employer_file_names_are_ascii() -> None:
    assert employer_file_names(_profile("Berke", "Öden")) == ("Berke_Oden_CV.pdf", "Berke_Oden_Cover_Letter.pdf")
    assert employer_file_names(_profile("Işıl Ayşe", "Çağrı")) == ("Isil_Ayse_Cagri_CV.pdf",
                                                                   "Isil_Ayse_Cagri_Cover_Letter.pdf")


def test_review_sent_round_trip_and_unsent_draft_window(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    save_docs(folder, _docs(folder))
    docs = load_docs(folder)
    assert docs.review_sent_at is None
    assert unsent_draft(docs, NOW + timedelta(hours=23)) and not unsent_draft(docs, NOW + timedelta(hours=25))

    sent = mark_review_sent(folder, NOW + timedelta(minutes=5))
    assert sent.review_sent_at == NOW + timedelta(minutes=5) == load_docs(folder).review_sent_at
    assert not unsent_draft(load_docs(folder), NOW + timedelta(hours=1))  # sent once: Apply again drafts anew
    assert not unsent_draft(None, NOW)


def test_a_reviewed_draft_is_not_unsent(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    save_docs(folder, _docs(folder, reviewed_at=NOW))
    assert not unsent_draft(load_docs(folder), NOW)


def test_mark_review_sent_without_documents_is_none(tmp_path: Path) -> None:
    assert mark_review_sent(tmp_path / "missing", NOW) is None


def test_letter_pending_round_trip_and_never_resent(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    docs = StoredDocs(**{**_docs(folder, letter=False).__dict__, "letter_pending": True})
    save_docs(folder, docs)
    loaded = load_docs(folder)
    assert loaded.letter_pending is True
    assert not unsent_draft(loaded, NOW)  # drafted again, so the letter gets another try


def test_cv_tailored_round_trip(tmp_path: Path) -> None:
    folder = tmp_path / "job"
    save_docs(folder, StoredDocs(**{**_docs(folder).__dict__, "cv_tailored": True}))
    assert load_docs(folder).cv_tailored is True
