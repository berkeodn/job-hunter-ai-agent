"""Playwright side of the form engine: find the form, fill it, submit it, read the outcome.

Nothing here knows a site: controls are found through the `data-jf-key` tags EXTRACT_JS sets.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from playwright.async_api import TimeoutError as PlaywrightTimeout

from .fields import (
    EXTRACT_JS,
    MAX_OPTIONS,
    MISSING_REQUIRED_JS,
    FormField,
    parse_fields,
)

if TYPE_CHECKING:
    from playwright.async_api import Frame, Locator, Page

    from .answers import Answer

logger = logging.getLogger(__name__)

_CV_LABEL = re.compile(r"(?i)resume|r[ée]sum[ée]|\bcv\b|curriculum|[öo]zge[çc]mi[şs]")
_OTHER_FILE = re.compile(r"(?i)cover|letter|transcript|portfolio|photo|picture|certificate|other")
# Uploads for the cover letter, and look-alikes that are something else.
_LETTER_FILE = re.compile(r"(?i)cover|letter|motivation|anschreiben|[öo]n\s?yaz[ıi]")
_NOT_LETTER_FILE = re.compile(r"(?i)recommend|reference|photo|picture|image")
# Uploads that read the CV to fill the form for you (Ashby): they would overwrite our answers.
_AUTOFILL_FILE = re.compile(r"(?i)auto-?fill|autocomplete|parse|import")
# Patterns handed to Playwright become JavaScript regexes: flags go in re.I, never inline "(?i)".
_APPLY_BUTTON = re.compile(r"^\s*(apply( now| for this (job|position|role))?|başvur(u yap)?|jetzt bewerben)\s*$", re.I)
_SUBMIT_TEXT = re.compile(r"submit( application)?|send application|apply|başvur|bewerbung (absenden|senden)", re.I)
# Outside a <form> (div-built forms) only a button that clearly sends the application.
_SUBMIT_NAME = re.compile(
    r"^\s*(submit( (my |your )?application)?|send( my)? application|başvuruyu gönder|başvur|"
    r"bewerbung (absenden|senden))\s*$", re.I)
_SUCCESS = re.compile(
    r"(?i)thank(s| you) for (applying|your application|submitting)|application (was |has been )?"
    r"(submitted|received|sent)|we(?:'ve| have) received your application|successfully (submitted|applied)|"
    r"başvurunuz (alındı|gönderildi|tamamlandı)|vielen dank für ihre bewerbung"
)
_CLOSED = re.compile(
    r"(?i)no longer (accepting applications|available|open|active)|(job|position|posting) (is )?(closed|"
    r"no longer available|has (been )?(filled|closed|expired))|this job (has )?expired|job not found|"
    r"couldn't find (that|this) job|the page you (are|were|'re) looking for"
)
# A path part that appears after submitting ("/thanks", "/confirmation"), not anywhere in the URL.
_DONE_URL = re.compile(r"(?i)thank|confirm|success|submitted")
_CHALLENGE = (
    'iframe[src*="hcaptcha.com"][src*="frame=challenge"], iframe[src*="recaptcha"][src*="bframe"], '
    'iframe[src*="challenges.cloudflare.com"]'
)
_ERROR_NODES = '[class*="error" i]:visible, [role="alert"]:visible'
_INVALID_CONTROLS = '[aria-invalid="true"]:visible, :invalid:visible'
# Custom dropdown options; native <option> elements carry no role attribute.
_OPTIONS = '[role="option"]:visible'
_OUTCOME_POLL_MS = 1000
_OUTCOME_POLLS = 15
_ROOT = "[data-jf-root]"
ClickResult = Literal["clicked", "none", "blocked"]


def short_error(err: BaseException) -> str:
    """The first line of an error, for logs and messages. Playwright appends a call log that can
    quote what was typed (postal code, address, date of birth): never let it out."""
    lines = str(err).strip().splitlines()
    return (lines[0] if lines else type(err).__name__)[:300]


async def _fields_in(frame: Frame) -> list[FormField]:
    try:
        return parse_fields(await frame.evaluate(EXTRACT_JS))
    except Exception as e:  # cross-origin or detached frame
        logger.debug("No fields read from frame %s: %s", frame.url, short_error(e))
        return []


async def find_form(page: Page) -> tuple[Frame, list[FormField]]:
    """The frame with the most form fields (the page itself, or an embedded ATS iframe)."""
    best: tuple[Frame, list[FormField]] = (page.main_frame, [])
    for frame in page.frames:
        fields = await _fields_in(frame)
        if len(fields) > len(best[1]):
            best = (frame, fields)
    return best


def looks_like_application(fields: list[FormField]) -> bool:
    has_contact = any(f.input_type == "email" or re.search(r"(?i)e-?mail", f.label) for f in fields)
    has_cv = any(f.kind == "file" for f in fields)
    return len(fields) >= 2 and (has_contact or has_cv)


async def reveal_form(page: Page) -> bool:
    """Click a visible 'Apply' button once, for pages that show the form after it."""
    button = page.get_by_role("button", name=_APPLY_BUTTON).or_(page.get_by_role("link", name=_APPLY_BUTTON))
    if await button.count() == 0:
        return False
    try:
        await button.first.click(timeout=5000)
        await page.wait_for_timeout(3000)
        return True
    except Exception as e:
        logger.info("Apply button did not open a form: %s", short_error(e))
        return False


async def _visible_options(frame: Frame) -> tuple[str, ...]:
    texts = await frame.locator(_OPTIONS).all_inner_texts()
    return tuple(t.strip() for t in texts if t.strip())


async def collect_combobox_options(frame: Frame, fields: list[FormField]) -> list[FormField]:
    """Open each dropdown-like combobox once so the model sees its real options."""
    out: list[FormField] = []
    for field in fields:
        if field.kind != "combobox":
            out.append(field)
            continue
        loc = _control(frame, field)
        try:
            await loc.click(timeout=3000)
            await frame.wait_for_timeout(400)
            options = await _visible_options(frame)
            await loc.press("Escape", timeout=2000)
        except Exception as e:
            logger.debug("Combobox %s not opened: %s", field.label, short_error(e))
            options = ()
        if len(options) > MAX_OPTIONS:
            out.append(replace(field, options=(), long_list=True))
        else:
            out.append(replace(field, options=options) if options else field)
    return out


def _control(frame: Frame, field: FormField) -> Locator:
    return frame.locator(f'[data-jf-key="{field.key}"]').first


def _option_control(frame: Frame, field: FormField, option: str) -> Locator:
    index = field.options.index(option)
    return frame.locator(f'[data-jf-key="{field.key}"][data-jf-opt="{index}"]')


async def _check(loc: Locator) -> None:
    try:
        await loc.check(force=True, timeout=3000)
    except Exception:
        await loc.evaluate("el => { if (!el.checked) el.click(); }", timeout=3000)


async def _fill_choice(frame: Frame, field: FormField, picked: tuple[str, ...]) -> None:
    for option in picked:
        await _check(_option_control(frame, field, option))


async def _press_button(frame: Frame, field: FormField, option: str) -> None:
    button = _option_control(frame, field, option)
    if await button.get_attribute("aria-pressed", timeout=3000) != "true":
        await button.click(timeout=3000)


_COUNTRY_NAMES = (("Türkiye", "Turkey", "Turkiye"),)


def place_hints(location: str) -> tuple[str, ...]:
    """Words that tell the candidate's own place apart in a list of suggestions: the parts of
    their location after the city ("Ankara, Türkiye" -> Türkiye), with the country's other names."""
    parts = [p.strip() for p in (location or "").split(",") if p.strip()][1:]
    hints: list[str] = []
    for part in parts:
        names = next((group for group in _COUNTRY_NAMES if part.casefold() in (n.casefold() for n in group)), ())
        hints += [part, *(n for n in names if n.casefold() != part.casefold())]
    return tuple(dict.fromkeys(hints))


def pick_option_text(value: str, texts: list[str], *, hints: tuple[str, ...] = ()) -> str | None:
    """The listed option for a typed value: the same text, else the only one containing it. When
    several contain it ("Ankara" lists Ankara in Turkey and in India), the only one named exactly
    that before its first comma that also names one of `hints`."""
    wanted = value.strip().casefold()
    if not wanted:
        return None
    exact = [t for t in texts if t.casefold() == wanted]
    if exact:
        return exact[0]
    near = list(dict.fromkeys(t for t in texts if wanted in t.casefold()))
    if len(near) == 1:
        return near[0]
    named = [t for t in near if t.split(",")[0].strip().casefold() == wanted]
    hinted = [t for t in named if any(h.casefold() in t.casefold() for h in hints)]
    return hinted[0] if len(hinted) == 1 else None


async def _suggested(frame: Frame, loc: Locator, value: str, hints: tuple[str, ...]) -> str | None:
    """Type `value` and return the suggestion to pick, if one fits."""
    await loc.click(timeout=3000)
    await loc.fill(value, timeout=5000)
    await frame.wait_for_timeout(800)
    texts = [t.strip() for t in await frame.locator(_OPTIONS).all_inner_texts()]
    return pick_option_text(value, texts, hints=hints)


async def _fill_combobox(frame: Frame, loc: Locator, value: str, hints: tuple[str, ...] = ()) -> bool:
    pick = await _suggested(frame, loc, value, hints)
    city = value.split(",")[0].strip()
    if pick is None and city and city != value.strip():
        # "Ankara, Turkey" where the list says "Ankara, Türkiye": search the city, the rest picks the place.
        pick = await _suggested(frame, loc, city, (*hints, *place_hints(value)))
    if pick is None:
        await loc.press("Escape", timeout=2000)
        return False
    # Found again by its text: the list may have changed since it was read.
    options = frame.locator(_OPTIONS)
    await options.filter(has_text=re.compile(rf"^\s*{re.escape(pick)}\s*$")).first.click(timeout=3000)
    return True


# Option of a native <select> by its text: exact, then the shortest one containing the answer.
_SELECT_BY_TEXT_JS = r"""
(el, wanted) => {
  const norm = (t) => (t || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const w = norm(wanted);
  const opts = Array.from(el.options).filter((o) => o.value !== '' || norm(o.text));
  const hit = opts.find((o) => norm(o.text) === w)
    || opts.filter((o) => norm(o.text).includes(w)).sort((a, b) => a.text.length - b.text.length)[0];
  if (!hit) return false;
  el.value = hit.value;
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
}
"""


async def _fill_select(loc: Locator, value: str) -> bool:
    return bool(await loc.evaluate(_SELECT_BY_TEXT_JS, value, timeout=5000))


async def fill_field(
    frame: Frame, field: FormField, answer: Answer | None, upload_path: str, *, hints: tuple[str, ...] = (),
) -> bool:
    """Put one answer into its control (a file field gets `upload_path`); True if something was
    entered. `hints` pick the candidate's own place among several matching suggestions (place_hints)."""
    loc = _control(frame, field)
    if field.kind == "file":
        await loc.set_input_files(upload_path, timeout=5000)
        return True
    if answer is None:
        return False
    if field.kind in ("text", "textarea"):
        await loc.fill(str(answer), timeout=5000)
    elif field.kind == "select":
        return await _fill_select(loc, str(answer))
    elif field.kind == "combobox":
        values = answer if isinstance(answer, tuple) else (str(answer),)
        return all([await _fill_combobox(frame, loc, v, hints) for v in values])
    elif field.kind == "checkbox":
        if answer is True:
            await _check(loc)
    elif field.kind == "radio":
        await _fill_choice(frame, field, (str(answer),))
    elif field.kind == "buttons":
        await _press_button(frame, field, str(answer))
    elif field.kind == "checkbox_group":
        await _fill_choice(frame, field, tuple(answer))  # type: ignore[arg-type]
    return True


def _uploads(fields: list[FormField]) -> list[FormField]:
    return [f for f in fields if f.kind == "file" and not _AUTOFILL_FILE.search(f.label)]


def _first_required(group: list[FormField]) -> FormField | None:
    return next((f for f in group if f.required), group[0]) if group else None


def letter_field(fields: list[FormField]) -> FormField | None:
    """The file field for the cover letter (cover letter, motivation letter, Anschreiben, ön yazı);
    a required one first. Never an autofill upload, nor one also labelled for the CV."""
    letters = [f for f in _uploads(fields) if _LETTER_FILE.search(f.label)
               and not _NOT_LETTER_FILE.search(f.label) and not _CV_LABEL.search(f.label)]
    return _first_required(letters)


def cv_field(fields: list[FormField]) -> FormField | None:
    """The file field for the CV: one labelled as a resume, else one not labelled for something
    else (never the cover letter's); a required one first. Never an autofill upload."""
    files = _uploads(fields)
    labelled = [f for f in files if _CV_LABEL.search(f.label)]
    unlabelled = [f for f in files if f not in labelled and not _OTHER_FILE.search(f.label)
                  and not _LETTER_FILE.search(f.label)]
    return _first_required(labelled) or _first_required(unlabelled)


def _upload_plan(fields: list[FormField], cv_path: str, letter_path: str) -> dict[str, str]:
    """File field key -> file to upload: the CV, and the cover letter when its file exists."""
    letter = letter_path if letter_path and Path(letter_path).is_file() else ""
    if letter_path and not letter:
        logger.warning("Form: the cover letter file is missing; no letter is uploaded")
    picks = ((cv_field(fields) if cv_path else None, cv_path),
             (letter_field(fields) if letter else None, letter))
    return {field.key: path for field, path in picks if field is not None}


async def fill_all(
    frame: Frame, fields: list[FormField], answers: dict[str, Answer], cv_path: str, *,
    hints: tuple[str, ...] = (), letter_path: str = "",
) -> int:
    """Fill every answered field, upload the CV once and the cover letter once (when `letter_path`
    is given); other file fields are skipped. Returns how many were filled."""
    uploads = _upload_plan(fields, cv_path, letter_path)
    filled = 0
    for field in fields:
        if field.kind == "file" and field.key not in uploads:
            continue
        try:
            if await fill_field(frame, field, answers.get(field.key), uploads.get(field.key, ""), hints=hints):
                filled += 1
        except Exception as e:
            logger.warning("Could not fill '%s' (%s): %s", field.label, field.kind, short_error(e))
    return filled


async def missing_required(
    frame: Frame, fields: list[FormField], *, uploaded_name: str = "", uploaded_names: tuple[str, ...] = (),
) -> list[FormField]:
    """Required fields still empty (comboboxes are left to the site's own check on submit). A file
    input the page replaced after the upload counts as filled when an uploaded file's name
    (`uploaded_name`, `uploaded_names`) shows on the page."""
    keys = [f.key for f in fields if f.required and f.kind != "combobox"]
    if not keys:
        return []
    empty = set(await frame.evaluate(MISSING_REQUIRED_JS, keys))
    files = [f for f in fields if f.kind == "file" and f.key in empty]
    names = tuple(n for n in (uploaded_name, *uploaded_names) if n)
    if names and files:
        empty -= await _redrawn_uploads(frame, files, names)
    return [f for f in fields if f.key in empty]


async def _redrawn_uploads(frame: Frame, files: list[FormField], names: tuple[str, ...]) -> set[str]:
    """File fields whose input is gone while an uploaded file's name shows ("cv.pdf  remove"):
    Greenhouse swaps the input for the file name once a file is picked."""
    text = await frame.locator("body").inner_text()
    if not any(name in text for name in names):
        return set()
    return {f.key for f in files if await _control(frame, f).count() == 0}


async def page_text(page: Page) -> str:
    parts: list[str] = []
    for frame in page.frames:
        try:
            parts.append(await frame.evaluate("() => document.body ? document.body.innerText : ''"))
        except Exception as e:  # cross-origin or detached frame
            logger.debug("No text read from frame %s: %s", frame.url, short_error(e))
    return "\n".join(parts)[:200_000]


def is_closed(text: str) -> bool:
    return bool(_CLOSED.search(text))


def success_phrases(text: str) -> set[str]:
    return {m.group(0).lower() for m in _SUCCESS.finditer(text)}


def _submit_candidates(frame: Frame, in_form: bool) -> tuple[Locator, ...]:
    if in_form:
        root = frame.locator(_ROOT)
        return (
            root.locator('button[type="submit"]:visible, input[type="submit"]:visible'),
            root.get_by_role("button", name=_SUBMIT_TEXT),
        )
    return (frame.get_by_role("button", name=_SUBMIT_NAME),)


async def click_submit(frame: Frame) -> ClickResult:
    """'clicked' (the application may be on its way), 'none' (no submit button), or 'blocked'
    (the button could not be clicked: nothing was sent)."""
    in_form = await frame.locator(_ROOT).count() > 0
    for loc in _submit_candidates(frame, in_form):
        if await loc.count() == 0:
            continue
        try:
            # no_wait_after: return right after the click, so a later error is never mistaken
            # for a click that did not happen.
            await loc.last.click(timeout=10_000, no_wait_after=True)
        except PlaywrightTimeout as e:
            logger.info("Submit button not clickable: %s", short_error(e))
            return "blocked"
        except Exception as e:  # frame detached or page closed by the click itself
            logger.info("Submit click ended with: %s", short_error(e))
        return "clicked"
    return "none"


async def challenge_visible(page: Page) -> bool:
    for frame_el in await page.locator(_CHALLENGE).all():
        box = await frame_el.bounding_box(timeout=2000)
        if box and box["width"] > 100 and box["height"] > 100:
            return True
    return False


async def form_errors(frame: Frame) -> list[str]:
    """Visible error messages, or a generic one when only the controls are marked invalid."""
    texts = await frame.locator(_ERROR_NODES).all_inner_texts()
    errors = list(dict.fromkeys(t.strip()[:120] for t in texts if t.strip()))[:5]
    if not errors and await frame.locator(_INVALID_CONTROLS).count() > 0:
        errors = ["fields marked invalid"]
    return errors


def _path_parts(url: str) -> set[str]:
    parts = urlsplit(url)
    return {p for p in re.split(r"[/#?]", f"{parts.path}/{parts.fragment}".lower()) if p}


def confirmation_url(start_url: str, url: str) -> bool:
    """True when the page moved to a thank-you / confirmation path that was not in the start URL."""
    return any(_DONE_URL.search(part) for part in _path_parts(url) - _path_parts(start_url))


@dataclass(frozen=True)
class BeforeSubmit:
    """The page just before the submit click, to tell what the click changed."""

    url: str
    phrases: frozenset[str]
    errors: frozenset[str]


async def before_submit(page: Page, frame: Frame) -> BeforeSubmit:
    return BeforeSubmit(
        url=page.url,
        phrases=frozenset(success_phrases(await page_text(page))),
        errors=frozenset(await form_errors(frame)),
    )


async def new_errors(frame: Frame, before: BeforeSubmit) -> list[str]:
    return [e for e in await form_errors(frame) if e not in before.errors]


async def wait_for_outcome(page: Page, frame: Frame, before: BeforeSubmit) -> str:
    """'submitted' | 'captcha' | 'invalid' | 'unknown' after the submit click."""
    for _ in range(_OUTCOME_POLLS):
        await page.wait_for_timeout(_OUTCOME_POLL_MS)
        if success_phrases(await page_text(page)) - before.phrases:
            return "submitted"
        if confirmation_url(before.url, page.url):
            return "submitted"
        if await challenge_visible(page):
            return "captcha"
    try:
        # Only a form that is still there with NEW errors was surely not sent; anything else
        # could have gone through, and a second try would apply twice.
        if await frame.locator("[data-jf-key]").count() > 0 and await new_errors(frame, before):
            return "invalid"
    except Exception as e:  # the form frame went away: something happened, but not a confirmation
        logger.info("Form frame gone after submit: %s", short_error(e))
    return "unknown"
