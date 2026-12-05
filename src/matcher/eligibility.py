"""Checks the scorer's eligibility label against the posting text.

The model labels a job abroad "relocation_visa" when the candidate needs a visa, not only when
the posting offers one: on 2026-12-03, 16 of 26 such labels had no word about it in the text.
So the text decides between "relocation_visa" and "relocation_unclear", and a text that rules
sponsorship out makes a job that needs a visa "not_eligible".
"""

from __future__ import annotations

import re

from src.sources.filters import visa_signal

# Labels of jobs the candidate can only take with a visa (remote and Türkiye jobs need none).
_NEEDS_VISA = frozenset({"relocation_visa", "relocation_unclear"})
# Labels of jobs the candidate can take: only these fill a country's matches for the day.
TAKEABLE = frozenset({"relocation_visa", "remote_ok", "turkey"})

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


def check_eligibility(eligibility: str, score: int, description: str, *, max_score: int) -> tuple[str, int]:
    """(label, score) after checking a job that needs a visa against what its text says;
    `max_score` caps a job that is not eligible."""
    if eligibility not in _NEEDS_VISA:
        return eligibility, score
    offered = support_offered(description)
    if offered is False:
        return "not_eligible", min(score, max_score)
    return ("relocation_visa" if offered else "relocation_unclear"), score
