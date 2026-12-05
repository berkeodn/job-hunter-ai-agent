"""Checks that keep tailored text the owner's: no stock AI phrasing, no number or tool the CV lacks,
and bullet edits that stay close to the original sentence."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

BANNED_PHRASES: tuple[str, ...] = (
    "excited", "thrilled", "passionate", "leverage", "leveraging", "spearheaded", "delve", "dynamic",
    "fast-paced", "synergy", "cutting-edge", "i am confident", "testament", "tapestry", "embark",
    "journey", "align with", "aligns with", "resonate", "unique opportunity", "great fit", "perfect fit",
    "i am writing to", "look no further", "track record", "results-driven", "proven ability",
    "hit the ground running", "—",
)
_BANNED_RES = tuple(
    (phrase, re.compile(re.escape(phrase)) if not phrase[0].isalpha()
     else re.compile(r"(?<![\w-])" + r"\s+".join(map(re.escape, phrase.split())) + r"(?![\w-])", re.I))
    for phrase in BANNED_PHRASES
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*(?:[KMBkmb]\b|%)?\+?")
_SENTENCE = re.compile(r"(?<=[.!?:])\s+|\n+")
_TOKEN = re.compile(r"(?<!\w)[A-Za-z][\w+#./-]*")
_SYMBOLS = frozenset("+#./")
_MIN_RATIO = 0.75
_MAX_LENGTH_CHANGE = 0.30


def banned_found(text: str) -> list[str]:
    """The banned phrases in `text`, in BANNED_PHRASES order."""
    return [phrase for phrase, pattern in _BANNED_RES if pattern.search(text or "")]


def _numbers(text: str) -> list[str]:
    return [n.rstrip("+") for n in _NUMBER.findall(text or "")]


def numbers_not_in(text: str, source: str) -> list[str]:
    """Numbers in `text` that `source` does not have (a trailing "+" does not count)."""
    known = set(_numbers(source))
    return list(dict.fromkeys(n for n in _numbers(text) if n not in known))


def _is_term(token: str, first_in_sentence: bool) -> bool:
    if token == "I":
        return False
    capital_inside = any(c.isupper() for c in token[1:])
    marked = any(c.isdigit() or c in _SYMBOLS for c in token)
    return capital_inside or marked or (token[0].isupper() and not first_in_sentence)


def _known(token: str, source: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(token.lower())}(?!\w)", source) is not None


def new_terms(text: str, source: str) -> list[str]:
    """Technology-like tokens in `text` that never appear in `source` (case-insensitive)."""
    lowered = (source or "").lower()
    found: list[str] = []
    for sentence in _SENTENCE.split(text or ""):
        for index, match in enumerate(_TOKEN.finditer(sentence)):
            token = match.group().rstrip(".-/")
            if token and _is_term(token, index == 0) and not _known(token, lowered):
                found.append(token)
    return list(dict.fromkeys(found))


def close_edit(original: str, edited: str) -> bool:
    """True when `edited` keeps most of `original`: similarity >= 0.75, length within 30%."""
    if not original or not edited:
        return False
    length_ok = abs(len(edited) - len(original)) <= _MAX_LENGTH_CHANGE * len(original)
    return length_ok and SequenceMatcher(None, original, edited).ratio() >= _MIN_RATIO
