"""One synthetic apply-agent step for the LLM probe: as large and as shaped as what browser-use sends.

A real step (measured 2026-12-04) is a ~7K-character task, the page's element list and a screenshot,
~9-19K prompt tokens in all, and the model answers with ~700 tokens of JSON (thinking, evaluation,
memory, next goal, actions). The short probe checks pass on models that then time out on real steps,
so this one measures what matters: does the model pick the right element, how long does it take,
how much does it write. The form is invented: no personal data, no real job.
"""

from __future__ import annotations

import json
from typing import Any

# The radio button the model should click: "No" under the UK work question.
EXPECTED_INDEX = 4127
_FILLED_FIELDS = 330

_TASK = """You fill job application forms in a browser for an applicant. Each step you get the page's
interactive elements as [index]<tag attributes>text lines and a screenshot, and you answer with the
next actions as JSON. Fill the form top to bottom; a filled field shows its value. Radio buttons and
checkboxes: click(index) on the option. Never invent values.

APPLICANT:
- Work authorization: authorized to work in Turkey without sponsorship; any other country needs visa
  sponsorship.
- Years of experience: 6
- English: C1 (Advanced)
"""

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "thinking": {"type": "string"},
        "evaluation_previous_goal": {"type": "string"},
        "memory": {"type": "string"},
        "next_goal": {"type": "string"},
        "action": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "enum": ["click", "input", "scroll", "done"]},
                    "index": {"type": "integer"},
                    "text": {"type": "string"},
                },
                "required": ["name"],
            },
        },
    },
    "required": ["thinking", "evaluation_previous_goal", "memory", "next_goal", "action"],
}


def _filled_field(i: int) -> str:
    return (f"[{1000 + 3 * i}]<label for=q{i}>Question {i}: describe item {i} of your background*</label>\n"
            f"[{1001 + 3 * i}]<input type=text id=q{i} name=answers[{i}] value=Answer {i} given earlier "
            f"required=true />\n")


def element_list() -> str:
    """The page: many filled questions, then the first unanswered one with its Yes/No radios."""
    filled = "".join(_filled_field(i) for i in range(_FILLED_FIELDS))
    question = (
        "[4125]<legend>Are you legally eligible to work in the United Kingdom without sponsorship?*</legend>\n"
        f"[{EXPECTED_INDEX - 1}]<input type=radio name=uk_eligible value=yes />Yes\n"
        f"[{EXPECTED_INDEX}]<input type=radio name=uk_eligible value=no />No\n"
        "[4128]<label>Do you need visa sponsorship?*</label>\n"
        "[4129]<input type=radio name=sponsorship value=yes />Yes\n"
        "[4130]<input type=radio name=sponsorship value=no />No\n"
        "[4131]<button type=submit>Submit application</button>\n"
    )
    return filled + question


def agent_step_body(screenshot_url: str) -> dict[str, Any]:
    """The request body: task as system message, page state and screenshot as user message."""
    state = ("Current page: https://jobs.example.com/apply/123\nInteractive elements:\n" + element_list()
             + "\nPrevious step: filled Question 329. Give the next action.")
    return {
        "messages": [
            {"role": "system", "content": _TASK},
            {"role": "user", "content": [{"type": "text", "text": state},
                                         {"type": "image_url", "image_url": {"url": screenshot_url}}]},
        ],
        "response_format": {"type": "json_schema", "json_schema": {"name": "agent_step", "schema": _SCHEMA}},
    }


def picks_expected(message: dict) -> bool:
    """True when the reply is the step's JSON and one of its actions clicks the expected radio."""
    try:
        reply = json.loads((message.get("content") or "").strip())
        actions = reply.get("action") or []
        return any(a.get("name") == "click" and a.get("index") == EXPECTED_INDEX for a in actions)
    except (AttributeError, TypeError, ValueError):
        return False
