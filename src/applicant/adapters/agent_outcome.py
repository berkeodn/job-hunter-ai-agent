"""Final outcomes of the apply agent that need the run's history to be read right.

A run that pressed Submit and then saw no confirmation may have sent the application: it must not be
marked closed (that hides it) nor failed (Retry would apply twice). It becomes `unconfirmed`, and the
owner is told to check their email. Rheinmetall, 2026-12-04: the agent filled the form, pressed
Submit, got a blank page, opened an address it built itself, read 'Incorrect Site Identifier' and
reported JOB_CLOSED.
"""

from __future__ import annotations

from typing import Any

UNCONFIRMED_CODE = "SUBMITTED_UNCONFIRMED"
_CLOSED_CODE = "JOB_CLOSED"
# Actions that put the applicant's answers into a form. JOB_CLOSED is for the job page, before any.
_FILLING = frozenset({"input", "upload_file", "pick_from_list", "select_dropdown", "fill_text_field",
                      "native_select", "set_form_value"})


def filled_a_form(actions: list[dict[str, Any]]) -> bool:
    return any(name in _FILLING for action in actions for name in action)


def _after(code: str, text: str) -> str:
    return text.split(f"{code}:", 1)[1].strip()[:200] if f"{code}:" in text else text.strip()[:200]


def unconfirmed_reason(final_text: str, actions: list[dict[str, Any]]) -> str | None:
    """Why the application may be sent without a confirmation seen; None when it is some other outcome."""
    if UNCONFIRMED_CODE in final_text:
        return _after(UNCONFIRMED_CODE, final_text)
    if _CLOSED_CODE in final_text and filled_a_form(actions):
        return f"reported closed after filling the form: {_after(_CLOSED_CODE, final_text)}"
    return None


def model_actions(history: Any) -> list[dict[str, Any]]:
    """The run's actions (browser-use AgentHistoryList.model_actions); [] when they cannot be read."""
    try:
        return [a for a in history.model_actions() if isinstance(a, dict)]
    except Exception:  # noqa: BLE001 - only a hint for reading the outcome
        return []
