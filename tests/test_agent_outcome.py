"""Outcomes that need the run's history: a submit without a confirmation is not a closed job.

Rheinmetall, 2026-12-04 (run 47391650410): the agent filled the form, pressed Submit, got a blank
page, opened an address it built itself, read 'Incorrect Site Identifier' and said JOB_CLOSED. The
job was marked closed although the application had probably gone out.
"""

from pathlib import Path

from src.applicant.adapters.agent_outcome import UNCONFIRMED_CODE, unconfirmed_reason

_FILLED = [{"navigate": {"url": "https://x"}}, {"input": {"index": 3, "text": "A"}, "interacted_element": None},
           {"upload_file": {"index": 9, "path": "cv.pdf"}}, {"click": {"index": 12}}]
_NOT_FILLED = [{"navigate": {"url": "https://x"}}, {"click": {"index": 4}}]


def test_the_agent_saying_it_is_unconfirmed_is_unconfirmed() -> None:
    reason = unconfirmed_reason(f"{UNCONFIRMED_CODE}: blank page after Submit", _NOT_FILLED)
    assert reason == "blank page after Submit"


def test_closed_after_filling_a_form_is_unconfirmed_not_closed() -> None:
    reason = unconfirmed_reason("JOB_CLOSED: 'Incorrect Site Identifier provided'", _FILLED)
    assert reason and "Incorrect Site Identifier" in reason


def test_closed_on_the_job_page_stays_closed() -> None:
    assert unconfirmed_reason("JOB_CLOSED: No longer accepting applications", _NOT_FILLED) is None


def test_other_outcomes_are_left_alone() -> None:
    assert unconfirmed_reason("APPLICATION_SUBMITTED", _FILLED) is None
    assert unconfirmed_reason("CAPTCHA_BLOCKED: puzzle", _FILLED) is None


def test_the_task_asks_to_say_so_instead_of_checking_a_typed_address() -> None:
    from src.applicant.adapters.agent_task import WORK_ORDER

    assert UNCONFIRMED_CODE in WORK_ORDER and "Never open an address you typed" in WORK_ORDER


def test_the_adapter_reads_unconfirmed_before_closed() -> None:
    src = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text("utf-8")
    assert src.index("unconfirmed_reason(") < src.index('if "job_closed" in result_text:')
