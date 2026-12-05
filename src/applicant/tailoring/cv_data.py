"""The owner's CV as data (private/cv.yaml): what tailoring may choose from, never add to.

Bullets and projects carry stable ids so a tailoring plan can name them. The models are frozen:
tailoring builds a new document instead of changing this one.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError


class CvDataError(Exception):
    """private/cv.yaml is missing or does not have the expected shape."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Contact(_Frozen):
    text: str
    link: str = ""


class Header(_Frozen):
    name: str
    headline: str
    contacts: tuple[Contact, ...]


class Bullet(_Frozen):
    id: str
    text: str


class Role(_Frozen):
    title: str
    dates: str
    bullets: tuple[Bullet, ...]


class Experience(_Frozen):
    company: str
    location: str
    roles: tuple[Role, ...]


class SkillGroup(_Frozen):
    group: str
    items: tuple[str, ...]


class Project(_Frozen):
    id: str
    name: str
    link: str = ""
    stack: str = ""
    text: str


class Education(_Frozen):
    school: str
    degree: str
    location: str
    details: str = ""
    dates: str


class CvDocument(_Frozen):
    header: Header
    summary: str
    experience: tuple[Experience, ...]
    skills: tuple[SkillGroup, ...]
    projects: tuple[Project, ...]
    education: tuple[Education, ...]
    certifications: tuple[str, ...] = ()
    languages: str = ""

    def bullet_ids(self) -> list[str]:
        return [b.id for e in self.experience for r in e.roles for b in r.bullets]


def _check_ids(doc: CvDocument) -> None:
    ids = doc.bullet_ids() + [p.id for p in doc.projects]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise CvDataError(f"cv.yaml: ids used more than once: {', '.join(repeated)}")


def load_cv(path: Path) -> CvDocument:
    """The CV in `path`; CvDataError when it is missing, not YAML, or not shaped like a CV."""
    if not path.is_file():
        raise CvDataError(f"cv.yaml not found: {path.name}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        doc = CvDocument.model_validate(data)
    except yaml.YAMLError as exc:
        raise CvDataError(f"cv.yaml is not valid YAML: {exc.__class__.__name__}") from exc
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in err["loc"]) for err in exc.errors()[:5])
        raise CvDataError(f"cv.yaml does not have the expected shape ({fields})") from exc
    _check_ids(doc)
    return doc


def cv_text(doc: CvDocument) -> str:
    """Every word of the CV in one string: the source facts are checked against."""
    parts = [doc.header.name, doc.header.headline, *(c.text for c in doc.header.contacts), doc.summary]
    for exp in doc.experience:
        parts += [exp.company, exp.location]
        for role in exp.roles:
            parts += [role.title, role.dates, *(b.text for b in role.bullets)]
    for group in doc.skills:
        parts += [group.group, *group.items]
    for project in doc.projects:
        parts += [project.name, project.stack, project.text]
    for school in doc.education:
        parts += [school.school, school.degree, school.location, school.details, school.dates]
    parts += [*doc.certifications, doc.languages]
    return "\n".join(p for p in parts if p)
