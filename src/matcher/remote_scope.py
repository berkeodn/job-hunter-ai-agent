"""Whether a remote posting takes people who live in Türkiye, read from its own words.

The scorer labels a job "remote_ok" when it is remote and the employer hires from Türkiye, Europe
or anywhere. Of its 31 such labels from 2026-12-03 to 12-07, 4 postings said so, 6 limited the
role to another place (UK applicants, US W2 payroll, "based in the European Union", an AMER title)
and 21 named Europe or no place at all. The job boards' own location ("Anywhere in the
World" on weworkremotely) was no better: it came with a Stripe AMER role and a US Eastern hours one.

So the label stays only when the text opens the role to Türkiye, worldwide or EMEA; a text that
names other places only makes it "not eligible"; Europe (which may or may not take in Türkiye) and
silence leave it unclear (owner, 2026-12-07: "yanlış bilgi olmasın").

Phrases that limit a role (a lead such as "interested in applicants", "remote within", "this role is
based") are read with the places after them. Phrases that only mention a place ("for candidates in
the United States, the salary range is ...") count when they open the role, never to limit it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from enum import Enum

# Jobs from this source were searched for with country=Turkey: the API returns jobs open to
# Türkiye or to anywhere.
SEARCHED_FOR_TURKEY = frozenset({"himalayas"})


class Scope(Enum):
    OPEN = "open"          # names Türkiye, worldwide or EMEA
    MAYBE = "maybe"        # names Europe, the Middle East or Asia: may or may not take in Türkiye
    CLOSED = "closed"      # names only other places
    SILENT = "silent"      # names no place


_TURKEY = re.compile(r"(?i)\b(turkey|türkiye|turkiye|istanbul|ankara|izmir)\b")
_WORLD = re.compile(
    r"(?i)\b(worldwide|world-wide|globally|around the world|all over the world|anywhere in the world"
    r"|(any|every) (country|location)(?!\s+(in|within|across)\b)|all countries(?!\s+(in|within|across)\b)"
    r"|(?-i:EMEA))\b"
)
_MAYBE = re.compile(r"(?i)\b(europe|middle east|mena|asia(?![- ]pacific))\b")
_ELSEWHERE = re.compile(
    r"(?<![\w.])(?-i:U\.S\.|U\.K\.|E\.U\.)"
    r"|\b(?-i:US|USA|UK|EU|EEA|AMER|AMERICAS|APAC|LATAM)\b"
    r"|(?i:\b(united states|united kingdom|britain|european union|european economic area|north america"
    r"|south america|latin america|asia[- ]pacific|canada|mexico|brazil|argentina|colombia|australia"
    r"|new zealand|germany|netherlands|ireland|switzerland|france|spain|sweden|denmark|norway|finland"
    r"|poland|portugal|italy|austria|belgium|singapore|india|israel|japan|philippines|south africa"
    r"|united arab emirates|uae)\b)"
)

_WHO = r"(applicants|applications|candidates|people|residents|individuals|those|talent|engineers)"
_WHERE_NEXT = r"(based\s+|located\s+|living\s+|residing\s+)?(?=(anywhere\s+)?(in|from|within|across)\s)"
# Leads that limit (or open) a role; the places come right after.
_LIMITING_LEADS = tuple(re.compile(p, re.I) for p in (
    rf"\b(open|available|limited|restricted)\s+(only\s+)?to\s+{_WHO}\s+(who\s+are\s+)?(currently\s+)?{_WHERE_NEXT}",
    rf"\b(hire|hiring|recruit|recruiting|accept|accepting|consider|considering|welcome|welcoming|interested\s+in)"
    rf"\s+(only\s+)?({_WHO}\s+)?(who\s+are\s+)?(currently\s+)?{_WHERE_NEXT}",
    r"\b(applicants|candidates|you)\s+(must|should|need\s+to|will\s+need\s+to)\s+(be\s+)?(currently\s+)?"
    r"(based|located|living|residing|reside|live)\s+(?=(in|within)\s)",
    r"\b(role|position|job|opportunity)\s+(is\s+|can\s+be\s+|will\s+be\s+)?(based|located)\s+(remotely\s+)?"
    r"(?=(in|within)\s)",
    r"\bremote(ly)?\s*([-–—:,]\s*)?(only\s+)?(?=(in|within|from|across)\s)",
    r"\b(right|authori[sz]ed|authori[sz]ation|eligible|permit)\s+to\s+work\s+(?=(in|within)\s)",
))
_MENTION_LEAD = re.compile(
    r"\b((applicants|candidates)\s+(?=(from|in|based\s+in|located\s+in)\s)|apply\s+(?=from\s))", re.I)
# "Remote (Europe or US East Coast)", "Remote - Worldwide"; not "Headquarters: Remote - US".
_REMOTE_BRACKET = re.compile(r"\bremote\s*\(([^)]{1,80})\)", re.I)
_REMOTE_DASH = re.compile(r"\bremote\s*[-–—|:]\s*(?=(?-i:[A-Z]))", re.I)
_HEADQUARTERS = re.compile(r"(?i)headquarters:?\s*$")
# "Based in the European Union and available ..." opening a sentence, unless it is about the company.
_SENTENCE_BASED = re.compile(r"(?:^|[.!?\n•·|]\s*)based\s+in\s+", re.I)
_ABOUT_US = re.compile(r"(?i)\b(we|our|us)\b")
_GLOBAL_ROLE = re.compile(
    r"(?i)\b(global(ly)?|worldwide)\s*(,\s*|and\s+)*(fully\s+|100%\s+)?remote\s+(role|position|job|opportunity)\b")
_US_PAYROLL = re.compile(r"\bW-?2\b")
_TURKEY_EXCLUDED = re.compile(
    r"(?i)\b(except|excluding|other than|with the exception of|but not|outside( of)?)\b[^.;\n]{0,60}"
    r"\b(turkey|türkiye|turkiye)\b")
# A sentence ends at ".", ";", "!", "?", a line break or "|", but not at the dots of "U.S.".
_SPAN_END = re.compile(r"(?<!\b[A-Z])\.(\s|$)|[;!?\n|]")
_SPAN_CHARS = 90


def _clip(text: str) -> str:
    """The words after a lead, up to the end of their sentence."""
    text = text[:_SPAN_CHARS]
    end = _SPAN_END.search(text)
    return text[:end.start()] if end else text


def _scope(words: str) -> Scope:
    if _TURKEY.search(words) or _WORLD.search(words):
        return Scope.OPEN
    if _MAYBE.search(words):
        return Scope.MAYBE
    return Scope.CLOSED if _ELSEWHERE.search(words) else Scope.SILENT


def _limiting_places(text: str) -> Iterator[str]:
    for lead in _LIMITING_LEADS:
        for match in lead.finditer(text):
            yield _clip(text[match.end():])
    for match in _REMOTE_BRACKET.finditer(text):
        yield match.group(1)
    for match in _REMOTE_DASH.finditer(text):
        if not _HEADQUARTERS.search(text[max(0, match.start() - 16):match.start()]):
            yield _clip(text[match.end():])
    for match in _SENTENCE_BASED.finditer(text):
        sentence = _clip(text[match.end():])
        if not _ABOUT_US.search(sentence):
            yield sentence


def _mentioned_places(text: str) -> Iterator[str]:
    for match in _MENTION_LEAD.finditer(text):
        yield _clip(text[match.end():])


def remote_scope(title: str, description: str, *, source: str = "") -> bool | None:
    """True if the posting opens the remote role to someone living in Türkiye, False if it limits
    it to other places, None if it does not say (or says only Europe)."""
    text = description or ""
    limits = {_scope(words) for words in _limiting_places(text)} | {_scope(title or "")}
    if _US_PAYROLL.search(text) or _TURKEY_EXCLUDED.search(text) or Scope.CLOSED in limits:
        return False
    if (Scope.OPEN in limits or _GLOBAL_ROLE.search(text)
            or any(_scope(words) is Scope.OPEN for words in _mentioned_places(text))):
        return True
    if Scope.MAYBE in limits:
        return None
    return True if source in SEARCHED_FOR_TURKEY else None
