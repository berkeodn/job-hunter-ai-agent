"""The form engine against a local form in a real browser (Chrome, or Playwright's Chromium).

Skipped when neither browser can start. No network: the model is a fake that answers by label.
"""

import asyncio
import json
import re
from pathlib import Path

import pytest

from src.applicant.adapters import form_adapter
from src.applicant.adapters.form_adapter import FormAdapter
from src.applicant.base import ApplicantProfile, JobContext
from src.applicant.form_fill import browser as form

FIXTURE = Path(__file__).parent / "fixtures" / "application_form.html"

_PROFILE_FIELDS = {f: "" for f in ["linkedin_url", "location", "address_line", "city", "postal_code", "district", "education", "university", "current_company", "summary"]}


def _profile(cv: Path) -> ApplicantProfile:
    return ApplicantProfile(**{
        **_PROFILE_FIELDS, "first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com",
        "phone": "5551112233", "linkedin_url": "https://linkedin.com/in/ada", "cv_path": str(cv),
    })


def _by_label(fields: list[dict], answers_by_label: dict[str, object]) -> str:
    out = {}
    for row in fields:
        for pattern, value in answers_by_label.items():
            if re.search(pattern, row["label"], re.IGNORECASE):
                out[row["key"]] = value
    return json.dumps({"answers": out})


def _rows(prompt: str) -> list[dict]:
    return json.loads(prompt.split("<form_fields>\n", 1)[1].split("\n</form_fields>", 1)[0])


class LabelModel:
    """Answers from a label -> value table, like a model that read the form correctly."""

    def __init__(self, table: dict[str, object]) -> None:
        self.table, self.prompts = table, []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return _by_label(_rows(prompt), self.table)


_GOOD = {
    r"^country": "Turkey", r"sponsorship": "Yes", r"daily": ["Python", "SQL"],
    r"location": "Ankara, Turkey", r"why do you": "I build data pipelines.",
    r"privacy": True, r"future jobs": False, r"be based": ["Germany"],
}


async def _with_page(work):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = None
        for kwargs in ({"channel": "chrome"}, {}):
            try:
                browser = await pw.chromium.launch(headless=True, **kwargs)
                break
            except Exception:
                continue
        if browser is None:
            pytest.skip("no Chrome or Chromium for Playwright")
        try:
            return await work(await browser.new_page())
        finally:
            await browser.close()


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(form_adapter, "_RENDER_WAIT_MS", 0)
    monkeypatch.setattr(form_adapter, "_RENDER_TIMEOUT_MS", 2000)
    monkeypatch.setattr(form_adapter, "take_screenshot", _no_screenshot)
    monkeypatch.setattr(form, "_OUTCOME_POLL_MS", 200)


async def _no_screenshot(*_args, **_kwargs):
    return None


@pytest.fixture
def cv(tmp_path: Path) -> Path:
    path = tmp_path / "cv.pdf"
    path.write_bytes(b"%PDF-1.4 test")
    return path


def test_reads_every_field_of_the_form() -> None:
    async def work(page):
        await page.goto(FIXTURE.as_uri())
        _, fields = await form.find_form(page)
        return {f.label: (f.kind, f.required, f.options) for f in fields}

    fields = asyncio.run(_with_page(work))
    assert fields["First Name"] == ("text", True, ())
    assert fields["Resume/CV"] == ("file", True, ())
    assert fields["Country"] == ("select", True, ("Turkey", "Germany"))
    assert fields["Will you now or in the future require visa sponsorship?"] == ("radio", True, ("Yes", "No"))
    assert fields["Which of these do you use daily?"] == ("checkbox_group", False, ("Python", "Go", "SQL"))
    assert fields["Location (city)"][0] == "combobox"
    assert fields["I agree to the privacy policy"] == ("checkbox", True, ())
    assert fields["Email me about future jobs"] == ("checkbox", False, ())
    assert fields["Where could you be based?"] == ("checkbox_group", False, ("United Kingdom", "Germany"))


def test_fills_and_submits_the_form(cv: Path) -> None:
    model = LabelModel(_GOOD)

    async def work(page):
        adapter = FormAdapter(ask=model, dry_run=False)
        job = JobContext(title="Data Engineer", company="Initech", location="Berlin", description="Pipelines.")
        result = await adapter.run(page, FIXTURE.as_uri(), _profile(cv), job)
        return result, await page.evaluate("window.submitted")

    result, sent = asyncio.run(_with_page(work))
    assert result.success, result.message
    assert sent == {
        "first": "Ada", "last": "Lovelace", "email": "ada@example.com", "phone": "+90 5551112233",
        "linkedin": "https://linkedin.com/in/ada", "resume": "cv.pdf", "cover": 0, "country": "TR",
        "sponsorship": "yes", "stack": ["py", "sql"], "loc": "Ankara, Turkey",
        "why": "I build data pipelines.", "consent": True, "alerts": False, "base": ["base_de"],
    }
    assert len(model.prompts) == 1
    asked = {row["label"] for row in _rows(model.prompts[0])}
    assert not asked & {"First Name", "Last Name", "Email", "Phone", "LinkedIn Profile"}   # filled from the profile
    assert "Resume/CV" not in asked                                                  # the CV is uploaded by code


def test_dry_run_fills_but_does_not_submit(cv: Path) -> None:
    async def work(page):
        result = await FormAdapter(ask=LabelModel(_GOOD), dry_run=True).run(page, FIXTURE.as_uri(), _profile(cv), JobContext())
        return result, await page.evaluate("window.submitted || null")

    result, sent = asyncio.run(_with_page(work))
    assert result.message.startswith("dry_run:") and sent is None


def test_required_field_left_empty_hands_over(cv: Path) -> None:
    table = {k: v for k, v in _GOOD.items() if k != r"sponsorship"}

    async def work(page):
        return await FormAdapter(ask=LabelModel(table), dry_run=False).run(page, FIXTURE.as_uri(), _profile(cv), JobContext())

    result = asyncio.run(_with_page(work))
    assert result.message.startswith("fallback: required fields left empty")
    assert "sponsorship" in result.message


def test_form_inside_an_iframe_is_found(cv: Path) -> None:
    html = FIXTURE.read_text(encoding="utf-8").replace('"', "&quot;")
    wrapper = f'<html><body><h1>Careers</h1><iframe srcdoc="{html}" width="800" height="1600"></iframe></body></html>'

    async def work(page):
        await page.set_content(wrapper)
        await page.wait_for_timeout(500)
        frame, fields = await form.find_form(page)
        return frame != page.main_frame, len(fields)

    in_frame, count = asyncio.run(_with_page(work))
    assert in_frame and count >= 12


def test_closed_posting_is_reported() -> None:
    async def work(page):
        await page.set_content("<h1>Sorry, this job is no longer accepting applications.</h1>")
        return form.is_closed(await form.page_text(page))

    assert asyncio.run(_with_page(work))


def _page_file(tmp_path: Path, html: str) -> str:
    path = tmp_path / "page.html"
    path.write_text(html, encoding="utf-8")
    return path.as_uri()


_NEWSLETTER = """
<footer><form id="newsletter" onsubmit="event.preventDefault(); window.subscribed = true;">
  <label for="nl">Your email</label><input id="nl" type="email" name="nl">
  <button type="submit">Subscribe</button>
</form></footer>
<aside>Similar role: this job has expired</aside>
"""


def test_only_the_application_form_is_read_and_submitted(cv: Path, tmp_path: Path) -> None:
    # A newsletter form after the application, a search box above it and a closed-job teaser:
    # none of them is the application.
    url = _page_file(tmp_path, FIXTURE.read_text(encoding="utf-8").replace("</body>", _NEWSLETTER + "</body>"))
    model = LabelModel(_GOOD)

    async def work(page):
        result = await FormAdapter(ask=model, dry_run=False).run(page, url, _profile(cv), JobContext())
        return result, await page.evaluate("window.subscribed || false"), await page.evaluate("!!window.submitted")

    result, subscribed, sent = asyncio.run(_with_page(work))
    assert result.success, result.message
    assert sent and not subscribed
    asked = {row["label"] for row in _rows(model.prompts[0])}
    assert not asked & {"Search jobs", "Your email"}


def test_error_after_the_submit_click_is_not_handed_over(cv: Path, monkeypatch) -> None:
    # The click may have sent the application: the agent must not apply a second time.
    async def boom(*_args, **_kwargs):
        raise RuntimeError("frame detached")

    monkeypatch.setattr(form, "wait_for_outcome", boom)

    async def work(page):
        return await FormAdapter(ask=LabelModel(_GOOD), dry_run=False).run(page, FIXTURE.as_uri(), _profile(cv), JobContext())

    result = asyncio.run(_with_page(work))
    assert result.message.startswith("unconfirmed:"), result.message


_SILENT_FORM = """<!DOCTYPE html><html><body>
<form onsubmit="event.preventDefault();">
  <label for="fn">First name</label><input id="fn" name="fn">
  <label for="em">Email</label><input id="em" type="email" name="em">
  <div class="error">Old notice that was always there</div>
  <button type="submit">Submit application</button>
</form></body></html>"""


def test_errors_that_were_there_before_submit_do_not_mean_rejected(cv: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(form, "_OUTCOME_POLLS", 3)
    url = _page_file(tmp_path, _SILENT_FORM)

    async def work(page):
        return await FormAdapter(ask=LabelModel({}), dry_run=False).run(page, url, _profile(cv), JobContext())

    result = asyncio.run(_with_page(work))
    assert result.message.startswith("unconfirmed:"), result.message


def test_site_rejecting_the_form_hands_over(cv: Path, monkeypatch) -> None:
    async def nothing_missing(*_args, **_kwargs):
        return []

    monkeypatch.setattr(form, "missing_required", nothing_missing)
    table = {k: v for k, v in _GOOD.items() if k != r"sponsorship"}

    async def work(page):
        return await FormAdapter(ask=LabelModel(table), dry_run=False).run(page, FIXTURE.as_uri(), _profile(cv), JobContext())

    result = asyncio.run(_with_page(work))
    assert result.message.startswith("fallback: site rejected the form"), result.message
    assert "sponsorship" in result.message


def test_required_field_whose_tag_was_lost_counts_as_missing() -> None:
    async def work(page):
        await page.set_content('<form><label for="a">Email</label><input id="a" type="email" required>'
                               '<label for="b">Name</label><input id="b" required></form>')
        frame, fields = await form.find_form(page)
        await page.evaluate("document.getElementById('b').remove()")
        return [f.label for f in await form.missing_required(frame, fields)]

    assert asyncio.run(_with_page(work)) == ["Email", "Name"]


# Greenhouse's embed form swaps the file input for "cv.pdf  ✕" once a file is picked (2026-12-03).
_REDRAWN_UPLOAD = (
    '<form><label for="cv">Resume/CV</label><input id="cv" type="file" required>'
    '<script>document.getElementById("cv").addEventListener("change", (e) => {'
    '  const name = e.target.files[0].name; const box = document.createElement("div");'
    '  box.textContent = name + "  remove"; e.target.replaceWith(box); });</script></form>'
)


def test_cv_whose_input_was_redrawn_counts_as_uploaded_when_its_name_shows(tmp_path: Path) -> None:
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4")

    async def work(page):
        await page.set_content(_REDRAWN_UPLOAD)
        frame, fields = await form.find_form(page)
        assert await form.fill_all(frame, fields, {}, str(cv)) == 1
        named = await form.missing_required(frame, fields, uploaded_name="cv.pdf")
        unnamed = await form.missing_required(frame, fields, uploaded_name="other.pdf")
        return [f.label for f in named], [f.label for f in unnamed]

    assert asyncio.run(_with_page(work)) == ([], ["Resume/CV"])


def test_cv_not_uploaded_still_counts_as_missing() -> None:
    async def work(page):
        await page.set_content('<form><label for="cv">Resume/CV</label><input id="cv" type="file" required>'
                               '<p>cv.pdf is the usual name</p></form>')
        frame, fields = await form.find_form(page)
        return [f.label for f in await form.missing_required(frame, fields, uploaded_name="cv.pdf")]

    assert asyncio.run(_with_page(work)) == ["Resume/CV"]


def test_unlabelled_choice_does_not_shift_the_options() -> None:
    async def work(page):
        await page.set_content(
            '<form><label for="e">Email</label><input id="e" type="email">'
            '<fieldset><legend>Relocate?</legend><input type="radio" name="r" value="none">'
            '<label><input type="radio" name="r" value="yes"> Yes</label>'
            '<label><input type="radio" name="r" value="no"> No</label></fieldset></form>')
        frame, fields = await form.find_form(page)
        radio = next(f for f in fields if f.kind == "radio")
        await form.fill_field(frame, radio, "No", "")
        return radio.options, await page.evaluate("document.querySelector('input[name=r]:checked').value")

    assert asyncio.run(_with_page(work)) == (("Yes", "No"), "no")


def test_combobox_takes_an_exact_or_a_single_matching_option() -> None:
    async def work(page):
        await page.goto(FIXTURE.as_uri())
        frame, fields = await form.find_form(page)
        city = next(f for f in fields if f.kind == "combobox")
        ambiguous = await form.fill_field(frame, city, "Turkey", "")       # Ankara and Istanbul both match
        unique = await form.fill_field(frame, city, "istanbul", "")
        return ambiguous, unique, await page.evaluate("document.getElementById('loc').value")

    assert asyncio.run(_with_page(work)) == (False, True, "Istanbul, Turkey")


# Ashby's Location search, as it answered on 2026-12-03.
_PLACE_SEARCH = """
<form><label for="loc">Location</label>
<input id="loc" role="combobox" aria-autocomplete="list" autocomplete="off">
<div id="list" role="listbox"></div>
<script>
  const places = ["Ankara, Türkiye", "Türkiye", "Turkey, Texas, United States", "Ankara, Uttar Pradesh, India"];
  const loc = document.getElementById("loc"), list = document.getElementById("list");
  loc.addEventListener("input", () => {
    list.innerHTML = "";
    for (const p of places.filter((p) => p.toLowerCase().includes(loc.value.toLowerCase()))) {
      const o = document.createElement("div"); o.setAttribute("role", "option"); o.textContent = p;
      o.addEventListener("click", () => { loc.value = p; list.innerHTML = ""; }); list.appendChild(o);
    }
  });
</script></form>
"""


def test_city_and_country_answer_is_searched_by_the_city_when_the_list_words_it_otherwise() -> None:
    async def work(page):
        await page.set_content(_PLACE_SEARCH)
        frame, fields = await form.find_form(page)
        place = next(f for f in fields if f.kind == "combobox")
        ok = await form.fill_field(frame, place, "Ankara, Turkey", "")
        return ok, await page.evaluate("document.getElementById('loc').value")

    assert asyncio.run(_with_page(work)) == (True, "Ankara, Türkiye")


def test_city_alone_with_places_in_two_countries_is_not_guessed() -> None:
    async def work(page):
        await page.set_content(_PLACE_SEARCH)
        frame, fields = await form.find_form(page)
        place = next(f for f in fields if f.kind == "combobox")
        return await form.fill_field(frame, place, "Ankara", "")

    assert asyncio.run(_with_page(work)) is False


def test_cv_goes_to_the_resume_field_not_the_autofill_upload() -> None:
    from src.applicant.form_fill.fields import FormField

    fields = [
        FormField(key="f1", label="Autofill from resume", kind="file"),
        FormField(key="f2", label="Cover letter", kind="file"),
        FormField(key="f3", label="Resume", kind="file", required=True),
    ]
    assert form.cv_field(fields).key == "f3"
    assert form.cv_field(fields[:2]) is None


def test_error_text_for_logs_drops_the_call_log() -> None:
    err = Exception('Locator.fill: Timeout 5000ms exceeded.\nCall log:\n  - fill("06000")')
    assert form.short_error(err) == "Locator.fill: Timeout 5000ms exceeded."


@pytest.mark.parametrize("start, now, done", [
    ("https://jobs.lever.co/acme/1/apply", "https://jobs.lever.co/acme/1/thanks", True),
    ("https://acme.com/apply", "https://acme.com/application/confirmation", True),
    ("https://jobs.lever.co/success-co/1/apply", "https://jobs.lever.co/success-co/1/apply?err=1", False),
    ("https://acme.com/apply?ref=confirm", "https://acme.com/apply?ref=confirm&x=1", False),
    ("https://acme.com/apply", "https://acme.com/apply", False),
])
def test_confirmation_url(start: str, now: str, done: bool) -> None:
    assert form.confirmation_url(start, now) is done


_LETTER_TEXT = "Dear Hiring Team,\n\nI build data pipelines that people trust every day.\n\nBest regards,\nAda Lovelace"


def test_cover_letter_pdf_goes_to_the_cover_letter_field(cv: Path, tmp_path: Path) -> None:
    letter = tmp_path / "Ada_Lovelace_Cover_Letter.pdf"
    letter.write_bytes(b"%PDF-1.4 letter")
    model = LabelModel(_GOOD)
    job = JobContext(title="Data Engineer", company="Initech", cover_letter_text=_LETTER_TEXT,
                     cover_letter_path=str(letter))

    async def work(page):
        result = await FormAdapter(ask=model, dry_run=False).run(page, FIXTURE.as_uri(), _profile(cv), job)
        return result, await page.evaluate("window.submitted")

    result, sent = asyncio.run(_with_page(work))
    assert result.success, result.message
    assert sent["resume"] == "cv.pdf" and sent["cover"] == 1
    assert sent["why"] == "I build data pipelines."            # "why" questions stay with the model
    assert "<cover_letter>" in model.prompts[0]


def test_missing_letter_file_is_skipped_and_the_cv_still_goes(cv: Path, tmp_path: Path) -> None:
    job = JobContext(cover_letter_path=str(tmp_path / "gone.pdf"))

    async def work(page):
        result = await FormAdapter(ask=LabelModel(_GOOD), dry_run=False).run(page, FIXTURE.as_uri(), _profile(cv), job)
        return result, await page.evaluate("window.submitted")

    result, sent = asyncio.run(_with_page(work))
    assert result.success, result.message
    assert sent["resume"] == "cv.pdf" and sent["cover"] == 0


_REDRAWN_TWO_UPLOADS = (
    '<form><label for="cv">Resume/CV</label><input id="cv" type="file" required>'
    '<label for="cl">Cover Letter</label><input id="cl" type="file" required>'
    '<script>for (const id of ["cv", "cl"]) document.getElementById(id).addEventListener("change", (e) => {'
    '  const box = document.createElement("div"); box.textContent = e.target.files[0].name + "  remove";'
    '  e.target.replaceWith(box); });</script></form>'
)


def test_redrawn_letter_upload_counts_as_filled(tmp_path: Path) -> None:
    cv = tmp_path / "Ada_Lovelace_CV.pdf"
    letter = tmp_path / "Ada_Lovelace_Cover_Letter.pdf"
    cv.write_bytes(b"%PDF-1.4")
    letter.write_bytes(b"%PDF-1.4")

    async def work(page):
        await page.set_content(_REDRAWN_TWO_UPLOADS)
        frame, fields = await form.find_form(page)
        assert await form.fill_all(frame, fields, {}, str(cv), letter_path=str(letter)) == 2
        named = await form.missing_required(frame, fields, uploaded_names=(cv.name, letter.name))
        unnamed = await form.missing_required(frame, fields, uploaded_names=("other.pdf",))
        return [f.label for f in named], [f.label for f in unnamed]

    assert asyncio.run(_with_page(work)) == ([], ["Resume/CV", "Cover Letter"])
