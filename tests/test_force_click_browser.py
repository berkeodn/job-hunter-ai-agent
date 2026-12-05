"""force_click_element's finder script (FORCE_CLICK_FIND_JS) on a local form in a real browser.

The script had a quoting bug from 2026-04-23 to 2026-12-04 that made every call throw, so the agent
could not click a radio button it was told to click with it. Skipped when no Chrome/Chromium starts.
"""

import asyncio
import json

import pytest

from src.applicant.adapters.agent_adapter import FORCE_CLICK_FIND_JS

_FORM = """<!doctype html><html><body>
<form>
  <fieldset><legend>Do you need visa sponsorship?*</legend>
    <input type=radio id=sp_yes name=sp value=yes><label for=sp_yes>Yes</label>
    <input type=radio id=sp_no name=sp value=no><label for=sp_no>No</label>
  </fieldset>
  <div class=question>
    <p>Are you legally eligible to work in the United Kingdom?*</p>
    <label class=pill><input type=radio name=uk value=yes style="opacity:0;position:absolute"> Yes</label>
    <label class=pill><input type=radio name=uk value=no style="opacity:0;position:absolute"> No</label>
  </div>
  <div><input type=checkbox id=terms><label for=terms>I agree to the <a href="/terms" target=_blank>terms</a></label></div>
  <div><input type=radio id=only name=single value=x><label for=only>Referred by an employee</label></div>
</form></body></html>"""


# Layouts from the review: the question and its options do not share a block of their own.
_FLAT = """<!doctype html><html><body><form>
  <section class=grid>
    <span>Do you need visa sponsorship?</span>
    <span><input type=radio id=a1 name=sp value=yes><label for=a1>Yes</label>
          <input type=radio id=a2 name=sp value=no><label for=a2>No</label></span>
    <span>Are you willing to relocate?</span>
    <span><input type=radio id=b1 name=rel value=yes><label for=b1>Yes</label>
          <input type=radio id=b2 name=rel value=no><label for=b2>No</label></span>
  </section>
  <div><p>Do you have a driving licence?</p>
    <button type=button aria-pressed=false onclick="this.setAttribute('aria-pressed','true')">Yes</button>
    <button type=button id=lic_no aria-pressed=false onclick="this.setAttribute('aria-pressed','true')">No</button>
  </div>
  <div><p>Are you over 18?</p>
    <button type=button aria-pressed=false>Yes</button><button type=button id=age_no aria-pressed=false
      onclick="this.setAttribute('aria-pressed','true')">No</button>
  </div>
  <label>Nationality <input role=combobox aria-expanded=true></label>
</form>
<ul role=listbox><li role=option id=opt_tr onclick="this.dataset.picked=1">Turkish</li><li role=option>Other</li></ul>
</body></html>"""

_ONE_QUESTION = """<!doctype html><html><body><form>
  <p>Do you need visa sponsorship?</p>
  <div role=radiogroup>
    <div role=radio aria-checked=false onclick="this.setAttribute('aria-checked','true')">Yes
      <input type=radio name=sp value=yes style="width:1px;height:1px;opacity:0"></div>
    <div role=radio id=sp_no aria-checked=false onclick="this.setAttribute('aria-checked','true')">No
      <input type=radio name=sp value=no style="width:1px;height:1px;opacity:0"></div>
  </div>
  <button type=button>Next</button>
</form></body></html>"""


# Run 47351806707: the model passed the consent line as its own question; the next checkbox after it on
# the page was the cookie banner's, so the consent box stayed empty and Submit failed.
_CONSENT_THEN_COOKIES = """<!doctype html><html><body><form>
  <h2>Section 4: Submit Application</h2>
  <div class=consent><input type=checkbox id=gdpr required>
    <label for=gdpr><span>(Required)</span> Allow us to process your personal information.</label></div>
  <button type=submit>Submit Application</button>
</form>
<div id=cookies><label><input type=checkbox id=nec checked disabled> Strictly necessary cookies</label>
  <label><input type=checkbox id=stats> Statistics cookies</label></div>
</body></html>"""

async def _with_page(work, html: str | None = None):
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
            page = await browser.new_page()
            await page.set_content(html or _FORM)
            return await work(page)
        finally:
            await browser.close()


async def _force_click(page, text: str, question: str = "", selector: str = "") -> dict:
    """Run the finder like the tool does, then click where it says (the tool sends a CDP click there)."""
    raw = await page.evaluate(FORCE_CLICK_FIND_JS, {"text": text, "question": question, "selector": selector})
    info = json.loads(raw)
    if "x" in info and not info.get("skipCdp"):
        await page.mouse.click(info["x"], info["y"])
    return info


async def _checked(page, name: str) -> str | None:
    return await page.evaluate(f"() => document.querySelector('input[name={name}]:checked')?.value ?? null")


def test_the_option_under_the_named_question_is_clicked() -> None:
    async def work(page):
        info = await _force_click(page, "No", question="Are you legally eligible to work in the United Kingdom?")
        return info, await _checked(page, "uk"), await _checked(page, "sp")

    info, uk, sponsorship = asyncio.run(_with_page(work))
    assert "error" not in info, info
    assert uk == "no" and sponsorship is None


def test_a_question_given_with_its_asterisk_or_in_part_still_matches() -> None:
    async def work(page):
        await _force_click(page, "Yes", question="do you need visa sponsorship*")
        return await _checked(page, "sp"), await _checked(page, "uk")

    assert asyncio.run(_with_page(work)) == ("yes", None)


def test_an_option_on_the_page_twice_without_a_question_is_refused_not_guessed() -> None:
    async def work(page):
        info = await _force_click(page, "No")
        return info, await _checked(page, "uk"), await _checked(page, "sp")

    info, uk, sponsorship = asyncio.run(_with_page(work))
    assert "question=" in info.get("error", ""), info
    assert uk is None and sponsorship is None


def test_an_option_that_is_not_under_the_question_is_an_error() -> None:
    async def work(page):
        return await _force_click(page, "Maybe", question="Are you legally eligible to work in the United Kingdom?")

    assert "error" in asyncio.run(_with_page(work))


def test_a_unique_label_is_clicked_without_a_question() -> None:
    async def work(page):
        info = await _force_click(page, "Referred by an employee")
        return info, await _checked(page, "single")

    info, value = asyncio.run(_with_page(work))
    assert "error" not in info and value == "x"


def test_a_consent_line_checks_its_box_without_opening_the_link() -> None:
    async def work(page):
        info = await _force_click(page, "I agree to the terms")
        return info, await page.evaluate("() => document.getElementById('terms').checked"), len(page.context.pages)

    info, checked, pages = asyncio.run(_with_page(work))
    assert checked and pages == 1, info


def test_a_playwright_style_selector_from_the_model_does_not_break_the_script() -> None:
    async def work(page):
        info = await _force_click(page, "No", question="Do you need visa sponsorship", selector="label:has-text('No')")
        return info, await _checked(page, "sp")

    info, value = asyncio.run(_with_page(work))
    assert "error" not in info and value == "no"


def test_in_a_flat_layout_the_option_after_the_question_is_clicked() -> None:
    async def work(page):
        info = await _force_click(page, "No", question="Are you willing to relocate?")
        return info, await _checked(page, "rel"), await _checked(page, "sp")

    info, relocate, sponsorship = asyncio.run(_with_page(work, _FLAT))
    assert "error" not in info, info
    assert relocate == "no" and sponsorship is None


def test_yes_no_buttons_are_found_under_their_question() -> None:
    async def work(page):
        info = await _force_click(page, "No", question="Are you over 18?")
        pressed = await page.evaluate("() => [document.getElementById('lic_no').getAttribute('aria-pressed'),"
                                      " document.getElementById('age_no').getAttribute('aria-pressed')]")
        return info, pressed

    info, pressed = asyncio.run(_with_page(work, _FLAT))
    assert "error" not in info and pressed == ["false", "true"], (info, pressed)


def test_yes_no_buttons_on_the_page_twice_without_a_question_are_refused() -> None:
    async def work(page):
        return await _force_click(page, "Yes")

    assert "question=" in asyncio.run(_with_page(work, _FLAT)).get("error", "")


def test_an_open_list_outside_the_form_is_used_for_its_question() -> None:
    async def work(page):
        info = await _force_click(page, "Turkish", question="Nationality")
        return info, await page.evaluate("() => document.getElementById('opt_tr').dataset.picked || null")

    info, picked = asyncio.run(_with_page(work, _FLAT))
    assert "error" not in info and picked == "1", info


def test_one_option_drawn_twice_is_not_two_questions() -> None:
    async def work(page):
        info = await _force_click(page, "No")
        return info, await page.evaluate("() => document.getElementById('sp_no').getAttribute('aria-checked')")

    info, checked = asyncio.run(_with_page(work, _ONE_QUESTION))
    assert "error" not in info and checked == "true", info


def test_a_question_that_is_not_on_the_page_falls_back_to_a_unique_option() -> None:
    async def work(page):
        info = await _force_click(page, "Referred by an employee", question="Who referred you to us?")
        return info, await _checked(page, "single")

    info, value = asyncio.run(_with_page(work))
    assert "error" not in info and value == "x", info


def test_a_question_that_is_not_on_the_page_with_an_ambiguous_option_is_an_error() -> None:
    async def work(page):
        return await _force_click(page, "No", question="Something not on this page")

    assert "Copy" in asyncio.run(_with_page(work)).get("error", "")


def test_the_linkedin_typeahead_treats_an_ambiguous_row_as_not_picked() -> None:
    from src.applicant.adapters.agent_adapter import _pick_failed

    assert _pick_failed('"Istanbul" is an option under 2 questions on this page. Call force_click_element again')
    assert _pick_failed("Element not found for text=\"x\"")
    assert not _pick_failed("CDP clicked LI[role=option] 'Istanbul, Türkiye'")


@pytest.mark.parametrize("question", [
    "(Required) Allow us to process your personal information.",
    "Allow us to process your personal information",
])
def test_a_consent_line_given_as_its_own_question_checks_its_box(question: str) -> None:
    async def work(page):
        info = await _force_click(page, "(Required) Allow us to process your personal information.", question=question)
        boxes = await page.evaluate("() => ['gdpr', 'stats'].map((id) => document.getElementById(id).checked)")
        return info, boxes

    info, boxes = asyncio.run(_with_page(work, _CONSENT_THEN_COOKIES))
    assert "error" not in info and boxes == [True, False], (info, boxes)


def test_a_real_question_is_still_used_when_its_option_is_short() -> None:
    async def work(page):
        await _force_click(page, "No", question="No")
        return await _checked(page, "sp"), await _checked(page, "uk")

    # "No" as its own question is not a consent line: two groups have it, so nothing is guessed.
    assert asyncio.run(_with_page(work)) == (None, None)


def test_a_second_click_on_a_ticked_consent_line_leaves_it_ticked() -> None:
    # Run 47365196155: the consent line was clicked again before Submit and the second click unticked it.
    async def work(page):
        first = await _force_click(page, "(Required) Allow us to process your personal information.")
        second = await _force_click(page, "(Required) Allow us to process your personal information.")
        return first, second, await page.evaluate("() => document.getElementById('gdpr').checked")

    first, second, ticked = asyncio.run(_with_page(work, _CONSENT_THEN_COOKIES))
    assert ticked and second.get("alreadyChecked"), (first, second)


def test_a_ticked_aria_checkbox_is_not_clicked_again() -> None:
    html = """<!doctype html><html><body>
      <div role=checkbox id=c aria-checked=true onclick="this.setAttribute('aria-checked', 'false')">I confirm the details are true</div>
    </body></html>"""

    async def work(page):
        info = await _force_click(page, "I confirm the details are true")
        return info, await page.evaluate("() => document.getElementById('c').getAttribute('aria-checked')")

    info, checked = asyncio.run(_with_page(work, html))
    assert checked == "true" and info.get("alreadyChecked"), info


def test_an_unticked_box_is_still_ticked_and_a_radio_is_still_clicked() -> None:
    async def work(page):
        await _force_click(page, "Yes", question="Do you need visa sponsorship?")
        await _force_click(page, "No", question="Do you need visa sponsorship?")
        return await _checked(page, "sp")

    assert asyncio.run(_with_page(work)) == "no"
