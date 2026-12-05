"""Sources whose jobs the apply bot cannot take, and why (shown to the user instead of an Apply).

The bot never creates accounts or signs in anywhere but LinkedIn, so a board that shows the
application only to its members is the user's to apply on. Checked 2026-12-03 in a browser.
"""

from __future__ import annotations

_BLOCKERS: dict[str, str] = {
    "hn": "Hacker News comments have no application form: follow the contact in the post",
    "weworkremotely": "We Work Remotely shows the application only to signed-in members",
    "landingjobs": "Landing.jobs asks you to sign up before applying",
    "relocateme": "Relocate.me asks you to sign in before applying",
    "bayt": "Bayt asks you to sign in before applying",
}


def auto_apply_blocker(source: str | None) -> str | None:
    """Why the bot cannot apply to this source's jobs, or None when it can try."""
    return _BLOCKERS.get(source or "")
