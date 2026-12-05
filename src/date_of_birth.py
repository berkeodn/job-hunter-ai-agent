"""The date of birth in the formats application forms ask for.

The browser agent only sees the date as a placeholder, so it cannot reformat it: each format is its
own private value. The stored value is day first (DD/MM/YYYY); a year-first date and a month-first
date whose day is over 12 are read too. Day and month alone are not offered: values that short would
be hidden everywhere they appear in page text.
"""

from __future__ import annotations

import re
from datetime import date

_YEAR_FIRST = re.compile(r"^(\d{4})[./-](\d{1,2})[./-](\d{1,2})$")
_YEAR_LAST = re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")


def _parse(raw: str) -> date | None:
    year_first = _YEAR_FIRST.match(raw)
    if year_first:
        year, month, day = (int(part) for part in year_first.groups())
    else:
        year_last = _YEAR_LAST.match(raw)
        if not year_last:
            return None
        first, second, year = (int(part) for part in year_last.groups())
        day, month = (second, first) if second > 12 >= first else (first, second)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def age_on(raw: str | None, today: date) -> int | None:
    """Whole years from the date of birth to `today`; None when the date does not read clearly."""
    born = _parse((raw or "").strip())
    if born is None:
        return None
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def date_of_birth_formats(raw: str | None) -> dict[str, str]:
    """Format name -> value. "" is the stored value; the others exist only when the date reads clearly."""
    stored = (raw or "").strip()
    if not stored:
        return {}
    born = _parse(stored)
    if born is None:
        return {"": stored}
    return {
        "": stored,
        "iso": born.isoformat(),
        "dmy": born.strftime("%d/%m/%Y"),
        "dmy_dots": born.strftime("%d.%m.%Y"),
        "mdy": born.strftime("%m/%d/%Y"),
        "long": f"{born.day} {_MONTHS[born.month - 1]} {born.year}",
    }
