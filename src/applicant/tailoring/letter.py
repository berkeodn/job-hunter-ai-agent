"""A cover letter in the owner's voice: one call writes it, one edits it, code checks it.

The body has no greeting or sign-off (full_text adds them). When the edited letter still fails a
check, one more edit lists the problems; after that the application goes without a letter rather
than with a letter that reads like AI output or claims something the CV does not.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from src.applicant.base import ApplicantProfile, JobContext
from src.untrusted_text import DATA_RULE, as_data, strip_injection

from .cv_data import CvDocument, cv_text
from .cv_tailor import Ask
from .style import BANNED_PHRASES, banned_found, numbers_not_in

logger = logging.getLogger(__name__)

WRITE_TEMPERATURE = 0.7
EDIT_TEMPERATURE = 0.3
MIN_WORDS, MAX_WORDS = 220, 320   # what the prompt asks for
# A letter a little shorter than asked is still sent; only one under this is dropped (owner, 2026-12-03).
ACCEPT_MIN_WORDS = 150
MIN_PARAGRAPHS, MAX_PARAGRAPHS = 3, 4
_MAX_DESCRIPTION = 6000
# Legal forms dropped from the end of a company name ("Acme GmbH & Co. KG" -> "Acme"); a dot may follow
# any letter, so "sa" also covers "S.A." and "aş" covers "A.Ş.".
_LEGAL_FORMS = ("inc", "incorporated", "corp", "corporation", "co", "ltd", "limited", "llc", "llp", "lp", "plc",
                "pty", "pte", "gmbh", "mbh", "ag", "kg", "kgaa", "ug", "se", "bv", "nv", "sa", "sas", "sarl", "srl",
                "spa", "sl", "ab", "oy", "oyj", "as", "asa", "a/s", "aps", "aş", "şti", "kft", "sro")
_LEGAL_FORM = "|".join(r"\.?".join(map(re.escape, form)) for form in _LEGAL_FORMS)
# One legal form, note in brackets ("(Remote)") or run of punctuation at the end of the name.
_COMPANY_TAIL = re.compile(rf"(?i)(?:[\s,]+(?:{_LEGAL_FORM})\.?|\s*\([^()]*\)|\s*[^\w\s()+#]+)$")
_LETTER_OR_DIGIT = re.compile(r"[^\W_]")
_PLACEHOLDER = re.compile(r"\[[^\]]*\]|\{[^}]*\}|<[^>]+>")
_LIST_LINE = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")
# Only the salutation: up to its first , : or ! (at most 60 characters), or a short line of its own
# without sentence punctuation; the text after it stays. "Hi-Tech ..." and "Hiring ..." are no greeting.
_GREETING = re.compile(r"(?i)^\s*(?:dear|hello|hi|to whom)\b(?!-)(?:[^\n,:!]{0,60}[,:!]|[^\n,:!.?]{0,60}(?=\n))\s*")
_SIGN_OFF = re.compile(r"(?is)\n+\s*(kind regards|best regards|regards|best|sincerely|yours sincerely|thank you,)"
                       r"[,.!]?\s*(\n[^\n]{0,60})?\s*$")

_RUBRIC = f"""How the letter must read:
- {MIN_WORDS}-{MAX_WORDS} words, {MIN_PARAGRAPHS}-{MAX_PARAGRAPHS} short paragraphs separated by a blank line, no lists.
- No greeting and no sign-off: start with the first sentence, end with the last one.
- Opening: the role, and one specific reason tied to something in the posting (the product, the team, the problem).
- Middle: one or two concrete things the candidate did, taken from the CV. Use a number only if the CV has it.
- Why this company: a detail from the posting, not general praise.
- Close: one sentence on availability. Mention visa or relocation only if the posting raises it.
- Plain words, varied sentence length, contractions are fine. Sound like a person, not a template.
- Never use: {", ".join(p for p in BANNED_PHRASES if p != "—")}, and no em dashes.
- Never claim a tool, employer, number or result that is not in the CV.
- Name the company at least once. Write in English, whatever the posting's language.
Return JSON only: {{"body": "..."}}"""


@dataclass(frozen=True)
class Letter:
    body: str
    words: int


def _core_company(company: str) -> str:
    """The name without its legal forms, bracketed notes and trailing punctuation, never stripped to nothing;
    "" for an unknown company (no letter or digit at all, such as the pipeline's "?")."""
    name = " ".join((company or "").split())
    if not _LETTER_OR_DIGIT.search(name):
        return ""
    while (shorter := _COMPANY_TAIL.sub("", name).strip()) != name and _LETTER_OR_DIGIT.search(shorter):
        name = shorter
    return name


def _paragraphs(body: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", body or "") if p.strip()]


def letter_problems(body: str, company: str, source: str) -> list[str]:
    """What is wrong with a letter body, in a fixed order; [] when it passes."""
    problems = []
    banned = banned_found(body)
    words = len((body or "").split())
    paragraphs = len(_paragraphs(body))
    numbers = numbers_not_in(body, source)
    core = _core_company(company)
    problems += [f"banned: {', '.join(banned)}"] if banned else []
    problems += [f"words: {words} ({ACCEPT_MIN_WORDS}-{MAX_WORDS})"] if not ACCEPT_MIN_WORDS <= words <= MAX_WORDS else []
    problems += [f"paragraphs: {paragraphs} ({MIN_PARAGRAPHS}-{MAX_PARAGRAPHS})"] \
        if not MIN_PARAGRAPHS <= paragraphs <= MAX_PARAGRAPHS else []
    problems += [f"numbers not in CV: {', '.join(numbers)}"] if numbers else []
    problems += ["company name missing"] if core and core.lower() not in (body or "").lower() else []
    problems += ["placeholder left"] if _PLACEHOLDER.search(body or "") else []
    problems += ["list found"] if _LIST_LINE.search(body or "") else []
    return problems


def full_text(body: str, company: str, name: str) -> str:
    core = _core_company(company)
    greeting = f"Dear {core} team," if core else "Dear Hiring Team,"
    return f"{greeting}\n\n{body.strip()}\n\nKind regards,\n{name}"


def _situation(profile: ApplicantProfile) -> str:
    facts = {"Lives in": profile.location, "Notice period": profile.notice_period,
             "Willing to relocate": profile.willing_to_relocate, "Work authorization": profile.work_authorization}
    return "\n".join(f"- {key}: {value}" for key, value in facts.items() if value)


def _posting(job: JobContext) -> str:
    description, _ = strip_injection((job.description or "")[:_MAX_DESCRIPTION])
    return as_data("job_posting", f"Title: {job.title}\nCompany: {job.company}\nLocation: {job.location}\n\n"
                                  f"{description}")


def build_write_prompt(doc: CvDocument, profile: ApplicantProfile, job: JobContext, voice: str = "") -> str:
    tone = (f"\nA sample of the candidate's own writing, for tone only (never quote it):\n{voice.strip()}\n"
            if voice.strip() else "")
    return (f"Write the body of a cover letter from {doc.header.name} for the job below.\n{_RUBRIC}\n\n"
            f"{DATA_RULE}\n\nCANDIDATE CV:\n{cv_text(doc)}\n\nCANDIDATE SITUATION:\n{_situation(profile)}\n"
            f"{tone}\n{_posting(job)}")


def build_edit_prompt(doc: CvDocument, job: JobContext, draft: str, problems: list[str], *,
                      situation: str = "") -> str:
    fix = ("\nThis draft has these problems; fix every one:\n" + "\n".join(f"- {p}" for p in problems)
           if problems else "")
    facts = f"CANDIDATE SITUATION:\n{situation}\n\n" if situation else ""
    return (f"Edit this cover letter body so it meets every rule below. Keep what is good; cut anything that "
            f"sounds generic or like AI output; keep only facts from the CV and the candidate situation."
            f"\n{_RUBRIC}\n{fix}\n\n{DATA_RULE}\n\nCANDIDATE CV:\n{cv_text(doc)}\n\n{facts}{_posting(job)}"
            f"\n\nDRAFT:\n{draft}")


def _body(raw: str) -> str:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    body = data.get("body") if isinstance(data, dict) else None
    if not isinstance(body, str):
        return ""
    return _SIGN_OFF.sub("", _GREETING.sub("", body.strip().replace("\r\n", "\n"), count=1)).strip()


async def write_letter(doc: CvDocument, profile: ApplicantProfile, job: JobContext, ask: Ask,
                       voice: str = "") -> Letter | None:
    """Write, edit, check; one more edit when a check fails; None when it still fails. A model that does
    not answer raises FormModelError: the caller decides whether to try again later."""
    situation = _situation(profile)
    source = f"{cv_text(doc)}\n{situation}"   # the write prompt shows both, so numbers may come from either
    draft = _body(await ask(build_write_prompt(doc, profile, job, voice), WRITE_TEMPERATURE))
    body = _body(await ask(build_edit_prompt(doc, job, draft, [], situation=situation), EDIT_TEMPERATURE))
    problems = letter_problems(body, job.company, source)
    if problems:
        logger.info("Cover letter check failed, one more edit: %s", "; ".join(problems))
        body = _body(await ask(build_edit_prompt(doc, job, body, problems, situation=situation), EDIT_TEMPERATURE))
        problems = letter_problems(body, job.company, source)
    if problems:
        logger.warning("Cover letter dropped after one retry: %s", "; ".join(problems))
        return None
    return Letter(body=body, words=len(body.split()))
