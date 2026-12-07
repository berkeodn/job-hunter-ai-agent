"""Outcomes that need the run's history: a submit without a confirmation is not a closed job.

Rheinmetall, 2026-12-04 (run 47391650410): the agent filled the form, pressed Submit, got a blank
page, opened an address it built itself, read 'Incorrect Site Identifier' and said JOB_CLOSED. The
job was marked closed although the application had probably gone out.
"""

from pathlib import Path

import pytest

from src.applicant.adapters.agent_outcome import (
    UNCONFIRMED_CODE,
    agent_success,
    unconfirmed_reason,
    unknown_outcome_message,
)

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


VOLO = ("APPLICATION_BLOCKED_EMAIL_VERIFICATION: Greenhouse requested an 8-character verification code sent "
        "to the applicant's email to submit the application.")


@pytest.mark.parametrize("said_success", [False, None])
def test_a_report_without_a_known_code_is_a_failure(said_success: bool | None) -> None:
    # VOLO Health, 2026-12-07: done(success=False) with a code of the agent's own went to Telegram as applied.
    message = unknown_outcome_message(VOLO, said_success)
    assert message.startswith("APPLICATION_BLOCKED_EMAIL_VERIFICATION") and not message.startswith("unconfirmed:")


def test_a_success_without_the_submitted_code_is_unconfirmed() -> None:
    # It may have gone out: no "applied" claim, and no Retry that could apply twice.
    message = unknown_outcome_message("Application submitted successfully!", True)
    assert message == "unconfirmed: the agent reported success without APPLICATION_SUBMITTED: " \
                      "Application submitted successfully!"


class _History:
    def __init__(self, success: bool | None = None, broken: bool = False) -> None:
        self._success, self._broken = success, broken

    def is_successful(self) -> bool | None:
        if self._broken:
            raise RuntimeError("no history")
        return self._success


def test_agent_success_reads_the_done_flag() -> None:
    assert agent_success(_History(True)) is True
    assert agent_success(_History(False)) is False
    assert agent_success(_History(None)) is None
    assert agent_success(_History(broken=True)) is None
    assert agent_success(None) is None


def test_the_adapter_no_longer_guesses_success_from_words() -> None:
    src = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text("utf-8")
    assert "is_success = not any(" not in src and "unknown_outcome_message(" in src
