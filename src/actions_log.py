"""Keep the owner out of the public GitHub Actions logs.

The repo is public (and forked), so anyone can read its workflow logs. A value written here as an
`::add-mask::` command prints as *** in the rest of the job's log, whoever logs it (our code,
browser-use's step lines, the model's own notes). The job's title, company and links are not
masked: the owner reads the log to see which job a run is applying to (owner, 2026-12-05).
"""

from __future__ import annotations

import itertools
import os
import sys
import unicodedata
from collections.abc import Iterable
from typing import Any, TextIO

from src import phone_number

# Shorter values would turn common words into *** in every line.
MIN_MASK_LENGTH = 3
_DOTLESS = str.maketrans({"ı": "i", "İ": "I"})
_ESCAPES = (("%", "%25"), ("\r", "%0D"), ("\n", "%0A"))
# A site may show a name with Turkish letters the profile spells in ASCII ("Oden" on LinkedIn as "Öden").
_TURKISH_LOOK_ALIKES = {"o": "ö", "u": "ü", "c": "ç", "s": "ş", "g": "ğ", "i": "ı",
                        "O": "Ö", "U": "Ü", "C": "Ç", "S": "Ş", "G": "Ğ", "I": "İ"}
# Past this many such letters a name gets only its ASCII and upper-case spellings (2^n variants).
_MAX_LOOK_ALIKES = 4


def _ascii(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.translate(_DOTLESS))
    return "".join(c for c in folded if not unicodedata.combining(c))


def _escape(value: str) -> str:
    for char, code in _ESCAPES:
        value = value.replace(char, code)
    return value


def mask_lines(values: Iterable[Any]) -> list[str]:
    """One `::add-mask::` line per distinct value, and one for its ASCII spelling ("Öden" -> "Oden")."""
    cleaned = (str(v).strip() for v in values if v is not None)
    spellings = (s for v in cleaned if len(v) >= MIN_MASK_LENGTH for s in (v, _ascii(v)))
    return [f"::add-mask::{_escape(s)}" for s in dict.fromkeys(spellings)]


def name_spellings(name: str) -> list[str]:
    """A name in ASCII, with Turkish letters for their ASCII look-alikes, and in upper case."""
    base = _ascii((name or "").strip())
    if not base:
        return []
    spots = [i for i, char in enumerate(base) if char in _TURKISH_LOOK_ALIKES]
    variants = [base]
    if len(spots) <= _MAX_LOOK_ALIKES:
        for picks in itertools.product((False, True), repeat=len(spots)):
            chars = list(base)
            for spot, turkish in zip(spots, picks):
                if turkish:
                    chars[spot] = _TURKISH_LOOK_ALIKES[chars[spot]]
            variants.append("".join(chars))
    return list(dict.fromkeys([*variants, *(v.upper() for v in variants)]))


def owner_values(profile: Any) -> list[str]:
    """What names the owner in a log line besides the decrypted profile: the phone in every spelling
    (it comes from a secret the model rewrites) and the names as sites show them."""
    names = (getattr(profile, key, "") for key in ("first_name", "last_name", "full_name"))
    return [*phone_number.spellings(getattr(profile, "phone", "")),
            *(spelling for name in names for spelling in name_spellings(name))]


def in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def emit_masks(values: Iterable[Any], out: TextIO | None = None) -> int:
    """Write the mask lines inside GitHub Actions (nothing elsewhere); how many were written."""
    if not in_actions():
        return 0
    stream = out or sys.stdout
    lines = mask_lines(values)
    for line in lines:
        stream.write(line + "\n")
    stream.flush()
    return len(lines)
