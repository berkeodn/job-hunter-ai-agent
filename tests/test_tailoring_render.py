import asyncio
import os
from datetime import date
from pathlib import Path

import pytest

from src.applicant.tailoring import render
from src.applicant.tailoring.cv_data import Bullet, load_cv

FIXTURE = Path(__file__).parent / "fixtures" / "tailoring" / "cv.yaml"
_SECTIONS = ("Summary", "Professional Experience", "Skills", "Projects", "Education", "Certifications", "Languages")


def _browser_available() -> bool:
    if os.environ.get("PDF_BROWSER_CHANNEL") or Path("~/Library/Caches/ms-playwright").expanduser().is_dir():
        return True
    return bool(os.environ.get("LOCALAPPDATA") and Path(os.environ["LOCALAPPDATA"], "ms-playwright").is_dir())


needs_browser = pytest.mark.skipif(not _browser_available(), reason="no Chromium for Playwright here")


def test_cv_html_has_every_section_and_escapes_text() -> None:
    doc = load_cv(FIXTURE)
    role = doc.experience[0].roles[0]
    risky = role.model_copy(update={"bullets": (Bullet(id="x", text="<script>alert(1)</script> & co"),)})
    exp = doc.experience[0].model_copy(update={"roles": (risky,)})
    html = render.render_cv_html(doc.model_copy(update={"experience": (exp, *doc.experience[1:])}))
    for heading in _SECTIONS:
        assert f">{heading}</h2>" in html
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt; &amp; co" in html
    assert 'href="https://github.com/example/map-tiles"' in html and "Test Person" in html
    assert "@font-face" in html and "font/ttf" in html


def test_cv_html_leaves_out_empty_sections() -> None:
    doc = load_cv(FIXTURE).model_copy(update={"certifications": (), "projects": ()})
    html = render.render_cv_html(doc)
    assert ">Certifications</h2>" not in html and ">Projects</h2>" not in html


def test_letter_html_has_header_date_and_paragraphs() -> None:
    doc = load_cv(FIXTURE)
    text = "Dear Acme team,\n\nFirst paragraph.\n\nSecond <one>.\n\nKind regards,\nTest Person"
    html = render.render_letter_html(doc.header, text, date(2026, 12, 3))
    assert "Test Person" in html and "test@example.com" in html and "3 December 2026" in html
    assert html.count("<p") == 4 and "Second &lt;one&gt;." in html and "Kind regards,<br>Test Person" in html


def test_pdf_page_count_reads_chrome_output() -> None:
    real = Path("private/cv.pdf")
    if not real.is_file():
        pytest.skip("private/cv.pdf is not decrypted here")
    assert render.pdf_page_count(real.read_bytes()) == 2
    assert render.pdf_page_count(b"not a pdf") == 0


def test_drop_lowest_keeps_two_bullets_per_role_and_two_projects() -> None:
    doc = load_cv(FIXTURE)
    while (smaller := render.drop_lowest(doc)) is not None:
        doc = smaller
    assert all(len(r.bullets) == min(2, len(load_cv(FIXTURE).experience[i].roles[j].bullets))
               for i, e in enumerate(doc.experience) for j, r in enumerate(e.roles))
    assert len(doc.projects) == 2


@needs_browser
def test_fixture_cv_prints_to_at_most_two_pages(tmp_path: Path) -> None:
    doc, pages = asyncio.run(render.render_cv_pdf(load_cv(FIXTURE), tmp_path / "cv.pdf"))
    assert 1 <= pages <= 2 and doc == load_cv(FIXTURE)
    assert render.pdf_page_count((tmp_path / "cv.pdf").read_bytes()) == pages


@needs_browser
def test_overflow_drops_bullets_until_it_fits(tmp_path: Path) -> None:
    doc = load_cv(FIXTURE)
    long_text = "Built and ran a data platform for many teams across the company, " * 4
    many = tuple(Bullet(id=f"b{i}", text=long_text) for i in range(30))
    role = doc.experience[0].roles[0].model_copy(update={"bullets": many})
    exp = doc.experience[0].model_copy(update={"roles": (role,)})
    printed, pages = asyncio.run(render.render_cv_pdf(doc.model_copy(update={"experience": (exp, *doc.experience[1:])}),
                                                      tmp_path / "cv.pdf"))
    assert pages <= 2 and 2 <= len(printed.experience[0].roles[0].bullets) < 30


@needs_browser
def test_letter_prints_to_one_page(tmp_path: Path) -> None:
    html = render.render_letter_html(load_cv(FIXTURE).header, "Dear Acme team,\n\n" + "Words here. " * 200, date.today())
    assert asyncio.run(render.html_to_pdf(html, tmp_path / "letter.pdf")) == 1


def test_a_printer_that_hangs_gives_up(tmp_path: Path, monkeypatch) -> None:
    # Before: page.evaluate / page.pdf had no limit, so a hang held the run until the 25-minute drafting cap.
    from config import settings

    async def hangs(html: str) -> bytes:
        await asyncio.sleep(30)
        return b""

    monkeypatch.setattr(render, "_print", hangs)
    monkeypatch.setattr(settings, "pdf_print_timeout_s", 0.05)
    with pytest.raises(TimeoutError):
        asyncio.run(render.html_to_pdf("<p>x</p>", tmp_path / "letter.pdf"))
    assert not (tmp_path / "letter.pdf").exists()


def test_the_drafting_cap_covers_a_slow_letter_and_no_more() -> None:
    # Three writing calls (write, edit, one more edit) at their limit plus printing still fit; nothing
    # else needs the time (it was 25 minutes).
    from config import Settings

    fields = Settings.model_fields
    worst = 3 * fields["writing_call_timeout_s"].default + fields["pdf_print_timeout_s"].default
    assert worst <= fields["tailored_docs_timeout_s"].default <= worst + 60
