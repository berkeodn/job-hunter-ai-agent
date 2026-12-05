"""CV and cover letter as HTML in the owner's CV layout, printed to A4 PDF by Playwright Chromium.

Every value is HTML-escaped. A tailored CV must fit `max_pages`: the lowest-ranked bullet (the last
one of the role with the most bullets) and then the last project are dropped until it does.
"""

from __future__ import annotations

import base64
import re
from datetime import date
from functools import lru_cache
from html import escape
from pathlib import Path

from .cv_data import CvDocument, Header

_HERE = Path(__file__).parent
_FONTS = (("Spectral-Regular.ttf", 400), ("Spectral-SemiBold.ttf", 600))
_PAGE = re.compile(rb"/Type\s*/Page(?![s\w])")
_MIN_BULLETS = 2
_MIN_PROJECTS = 2


@lru_cache(maxsize=1)
def _style() -> str:
    faces = []
    for name, weight in _FONTS:
        data = base64.b64encode((_HERE / "fonts" / name).read_bytes()).decode("ascii")
        faces.append(f'@font-face {{ font-family: "Spectral"; font-weight: {weight}; '
                     f'src: url(data:font/ttf;base64,{data}) format("truetype"); }}')
    return "\n".join(faces) + "\n" + (_HERE / "templates" / "cv.css").read_text(encoding="utf-8")


def _page(body: str, css_class: str = "") -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>{_style()}</style></head>'
            f'<body class="{css_class}">{body}</body></html>')


def _link(text: str, href: str, bold: bool = False) -> str:
    inner = f"<b>{escape(text)}</b>" if bold else escape(text)
    return f'<a href="{escape(href, quote=True)}">{inner}</a>' if href else inner


def _header(header: Header) -> str:
    contacts = " &bull; ".join(_link(c.text, c.link) for c in header.contacts)
    return (f'<header><div class="name">{escape(header.name)}</div>'
            f'<div class="headline">{escape(header.headline)}</div><div>{contacts}</div></header>')


def _row(left: str, right: str) -> str:
    return f'<div class="row"><span>{left}</span><span>{right}</span></div>'


def _section(title: str, body: str) -> str:
    return f"<section><h2>{escape(title)}</h2>{body}</section>" if body else ""


def _bullets(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>" if items else ""


def _experience(doc: CvDocument) -> str:
    parts = []
    for exp in doc.experience:
        parts.append(_row(f"<b>{escape(exp.company)}</b>", escape(exp.location)))
        for role in exp.roles:
            parts.append(_row(f"<b>{escape(role.title)}</b>", f"<b>{escape(role.dates)}</b>"))
            parts.append(_bullets([escape(b.text) for b in role.bullets]))
    return "".join(parts)


def _skills(doc: CvDocument) -> str:
    lines = [f"<p><b>{escape(g.group)}:</b> {escape(', '.join(g.items))}</p>" for g in doc.skills]
    return f'<div class="skills">{"".join(lines)}</div>' if lines else ""


def _projects(doc: CvDocument) -> str:
    items = []
    for project in doc.projects:
        stack = f" ({escape(project.stack)})" if project.stack else ""
        items.append(f"{_link(project.name, project.link, bold=True)}{stack}: {escape(project.text)}")
    return _bullets(items)


def _education(doc: CvDocument) -> str:
    parts = []
    for school in doc.education:
        parts.append(_row(f"<b>{escape(school.school)}</b> | {escape(school.degree)}", escape(school.location)))
        parts.append(_row(escape(school.details), f"<b>{escape(school.dates)}</b>"))
    return "".join(parts)


def _plain(lines: list[str]) -> str:
    return f'<div class="plain">{"".join(f"<p>{escape(line)}</p>" for line in lines)}</div>' if lines else ""


def render_cv_html(doc: CvDocument) -> str:
    body = (_header(doc.header)
            + _section("Summary", f'<div class="justify">{escape(doc.summary)}</div>' if doc.summary else "")
            + _section("Professional Experience", _experience(doc))
            + _section("Skills", _skills(doc))
            + _section("Projects", _projects(doc))
            + _section("Education", _education(doc))
            + _section("Certifications", _plain(list(doc.certifications)))
            + _section("Languages", _plain([doc.languages] if doc.languages else [])))
    return _page(body)


def render_letter_html(header: Header, letter_text: str, today: date) -> str:
    """The letter: CV header, date, then one paragraph per blank-line-separated block."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", letter_text or "") if b.strip()]
    paragraphs = "".join(f"<p>{'<br>'.join(escape(line) for line in b.splitlines())}</p>" for b in blocks)
    dated = f'<div class="date">{today.day} {today.strftime("%B %Y")}</div>'
    return _page(f"{_header(header)}{dated}{paragraphs}", css_class="letter")


def pdf_page_count(data: bytes) -> int:
    """Pages in a PDF printed by Chromium (its page objects are not compressed)."""
    return len(_PAGE.findall(data))


async def _print(html: str) -> bytes:
    from playwright.async_api import async_playwright

    from config import settings

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel=settings.pdf_browser_channel or None)
        try:
            page = await browser.new_page()
            await page.set_content(html, wait_until="load")
            await page.evaluate("document.fonts.ready.then(() => true)")
            return await page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
        finally:
            await browser.close()


async def html_to_pdf(html: str, out: Path) -> int:
    """Print `html` to an A4 PDF at `out`; returns the number of pages. Raises TimeoutError when printing
    takes longer than pdf_print_timeout_s (a hung browser)."""
    import asyncio

    from config import settings

    data = await asyncio.wait_for(_print(html), timeout=settings.pdf_print_timeout_s)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return pdf_page_count(data)


def drop_lowest(doc: CvDocument) -> CvDocument | None:
    """The document without its lowest-ranked bullet, else its last project; None when at minimum."""
    roles = [(len(r.bullets), -ei, -ri) for ei, e in enumerate(doc.experience) for ri, r in enumerate(e.roles)
             if len(r.bullets) > _MIN_BULLETS]
    if roles:
        _, neg_e, neg_r = max(roles)
        exp = doc.experience[-neg_e]
        role = exp.roles[-neg_r]
        new_role = role.model_copy(update={"bullets": role.bullets[:-1]})
        new_exp = exp.model_copy(update={"roles": tuple(new_role if r is role else r for r in exp.roles)})
        return doc.model_copy(update={"experience": tuple(new_exp if e is exp else e for e in doc.experience)})
    if len(doc.projects) > _MIN_PROJECTS:
        return doc.model_copy(update={"projects": doc.projects[:-1]})
    return None


async def render_cv_pdf(doc: CvDocument, out: Path, max_pages: int = 2) -> tuple[CvDocument, int]:
    """Print the CV, dropping low-ranked pieces until it fits; returns what was printed and its pages."""
    pages = await html_to_pdf(render_cv_html(doc), out)
    while pages > max_pages and (smaller := drop_lowest(doc)) is not None:
        doc = smaller
        pages = await html_to_pdf(render_cv_html(doc), out)
    return doc, pages
