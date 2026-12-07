from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.applicant.base import ApplicantProfile
from src.applicant.tailoring import review
from src.applicant.tailoring.store import StoredDocs
from src.notifier import telegram

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
JOB = SimpleNamespace(job_id="greenhouse:northwind:1", title="LLM Engineer", company="Northwind",
                      url="https://example.com/job/1")
PROFILE = ApplicantProfile(first_name="Berke", last_name="Öden", email="", phone="", linkedin_url="", location="",
                           address_line="", city="", postal_code="", district="", education="", university="",
                           current_company="", summary="")


def _docs(tmp_path: Path, letter: bool = True, fell_back: bool = False) -> StoredDocs:
    (tmp_path / "cv.pdf").write_bytes(b"%PDF cv")
    if letter:
        (tmp_path / "cover_letter.pdf").write_bytes(b"%PDF letter")
    tailored = ("summary rewritten", "2 reworded", "letter 251 words")
    changes = ("tailoring failed", "no letter") if fell_back else tailored
    return StoredDocs(cv_path=tmp_path / "cv.pdf", letter_pdf=tmp_path / "cover_letter.pdf" if letter else None,
                      letter_text="Dear Northwind team,\n\nBody." if letter else "", changes=changes,
                      fell_back=fell_back, created_at=NOW, cv_tailored=not fell_back)


def test_review_buttons_carry_send_and_cancel() -> None:
    buttons = review.review_buttons(JOB)
    assert buttons[0][0] == {"text": "✅ Send", "callback_data": f"send:{JOB.job_id}"}
    assert buttons[0][1] == {"text": "❌ Cancel", "callback_data": f"cancel:{JOB.job_id}"}
    assert buttons[1][0]["url"] == JOB.url


def test_callback_data_fits_telegram() -> None:
    long_job = SimpleNamespace(job_id="x" * 56, url="")
    assert all(len(b["callback_data"].encode()) <= 64 for b in review.review_buttons(long_job)[0])
    assert len(review.review_buttons(long_job)) == 1


def test_review_text_lists_the_changes(tmp_path: Path) -> None:
    text = review.review_text(JOB, _docs(tmp_path))
    assert text.startswith("📝 Review before sending: LLM Engineer @ Northwind")
    assert "summary rewritten · 2 reworded · letter 251 words" in text


def test_review_text_says_when_tailoring_failed(tmp_path: Path) -> None:
    text = review.review_text(JOB, _docs(tmp_path, letter=False, fell_back=True))
    assert "usual CV" in text and "no letter" in text


def test_review_text_shows_a_letter_whose_pdf_failed(tmp_path: Path) -> None:
    docs = _docs(tmp_path, letter=False)
    docs = StoredDocs(**{**docs.__dict__, "letter_text": "Dear Northwind team,\n\nBody.",
                         "changes": ("letter 240 words",)})
    text = review.review_text(JOB, docs)
    assert "No cover letter" not in text
    assert "PDF could not be printed" in text and text.endswith("Dear Northwind team,\n\nBody.")


def test_review_text_without_any_letter(tmp_path: Path) -> None:
    text = review.review_text(JOB, _docs(tmp_path, letter=False))
    assert "No cover letter: the application goes without one." in text


def test_send_review_sends_both_files_then_the_buttons(tmp_path: Path, monkeypatch) -> None:
    sent: list[tuple] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: sent.append(("doc", path.name, name)) or True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None: sent.append(("msg", buttons)) or True)
    assert review.send_review(JOB, _docs(tmp_path), PROFILE)
    assert [s[:3] for s in sent[:2]] == [("doc", "cv.pdf", "Berke_Oden_CV.pdf"),
                                         ("doc", "cover_letter.pdf", "Berke_Oden_Cover_Letter.pdf")]
    assert sent[2][0] == "msg" and sent[2][1][0][0]["callback_data"].startswith("send:")


def test_send_review_without_letter_sends_one_file(tmp_path: Path, monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: sent.append(name) or True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None: True)
    assert review.send_review(JOB, _docs(tmp_path, letter=False), PROFILE) and sent == ["Berke_Oden_CV.pdf"]


def test_an_untouched_cv_is_not_sent_again(tmp_path: Path, monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: sent.append(name) or True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None: True)
    docs = StoredDocs(**{**_docs(tmp_path).__dict__, "cv_tailored": False, "changes": ("CV unchanged",)})
    assert review.send_review(JOB, docs, PROFILE)
    assert sent == ["Berke_Oden_Cover_Letter.pdf"]


def test_send_review_fails_when_a_file_does_not_go(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(review, "send_document", lambda path, name: False)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None: pytest.fail("buttons sent without files"))
    assert not review.send_review(JOB, _docs(tmp_path), PROFILE)


def test_send_document_uses_the_employer_file_name(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []

    def fake_post(url, data=None, files=None, timeout=None):
        calls.append({"url": url, "data": data, "files": files})
        return SimpleNamespace(status_code=200, text="")

    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "T")
    monkeypatch.setattr(telegram.settings, "telegram_chat_id", "42")
    monkeypatch.setattr(telegram.httpx, "post", fake_post)
    (tmp_path / "cv.pdf").write_bytes(b"%PDF cv")
    assert telegram.send_document(tmp_path / "cv.pdf", "Berke_Oden_CV.pdf")
    assert calls[0]["url"].endswith("/sendDocument") and calls[0]["data"] == {"chat_id": "42"}
    name, content, mime = calls[0]["files"]["document"]
    assert name == "Berke_Oden_CV.pdf" and content == b"%PDF cv" and mime == "application/pdf"


def test_send_document_without_token_or_file_is_false(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "")
    assert not telegram.send_document(tmp_path / "cv.pdf", "x.pdf")
    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "T")
    monkeypatch.setattr(telegram.settings, "telegram_chat_id", "42")
    assert not telegram.send_document(tmp_path / "missing.pdf", "x.pdf")


def test_send_record_sends_files_then_a_note(tmp_path: Path, monkeypatch) -> None:
    sent: list[tuple] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: sent.append(("doc", name)) or True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None: sent.append(("msg", text, buttons)) or True)
    assert review.send_record(JOB, _docs(tmp_path), PROFILE)
    assert [s[0] for s in sent] == ["doc", "doc", "msg"] and sent[2][2] is None
    assert sent[2][1].startswith("📎 Sent with the application: LLM Engineer @ Northwind")


def test_send_for_manual_sends_the_pdf_and_the_text_to_copy(tmp_path: Path, monkeypatch) -> None:
    # Some forms want the letter typed in a box: the text comes in a code block, which Telegram copies
    # on a tap (a copy button holds only 256 characters, a letter about 2,000).
    sent: list[tuple] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: sent.append(("doc", name)) or True)
    monkeypatch.setattr(review, "send_alert",
                        lambda text, buttons=None, html=False: sent.append(("msg", text, html)) or True)
    assert review.send_for_manual(JOB, _docs(tmp_path), PROFILE)
    assert [s[0] for s in sent] == ["doc", "doc", "msg"] and sent[2][2] is True
    assert sent[2][1] == ("📎 To apply yourself: LLM Engineer @ Northwind\n\n"
                          "Cover letter (tap the block to copy):\n<pre>Dear Northwind team,\n\nBody.</pre>")


def test_send_for_manual_carries_the_salary_line_the_forms_get(tmp_path: Path, monkeypatch) -> None:
    # The owner types the same figure the bot would have given (owner, 2026-12-07).
    from dataclasses import replace
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, **kw: sent.append(text) or True)
    profile = replace(PROFILE, salary_expectation="EUR 1 gross/year & bonus")
    assert review.send_for_manual(JOB, _docs(tmp_path), profile)
    assert sent[0].startswith("📎 To apply yourself: LLM Engineer @ Northwind\n\n"
                              "Salary expectation: <code>EUR 1 gross/year &amp; bonus</code>\n\n"
                              "Cover letter (tap the block to copy):")
    assert review.send_for_manual(JOB, _docs(tmp_path, letter=False, fell_back=True), profile)
    assert "Salary expectation: <code>EUR 1 gross/year &amp; bonus</code>" in sent[1]


def test_a_long_letter_and_the_salary_still_fit_one_message(tmp_path: Path, monkeypatch) -> None:
    from dataclasses import replace
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, **kw: sent.append(text) or True)
    profile = replace(PROFILE, salary_expectation="x" * 300)
    docs = replace(_docs(tmp_path), letter_pdf=None, letter_text="word " * 2000)
    assert review.send_for_manual(JOB, docs, profile)
    assert len(sent[0]) <= 4096 and "x" * 300 in sent[0]


def test_the_letter_text_is_escaped_for_telegram_html(tmp_path: Path, monkeypatch) -> None:
    from dataclasses import replace
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, html=False: sent.append(text) or True)
    job = SimpleNamespace(job_id="j", title="R&D <AI> Engineer", company="A&B", url="")
    assert review.send_for_manual(job, replace(_docs(tmp_path), letter_text="Q&A <loved> it"), PROFILE)
    assert "R&amp;D &lt;AI&gt; Engineer @ A&amp;B" in sent[0] and "<pre>Q&amp;A &lt;loved&gt; it</pre>" in sent[0]


def test_send_for_manual_without_a_pdf_still_sends_the_text(tmp_path: Path, monkeypatch) -> None:
    sent: list[tuple] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: sent.append(("doc", name)) or True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, **kw: sent.append(("msg", text)) or True)
    docs = _docs(tmp_path)
    from dataclasses import replace
    assert review.send_for_manual(JOB, replace(docs, letter_pdf=None), PROFILE)
    assert [s[0] for s in sent] == ["doc", "msg"] and "Dear Northwind team," in sent[1][1]


def test_send_for_manual_says_when_there_is_no_letter(tmp_path: Path, monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, **kw: sent.append(text) or True)
    assert review.send_for_manual(JOB, _docs(tmp_path, letter=False, fell_back=True), PROFILE)
    assert "No cover letter was written for this job." in sent[0]


def test_a_long_letter_is_cut_to_fit_one_telegram_message(tmp_path: Path, monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(review, "send_document", lambda path, name: True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, **kw: sent.append(text) or True)
    from dataclasses import replace
    assert review.send_for_manual(JOB, replace(_docs(tmp_path), letter_pdf=None, letter_text="word " * 2000), PROFILE)
    assert len(sent[0]) <= 4096


def test_the_letter_message_carries_an_apply_button(tmp_path: Path, monkeypatch) -> None:
    sent: list = []
    monkeypatch.setattr(review, "send_document", lambda path, name: True)
    monkeypatch.setattr(review, "send_alert", lambda text, buttons=None, **kw: sent.append(buttons) or True)
    assert review.send_for_manual(JOB, _docs(tmp_path), PROFILE, apply_url="https://jobs.ashbyhq.com/x/1/application")
    assert sent[0] == [[{"text": "📝 Apply on the site", "url": "https://jobs.ashbyhq.com/x/1/application"}]]
    assert review.send_for_manual(JOB, _docs(tmp_path), PROFILE)
    assert sent[1] is None
