"""pick_from_list on local dropdowns in a real browser: open by index, filter when needed, click the row.

Run 47351806707 spent 16 steps (about 2.5 minutes) on 8 diversity dropdowns, one step to open each list
and one to click its row. Skipped when no Chrome/Chromium starts.
"""

import asyncio

import pytest
from browser_use.agent.views import ActionResult

from src.applicant.adapters.list_pick import pick_option
from src.applicant.adapters.loop_watchdog import MISSING_INDEX

# A react-select style list: rows exist only while open, classes like css-xxxx-option, a focused input.
_REACT_LIKE = """<!doctype html><html><body><form>
  <label id=g_l>Gender Identity</label>
  <div class=select__control data-idx=1 tabindex=0><div id=g_val>Select...</div>
    <input class=select__input id=g_in aria-autocomplete=list style="width:2px;opacity:0"></div>
  <label id=e_l>Ethnic Origin</label>
  <div class=select__control data-idx=2 tabindex=0><div id=e_val>Select...</div>
    <input class=select__input id=e_in aria-autocomplete=list style="width:2px;opacity:0"></div>
  <ul role=listbox hidden><li role=option>Prefer not to say</li></ul>
</form>
<script>
function render(ctl, valId, rows, filter) {
  document.querySelectorAll('.select__menu').forEach((m) => m.remove());
  const menu = document.createElement('div'); menu.className = 'select__menu css-26l3qy-menu';
  for (const r of rows.filter((x) => x.toLowerCase().includes(filter.toLowerCase()))) {
    const o = document.createElement('div'); o.className = 'css-1n7v3ny-option'; o.textContent = r;
    o.addEventListener('click', () => { document.getElementById(valId).textContent = r; menu.remove(); });
    menu.appendChild(o);
  }
  ctl.after(menu);
}
function wire(idx, valId, inId, rows) {
  const ctl = document.querySelector(`[data-idx='${idx}']`), input = document.getElementById(inId);
  ctl.addEventListener('click', () => { render(ctl, valId, rows, ''); input.focus(); });
  input.addEventListener('input', () => render(ctl, valId, rows, input.value));
}
wire(1, 'g_val', 'g_in', ['Male', 'Female', 'Non-binary', 'Prefer not to say']);
wire(2, 'e_val', 'e_in', ['Asian', 'Black', 'White', 'Mixed', 'Prefer Not To Say']);
</script></body></html>"""

# A searchable list that shows rows only after typing, and a native select, and a plain text box.
_SEARCH_AND_NATIVE = """<!doctype html><html><body><form>
  <label for=nat>Nationality</label>
  <input role=combobox data-idx=3 id=nat aria-controls=nat_list aria-expanded=false autocomplete=off>
  <ul role=listbox id=nat_list hidden></ul>
  <label for=notice>Notice period</label>
  <select data-idx=4 id=notice><option>Select</option><option>1 month</option><option>2 weeks</option></select>
  <label for=town>Town</label><input type=text data-idx=5 id=town>
  <label for=filled>Filled</label><input type=text data-idx=6 id=filled value="already here">
</form>
<script>
const all = ['British', 'Irish', 'Turkish', 'Turkmen', 'Other'];
const inp = document.getElementById('nat'), ul = document.getElementById('nat_list');
inp.addEventListener('input', () => {
  const f = inp.value.toLowerCase(); ul.innerHTML = '';
  if (!f) { ul.hidden = true; inp.setAttribute('aria-expanded', 'false'); return; }
  for (const r of all.filter((x) => x.toLowerCase().includes(f))) {
    const li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = r;
    li.addEventListener('click', () => { inp.value = r; inp.dataset.picked = r; ul.hidden = true; });
    ul.appendChild(li);
  }
  ul.hidden = false; inp.setAttribute('aria-expanded', 'true');
});
</script></body></html>"""


class PageOps:
    """pick_option's browser operations on a Playwright page; data-idx stands in for the element index."""

    def __init__(self, page) -> None:
        self.page = page
        self.native: list[tuple[int, str]] = []

    async def tag(self, index: int) -> str | None:
        return await self.page.evaluate(
            "(i) => { const el = document.querySelector(`[data-idx='${i}']`); return el ? el.tagName.toLowerCase() : null; }",
            index)

    async def select_native(self, index: int, option: str) -> ActionResult:
        self.native.append((index, option))
        await self.page.select_option(f"[data-idx='{index}']", label=option)
        return ActionResult(extracted_content=f"selected {option}")

    async def open(self, index: int) -> str | None:
        await self.page.click(f"[data-idx='{index}']")
        return None

    async def evaluate(self, script: str, args: dict) -> str:
        return await self.page.evaluate(script, args)

    async def click_at(self, x: float, y: float) -> None:
        await self.page.mouse.click(x, y)

    async def type_text(self, text: str) -> None:
        await self.page.keyboard.insert_text(text)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(min(seconds, 0.1))


async def _with_page(html: str, work):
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
            await page.set_content(html)
            return await work(page, PageOps(page))
        finally:
            await browser.close()


def _text(page, element_id: str):
    return page.evaluate(f"() => document.getElementById('{element_id}').textContent")


def test_a_list_that_opens_on_click_is_picked_in_one_call() -> None:
    async def work(page, ops):
        result = await pick_option(ops, 2, "Prefer Not To Say")
        return result, await _text(page, "e_val"), await _text(page, "g_val")

    result, ethnic, gender = asyncio.run(_with_page(_REACT_LIKE, work))
    assert result.error is None and "Prefer Not To Say" in result.extracted_content
    assert (ethnic, gender) == ("Prefer Not To Say", "Select...")


def test_the_row_is_matched_whatever_its_case_and_spacing() -> None:
    async def work(page, ops):
        await pick_option(ops, 1, "  prefer NOT to say ")
        return await _text(page, "g_val")

    assert asyncio.run(_with_page(_REACT_LIKE, work)) == "Prefer not to say"


def test_male_is_not_taken_for_female() -> None:
    async def work(page, ops):
        await pick_option(ops, 1, "Male")
        return await _text(page, "g_val")

    assert asyncio.run(_with_page(_REACT_LIKE, work)) == "Male"


def test_a_row_that_is_not_in_the_list_is_an_error_naming_the_rows() -> None:
    async def work(page, ops):
        return await pick_option(ops, 1, "Agender"), await _text(page, "g_val")

    result, gender = asyncio.run(_with_page(_REACT_LIKE, work))
    assert result.error and "Non-binary" in result.error and "Prefer not to say" in result.error
    assert gender == "Select..."


def test_a_list_that_shows_rows_only_after_typing_is_filtered_then_picked() -> None:
    async def work(page, ops):
        result = await pick_option(ops, 3, "Turkish")
        return result, await page.evaluate("() => document.getElementById('nat').dataset.picked || null")

    result, picked = asyncio.run(_with_page(_SEARCH_AND_NATIVE, work))
    assert result.error is None and picked == "Turkish", result


def test_a_native_select_is_set_by_its_option_text() -> None:
    async def work(page, ops):
        result = await pick_option(ops, 4, "2 weeks")
        return result, ops.native, await page.evaluate("() => document.getElementById('notice').value")

    result, native, value = asyncio.run(_with_page(_SEARCH_AND_NATIVE, work))
    assert native == [(4, "2 weeks")] and value == "2 weeks"


def test_an_empty_text_box_gets_the_answer_typed_like_the_task_says() -> None:
    async def work(page, ops):
        result = await pick_option(ops, 5, "Leeds")
        return result, await page.evaluate("() => document.getElementById('town').value")

    result, value = asyncio.run(_with_page(_SEARCH_AND_NATIVE, work))
    assert value == "Leeds" and result.error is None and "typed" in result.extracted_content


def test_a_filled_text_box_is_not_typed_into() -> None:
    async def work(page, ops):
        result = await pick_option(ops, 6, "Leeds")
        return result, await page.evaluate("() => document.getElementById('filled').value")

    result, value = asyncio.run(_with_page(_SEARCH_AND_NATIVE, work))
    assert value == "already here" and result.error and "No list" in result.error


def test_an_index_that_is_not_on_the_page_reads_like_browser_uses_own_message() -> None:
    async def work(page, ops):
        return await pick_option(ops, 99, "Male")

    result = asyncio.run(_with_page(_REACT_LIKE, work))
    assert result.error and MISSING_INDEX in result.error


def test_an_empty_option_is_refused() -> None:
    async def work(page, ops):
        return await pick_option(ops, 1, "  ")

    assert asyncio.run(_with_page(_REACT_LIKE, work)).error


def test_the_agent_can_use_it_with_private_values_and_the_field_guard() -> None:
    from src.applicant.adapters.agent_secrets import FORM_ACTIONS

    assert "pick_from_list" in FORM_ACTIONS


def test_the_agent_registers_the_tool_and_takes_several_actions_a_step() -> None:
    from pathlib import Path

    from config import Settings

    src = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text("utf-8")
    assert "async def pick_from_list(" in src
    assert "max_actions_per_step=settings.agent_max_actions_per_step," in src
    assert Settings().agent_max_actions_per_step >= 6


def test_the_task_asks_for_one_step_per_visible_group_of_fields_and_names_the_tool() -> None:
    from src.applicant.adapters.agent_task import FIELD_RULES

    assert "pick_from_list(index=" in FIELD_RULES
    assert "in one step" in FIELD_RULES
    assert "indices change after every action" not in FIELD_RULES      # it kept models at one action a step
