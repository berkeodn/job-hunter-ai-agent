"""The owner's phone number: the profile keeps a Turkish number, often with a leading 0.

Forms want the national digits next to a +90 picker, or the number with +90 in one box; the public
logs must hide it in every spelling a model or a form may write (src/actions_log.py).
"""

from __future__ import annotations

import re

TURKEY_CODE = "90"
_NATIONAL_LENGTH = 10  # 5xx xxx xx xx


def national_number(phone: str) -> str:
    """'0555 000 11 22', '+90 555...', '90555...' -> '5550001122'; a foreign '+44 ...' stays as written."""
    text = (phone or "").strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("+") and not digits.startswith(TURKEY_CODE):
        return text
    if digits.startswith(TURKEY_CODE) and len(digits) == len(TURKEY_CODE) + _NATIONAL_LENGTH:
        digits = digits[len(TURKEY_CODE):]
    return digits.lstrip("0")


def international_number(phone: str) -> str:
    """The number with the country code: '+90 5550001122' (a foreign number as written)."""
    national = national_number(phone)
    if not national or national.startswith("+"):
        return national
    return f"+{TURKEY_CODE} {national}"


def spellings(phone: str) -> list[str]:
    """Every way the number may be written: as stored, national, with 0 or +90, grouped 3-3-2-2."""
    raw = (phone or "").strip()
    national = national_number(raw)
    if not national:
        return []
    if national.startswith("+"):
        return list(dict.fromkeys([raw, re.sub(r"\D", "", raw)]))
    a, b, c, d = national[:3], national[3:6], national[6:8], national[8:]
    spaced = " ".join(part for part in (a, b, c, d) if part)
    code = f"+{TURKEY_CODE}"
    forms = [raw, national, "0" + national, TURKEY_CODE + national, code + national, f"{code} {national}",
             spaced, "0" + spaced, f"{code} {spaced}", f"({a}) {b} {c} {d}".strip(), "-".join((a, b, c, d)),
             "0" + "-".join((a, b, c, d))]
    return list(dict.fromkeys(form for form in forms if form))
