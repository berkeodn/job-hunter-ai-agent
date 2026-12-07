"""Checks the scorer's eligibility label against the posting text.

The model labels a job abroad "relocation_visa" when the candidate needs a visa, not only when
the posting offers one: on 2026-12-03, 16 of 26 such labels had no word about it in the text.
So the text decides between "relocation_visa" and "relocation_unclear", and a text that rules
sponsorship out makes a job that needs a visa "not_eligible". A "remote_ok" job keeps its label
only when the text opens the role to Türkiye (remote_scope); otherwise it becomes
"remote_unclear", or "not_eligible" when the text limits the role to other places.
"""

from __future__ import annotations

import re

from src.matcher.remote_scope import remote_scope
from src.sources.filters import visa_signal

# Labels of jobs the candidate can only take with a visa (remote and Türkiye jobs need none).
_NEEDS_VISA = frozenset({"relocation_visa", "relocation_unclear"})
# Labels of jobs the candidate can take: only these fill a country's matches for the day.
TAKEABLE = frozenset({"relocation_visa", "remote_ok", "turkey"})
# A remote job whose posting does not say it takes people in Türkiye. Set here, never by the model.
REMOTE_UNCLEAR = "remote_unclear"

_RELOCATION_OFFER = re.compile(
    r"(?i)(relocation (support|assistance|package|bonus|allowance|budget|stipend|help|benefits?)"
    r"|relocation (is |will be )?(offered|provided|available|supported|covered|paid)"
    r"|relocation paid: yes"
    r"|\b(offer|offers|provide|provides|support|supports|cover|covers|help with|assist with)"
    r" (your |with |full |the )?relocation)"
)
_RELOCATION_DENIED = re.compile(
    r"(?i)(\bno relocation"
    r"|relocation (is |will )?not (be )?(offered|provided|available|supported|covered|paid)"
    r"|\b(not|unable to) (offer|provide|support|cover) relocation"
    r"|relocation paid: no)"
)


def support_offered(text: str) -> bool | None:
    """True if the text offers visa sponsorship or relocation help, False if it rules sponsorship
    out, None if it says neither."""
    visa = visa_signal(text or "")
    if visa is not None:
        return visa
    if _RELOCATION_OFFER.search(text or "") and not _RELOCATION_DENIED.search(text or ""):
        return True
    return None


def _check_remote(score: int, description: str, *, max_score: int, title: str, source: str) -> tuple[str, int]:
    scope = remote_scope(title, description, source=source)
    if scope is True:
        return "remote_ok", score
    if scope is None:
        return REMOTE_UNCLEAR, score
    if support_offered(description):         # limited to a country that sponsors the move
        return "relocation_visa", score
    return "not_eligible", min(score, max_score)


def check_eligibility(eligibility: str, score: int, description: str, *, max_score: int,
                      title: str = "", source: str = "") -> tuple[str, int]:
    """(label, score) after checking the scorer's label against what the posting says;
    `max_score` caps a job that is not eligible."""
    if eligibility == "remote_ok":
        return _check_remote(score, description, max_score=max_score, title=title, source=source)
    if eligibility not in _NEEDS_VISA:
        return eligibility, score
    offered = support_offered(description)
    if offered is False:
        return "not_eligible", min(score, max_score)
    return ("relocation_visa" if offered else "relocation_unclear"), score
