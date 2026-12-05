import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.applicant.base import ApplicantProfile
from src.applicant.form_fill.llm import FormModelError
from src.applicant.tailoring import drafting, render
from src.applicant.tailoring.store import load_docs, safe_job_dir

HERE = Path(__file__).parent / "fixtures" / "tailoring"
GOOD = (HERE / "good_letter.txt").read_text(encoding="utf-8").strip()
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
JOB = SimpleNamespace(job_id="greenhouse:northwind:1", title="LLM Engineer", company="Northwind",
                      location="Remote", description="We build retrieval over manuals.")


@pytest.fixture(autouse=True)
def tailoring_on(monkeypatch) -> None:
    """Most tests here check CV tailoring, which is off by default; retries would only slow them."""
    monkeypatch.setattr(drafting.settings, "tailor_cv", True)
    monkeypatch.setattr(drafting.settings, "writing_retries", 0)


@pytest.fixture
def profile(tmp_path: Path) -> ApplicantProfile:
    cv = tmp_path / "original_cv.pdf"
    cv.write_bytes(b"%PDF original")
    return ApplicantProfile(first_name="Test", last_name="Person", email="t@example.com", phone="1", linkedin_url="",
                            location="Testville", address_line="", city="", postal_code="", district="",
                            education="", university="", current_company="", summary="", cv_path=str(cv))


@pytest.fixture
def printed(monkeypatch) -> list[str]:
    seen: list[str] = []

    async def fake_pdf(html: str, out: Path) -> int:
        seen.append(html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF rendered")
        return 1

    monkeypatch.setattr(render, "html_to_pdf", fake_pdf)
    return seen


def _ask(cv_answer: str | Exception = '{"summary": "", "keep": ["acme-llm"]}', letter: str | Exception = GOOD):
    async def ask(prompt: str, temperature: float) -> str:
        answer = cv_answer if "tailor a CV" in prompt else letter
        if isinstance(answer, Exception):
            raise answer
        return answer if answer.startswith("{") else json.dumps({"body": answer})
    return ask


def _draft(tmp_path: Path, profile, ask, cv_yaml: Path = HERE / "cv.yaml"):
    return asyncio.run(drafting.draft_documents(JOB, profile, tmp_path / "docs", ask=ask, now=NOW, cv_yaml=cv_yaml,
                                                voice_path=tmp_path / "voice.txt"))


def test_draft_writes_cv_letter_and_meta(tmp_path, profile, printed) -> None:
    docs = _draft(tmp_path, profile, _ask())
    folder = safe_job_dir(tmp_path / "docs", JOB.job_id)
    assert docs.cv_path == folder / "cv.pdf" and docs.cv_path.read_bytes() == b"%PDF rendered"
    assert docs.letter_pdf == folder / "cover_letter.pdf" and docs.letter_pdf.is_file()
    assert docs.letter_text.startswith("Dear Northwind team,") and docs.letter_text.endswith("Test Person")
    assert not docs.fell_back and "2 bullets reordered" in docs.changes and any("letter" in c for c in docs.changes)
    assert load_docs(folder) == docs and len(printed) == 2


def test_draft_without_cv_yaml_uses_the_original_cv(tmp_path, profile, printed) -> None:
    docs = _draft(tmp_path, profile, _ask(), cv_yaml=tmp_path / "missing.yaml")
    assert docs.fell_back and docs.letter_pdf is None and docs.letter_text == ""
    assert docs.cv_path.read_bytes() == b"%PDF original" and printed == []


def test_failed_tailoring_sends_the_original_cv(tmp_path, profile, printed) -> None:
    docs = _draft(tmp_path, profile, _ask(cv_answer=FormModelError("quota"), letter=FormModelError("quota")))
    assert docs.fell_back and docs.cv_path.read_bytes() == b"%PDF original" and docs.letter_pdf is None
    assert docs.changes[0] == "tailoring failed" and "no letter (models busy)" in docs.changes and docs.letter_pending


def test_draft_with_no_letter_still_has_a_cv(tmp_path, profile, printed) -> None:
    docs = _draft(tmp_path, profile, _ask(letter="too short"))
    assert not docs.fell_back and docs.cv_path.read_bytes() == b"%PDF rendered"
    assert docs.letter_pdf is None and docs.letter_text == "" and "no letter" in docs.changes


def test_render_failure_falls_back_to_the_original_cv(tmp_path, profile, monkeypatch) -> None:
    async def broken(html: str, out: Path) -> int:
        raise RuntimeError("browser missing")

    monkeypatch.setattr(render, "html_to_pdf", broken)
    docs = _draft(tmp_path, profile, _ask())
    assert docs.fell_back and docs.cv_path.read_bytes() == b"%PDF original" and docs.letter_pdf is None
    assert docs.letter_text.startswith("Dear Northwind team,")


def test_voice_sample_reaches_the_letter_prompt(tmp_path, profile, printed) -> None:
    (tmp_path / "voice.txt").write_text("I keep it short.", encoding="utf-8")
    prompts: list[str] = []
    inner = _ask()

    async def ask(prompt: str, temperature: float) -> str:
        prompts.append(prompt)
        return await inner(prompt, temperature)

    _draft(tmp_path, profile, ask)
    assert any("I keep it short." in p for p in prompts)


def test_unexpected_model_errors_become_form_model_errors(monkeypatch) -> None:
    async def broken(*args, **kwargs):
        raise ConnectionResetError("aiohttp-style failure")

    monkeypatch.setattr(drafting.settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(drafting, "ask_json", broken)
    with pytest.raises(FormModelError, match="ConnectionResetError"):
        asyncio.run(drafting.make_ask()("prompt", 0.3))


def test_a_stalled_model_call_times_out(monkeypatch) -> None:
    async def stalled(*args, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(drafting.settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(drafting.settings, "writing_call_timeout_s", 0.05)
    monkeypatch.setattr(drafting, "ask_json", stalled)
    with pytest.raises(FormModelError, match="no answer"):
        asyncio.run(drafting.make_ask()("prompt", 0.3))


def test_store_usual_cv_keeps_the_original(tmp_path, profile) -> None:
    folder = tmp_path / "job"
    docs = drafting.store_usual_cv(profile, folder, NOW, "drafting failed: usual CV")
    assert docs.cv_path.read_bytes() == b"%PDF original" and docs.changes == ("drafting failed: usual CV", "no letter")
    assert load_docs(folder) == docs


def test_busy_models_leave_the_letter_pending(tmp_path, profile, printed) -> None:
    docs = _draft(tmp_path, profile, _ask(letter=FormModelError("no model answered")))
    assert docs.letter_pending and docs.letter_pdf is None and "no letter (models busy)" in docs.changes
    assert load_docs(safe_job_dir(tmp_path / "docs", JOB.job_id)).letter_pending


def test_a_letter_that_fails_its_checks_is_not_pending(tmp_path, profile, printed) -> None:
    docs = _draft(tmp_path, profile, _ask(letter="too short"))
    assert not docs.letter_pending and "no letter" in docs.changes


def test_a_written_letter_is_not_pending(tmp_path, profile, printed) -> None:
    assert not _draft(tmp_path, profile, _ask()).letter_pending


def _flaky_ask_json(failures: int, calls: list):
    async def ask_json(prompt, models, **kwargs):
        calls.append(list(models))
        if len(calls) <= failures:
            raise FormModelError("no model answered (tried: a, b)")
        return '{"ok": true}'
    return ask_json


@pytest.mark.parametrize(("failures", "succeeds"), [(0, True), (2, True), (3, False)])
def test_busy_models_are_tried_again_after_a_wait(monkeypatch, failures: int, succeeds: bool) -> None:
    calls: list = []
    monkeypatch.setattr(drafting.settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(drafting.settings, "writing_retries", 2)
    monkeypatch.setattr(drafting.settings, "writing_retry_wait_s", 0.01)
    monkeypatch.setattr(drafting, "ask_json", _flaky_ask_json(failures, calls))
    ask = drafting.make_ask("m1,m2")
    if succeeds:
        assert asyncio.run(ask("prompt", 0.3)) == '{"ok": true}'
    else:
        with pytest.raises(FormModelError):
            asyncio.run(ask("prompt", 0.3))
    assert len(calls) == min(failures + 1, 3) and calls[0] == ["m1", "m2"]


def test_the_letter_uses_the_letter_models(tmp_path, profile, printed, monkeypatch) -> None:
    used: list[str] = []

    def fake_make_ask(models: str):
        used.append(models)
        return _ask()

    monkeypatch.setattr(drafting, "make_ask", fake_make_ask)
    monkeypatch.setattr(drafting.settings, "writing_models", "strong,weak")
    monkeypatch.setattr(drafting.settings, "letter_models", "strong")
    asyncio.run(drafting.draft_documents(JOB, profile, tmp_path / "docs", now=NOW, cv_yaml=HERE / "cv.yaml",
                                         voice_path=tmp_path / "voice.txt"))
    assert used == ["strong,weak", "strong"]


def test_with_tailoring_off_the_usual_cv_goes_untouched(tmp_path, profile, printed, monkeypatch) -> None:
    monkeypatch.setattr(drafting.settings, "tailor_cv", False)
    prompts: list[str] = []
    base = _ask()

    async def ask(prompt: str, temperature: float) -> str:
        prompts.append(prompt)
        return await base(prompt, temperature)

    docs = _draft(tmp_path, profile, ask)
    assert not any("tailor a CV" in p for p in prompts)  # no model call for the CV
    assert docs.cv_path.read_bytes() == b"%PDF original" and not docs.cv_tailored and not docs.fell_back
    assert docs.changes[0] == "CV unchanged" and docs.letter_pdf is not None
    assert len(printed) == 1  # only the letter is printed


def test_a_printed_tailored_cv_is_marked_tailored(tmp_path, profile, printed) -> None:
    assert _draft(tmp_path, profile, _ask()).cv_tailored
