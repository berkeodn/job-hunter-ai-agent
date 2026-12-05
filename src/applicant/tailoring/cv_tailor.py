"""Tailor the owner's CV to one job with one model call: the model chooses, the owner's words stay.

The model returns a plan (new summary, which bullets to keep and in what order, small wording edits,
skill and project order). Every piece is checked against the CV (style.py) and falls back to the
original when a check fails. Companies, titles, dates, education and the header are never in the
plan, so they cannot change.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, ValidationError

from src.applicant.base import JobContext
from src.applicant.form_fill.llm import FormModelError
from src.untrusted_text import DATA_RULE, as_data, strip_injection

from .cv_data import CvDocument, Experience, Project, SkillGroup, cv_text
from .style import banned_found, close_edit, new_terms, numbers_not_in

logger = logging.getLogger(__name__)

Ask = Callable[[str, float], Awaitable[str]]
TEMPERATURE = 0.3
FAILED = ("tailoring failed",)
_MIN_BULLETS = 2
_MIN_PROJECTS = 2
_MAX_SUMMARY_WORDS = 70
_MAX_DESCRIPTION = 6000

_INSTRUCTIONS = """You tailor a CV to one job. The CV below is the candidate's own writing; keep it theirs.
Rules:
- Choose and order, do not write: pick the bullets that matter most for this job, most relevant first
  within each role. Do not invent bullets.
- An edit may only swap a few words of a bullet for the posting's term for the same thing the candidate
  already did. Never add a tool, number, employer or result that is not in the CV. Most bullets need no edit.
- Summary: 2-3 plain sentences, at most 60 words, only facts from the CV, aimed at this job. No "I am",
  no buzzwords (passionate, leverage, dynamic, results-driven, track record), no em dashes.
- Skills: order the groups and the items in each group by relevance. Use the exact names given.
- Projects: the most relevant first; keep at least 2.
- Write in English, whatever the posting's language.
Return JSON only:
{"summary": "...", "keep": ["bullet id", ...], "edits": {"bullet id": "edited text"},
 "skills": [{"group": "...", "items": ["..."]}], "projects": ["project id", ...]}"""


@dataclass(frozen=True)
class TailoredCv:
    document: CvDocument
    changes: tuple[str, ...]
    fell_back: bool


class _SkillPlan(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    group: str
    items: list[str] = []


class _Plan(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    summary: str = ""
    keep: list[str] = []
    edits: dict[str, str] = {}
    skills: list[_SkillPlan] = []
    projects: list[str] = []


def _cv_for_prompt(doc: CvDocument) -> str:
    lines = [f"SUMMARY: {doc.summary}", "EXPERIENCE:"]
    for exp in doc.experience:
        for role in exp.roles:
            lines.append(f"{role.title} at {exp.company} ({role.dates})")
            lines += [f"  [{b.id}] {b.text}" for b in role.bullets]
    lines.append("SKILLS:")
    lines += [f"  {g.group}: {', '.join(g.items)}" for g in doc.skills]
    lines.append("PROJECTS:")
    lines += [f"  [{p.id}] {p.name} ({p.stack}): {p.text}" for p in doc.projects]
    return "\n".join(lines)


def build_tailor_prompt(doc: CvDocument, job: JobContext) -> str:
    description, _ = strip_injection((job.description or "")[:_MAX_DESCRIPTION])
    posting = f"Title: {job.title}\nCompany: {job.company}\nLocation: {job.location}\n\n{description}"
    return (f"{_INSTRUCTIONS}\n\n{DATA_RULE}\n\nCV:\n{_cv_for_prompt(doc)}\n\n"
            f"{as_data('job_posting', posting)}")


def _passes(text: str, source: str) -> bool:
    return not (banned_found(text) or numbers_not_in(text, source) or new_terms(text, source))


def _checked_summary(doc: CvDocument, plan: _Plan, source: str) -> tuple[str, list[str]]:
    summary = " ".join(plan.summary.split())
    if not summary or summary == doc.summary:
        return doc.summary, []
    if len(summary.split()) <= _MAX_SUMMARY_WORDS and _passes(summary, source):
        return summary, ["summary rewritten"]
    return doc.summary, ["summary kept (check failed)"]


def _checked_edits(doc: CvDocument, plan: _Plan, source: str) -> tuple[dict[str, str], int]:
    originals = {b.id: b.text for e in doc.experience for r in e.roles for b in r.bullets}
    accepted = {bid: " ".join(text.split()) for bid, text in plan.edits.items()
                if bid in originals and text.strip() and " ".join(text.split()) != originals[bid]
                and close_edit(originals[bid], " ".join(text.split())) and _passes(text, source)}
    asked = sum(1 for bid, text in plan.edits.items() if bid in originals and " ".join(text.split()) != originals[bid])
    return accepted, asked - len(accepted)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _kept_ids(role_ids: list[str], keep: list[str]) -> list[str]:
    """The role's bullets in `keep` order, topped up with its first originals to the minimum."""
    kept = [bid for bid in keep if bid in role_ids]
    missing = max(0, min(_MIN_BULLETS, len(role_ids)) - len(kept))
    return kept + [bid for bid in role_ids if bid not in kept][:missing]


def _keep_order(doc: CvDocument, plan: _Plan) -> tuple[list[str], bool]:
    """The plan's known bullet ids in its order, or every bullet when it names none (True: a keep list was ignored)."""
    known = doc.bullet_ids()
    keep = [bid for bid in dict.fromkeys(plan.keep) if bid in known]
    return (keep, False) if keep else (known, bool(plan.keep))


def _ordered_experience(doc: CvDocument, keep: list[str], edits: dict[str, str]) -> tuple[tuple[Experience, ...], int]:
    moved = 0
    experience = []
    for exp in doc.experience:
        roles = []
        for role in exp.roles:
            by_id = {b.id: b for b in role.bullets}
            kept = _kept_ids(list(by_id), keep)
            moved += sum(a != b for a, b in zip([bid for bid in by_id if bid in kept], kept))
            bullets = tuple(by_id[bid].model_copy(update={"text": edits.get(bid, by_id[bid].text)}) for bid in kept)
            roles.append(role.model_copy(update={"bullets": bullets}))
        experience.append(exp.model_copy(update={"roles": tuple(roles)}))
    return tuple(experience), moved


def _ordered_skills(doc: CvDocument, plan: _Plan) -> tuple[SkillGroup, ...]:
    by_name = {g.group: g for g in doc.skills}
    planned = {p.group: p.items for p in plan.skills if p.group in by_name}
    names = list(planned) + [g.group for g in doc.skills if g.group not in planned]
    groups = []
    for name in names:
        original = by_name[name].items
        items = [i for i in dict.fromkeys(planned.get(name, [])) if i in original]
        groups.append(SkillGroup(group=name, items=tuple(items + [i for i in original if i not in items])))
    return tuple(groups)


def _ordered_projects(doc: CvDocument, plan: _Plan) -> tuple[Project, ...]:
    by_id = {p.id: p for p in doc.projects}
    chosen = [pid for pid in dict.fromkeys(plan.projects) if pid in by_id]
    if not chosen:
        return doc.projects
    missing = max(0, min(_MIN_PROJECTS, len(doc.projects)) - len(chosen))
    chosen += [p.id for p in doc.projects if p.id not in chosen][:missing]
    return tuple(by_id[pid] for pid in chosen)


def _clean_id(raw: str) -> str:
    """An id as the model may copy it from the prompt: " [acme-etl] " -> "acme-etl"."""
    text = raw.strip()
    return text[1:-1].strip() if len(text) > 1 and text[0] == "[" and text[-1] == "]" else text


def _clean_ids(plan: _Plan) -> _Plan:
    return plan.model_copy(update={"keep": [_clean_id(bid) for bid in plan.keep],
                                   "edits": {_clean_id(bid): text for bid, text in plan.edits.items()},
                                   "projects": [_clean_id(pid) for pid in plan.projects]})


def _parse(raw: str) -> _Plan | None:
    try:
        data = json.loads(raw)
        return _clean_ids(_Plan.model_validate(data)) if isinstance(data, dict) else None
    except (TypeError, ValueError, ValidationError):
        return None


def apply_plan(doc: CvDocument, raw: str) -> TailoredCv:
    """The CV after the model's plan, each piece checked; the original when the plan is unusable."""
    plan = _parse(raw)
    if plan is None:
        logger.warning("CV tailoring: the model's plan was not usable; original CV kept")
        return TailoredCv(doc, FAILED, fell_back=True)
    source = cv_text(doc)
    summary, notes = _checked_summary(doc, plan, source)
    edits, rejected = _checked_edits(doc, plan, source)
    keep, keep_ignored = _keep_order(doc, plan)
    experience, moved = _ordered_experience(doc, keep, edits)
    tailored = doc.model_copy(update={"summary": summary, "experience": experience,
                                      "skills": _ordered_skills(doc, plan), "projects": _ordered_projects(doc, plan)})
    dropped = len(doc.bullet_ids()) - len(tailored.bullet_ids())
    changes = [n for n in notes if n == "summary rewritten"]
    changes += [_plural(moved, "bullet") + " reordered"] if moved else []
    changes += [f"{len(edits)} reworded"] if edits else []
    changes += [f"{dropped} dropped"] if dropped else []
    changes += ["skills reordered"] if tailored.skills != doc.skills else []
    changes += ["projects reordered"] if tailored.projects != doc.projects else []
    changes += [n for n in notes if n != "summary rewritten"]
    changes += ["bullet choice ignored (unknown ids)"] if keep_ignored else []
    changes += [_plural(rejected, "edit") + " kept original"] if rejected else []
    return TailoredCv(tailored, tuple(changes), fell_back=False)


async def tailor_cv(doc: CvDocument, job: JobContext, ask: Ask) -> TailoredCv:
    """One model call; the original CV when no model answers."""
    try:
        raw = await ask(build_tailor_prompt(doc, job), TEMPERATURE)
    except FormModelError as exc:
        logger.warning("CV tailoring failed: %s", exc)
        return TailoredCv(doc, FAILED, fell_back=True)
    return apply_plan(doc, raw)
