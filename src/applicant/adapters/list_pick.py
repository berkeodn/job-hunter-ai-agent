"""pick_from_list: open a dropdown by its element index and click the matching row, in one agent step.

Run 47351806707 (2026-12-04) spent 16 steps, about 2.5 minutes, on 8 diversity dropdowns: one step to
open each list and one to click its row, each step re-reading a 14-16K-token page. Lists whose rows exist
only while open (react-select and the like) are out of reach for browser-use's select_dropdown, which
reads rows that are already in the page.

The tool clicks the box, waits for rows, and clicks the row whose text is the answer (exact first, then
one that starts with it, then one that contains it). A list that shows rows only after typing gets the
answer typed into its focused box first. A native <select> goes to browser-use's select_dropdown.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from browser_use.agent.views import ActionResult

from .loop_watchdog import MISSING_INDEX

logger = logging.getLogger(__name__)

DESCRIPTION = (
    "Choose an answer from a dropdown or list box in one step: opens the box at index, types to filter when "
    "the list needs it, and clicks the row. option: the answer as the list words it ('Prefer not to say', "
    "'Turkish', '2 weeks'). Also for native selects. If it answers with the rows it saw, call it again "
    "with one of them."
)

# Rows to wait for after opening, and after typing: tries x pause.
_TRIES = 4
_PAUSE_S = 0.5
_SHOWN_ROWS = 20

# Finds the open list's rows and the one matching args.option. Returns JSON: {x, y, text} for a match,
# else {rows: [...], typable: bool}. typable = the focused box filters as you type (a combobox, or an
# empty text box: there the typed text is the answer).
PICK_ROW_JS = r"""(args) => {
    const fold = (s) => (s || '').replace(/\s+/g, ' ').replace(/\s*\*+\s*$/, '').trim().toLowerCase();
    const shown = (n) => {
        const r = n.getBoundingClientRect();
        const st = getComputedStyle(n);
        return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
    };
    const ROW = '[role="option"], [role="menuitem"], [role="menuitemradio"], [role="treeitem"], mat-option, '
        + '[class*="select__option"], [class*="-option"], [class*="__option"], .ant-select-item-option, '
        + '.choices__item--choice, [data-option-index], li[data-value]';
    const textOf = (n) => (n.innerText || n.textContent || '').trim();
    const owner = document.querySelector('[aria-expanded="true"][aria-controls], [aria-expanded="true"][aria-owns]');
    const ownedId = owner && (owner.getAttribute('aria-controls') || owner.getAttribute('aria-owns'));
    const owned = ownedId && document.getElementById(ownedId);
    let rows = [...(owned || document).querySelectorAll(ROW)].filter(shown);
    if (!rows.length) {
        for (const box of document.querySelectorAll('[role="listbox"], [role="menu"]')) {
            if (shown(box)) rows.push(...[...box.querySelectorAll('li')].filter(shown));
        }
    }
    rows = rows.filter((r) => !rows.some((o) => o !== r && r.contains(o)))
        .filter((r) => r.getAttribute('aria-disabled') !== 'true' && textOf(r));
    const want = fold(args.option);
    const pick = rows.find((r) => fold(textOf(r)) === want)
        || rows.find((r) => fold(textOf(r)).startsWith(want))
        || (want.length >= 3 ? rows.find((r) => fold(textOf(r)).includes(want)) : null);
    if (pick) {
        pick.scrollIntoView({block: 'nearest'});
        const b = pick.getBoundingClientRect();
        return JSON.stringify({x: b.left + b.width / 2, y: b.top + b.height / 2, text: textOf(pick).slice(0, 80)});
    }
    const a = document.activeElement;
    const box = a && a.matches('input:not([type]), input[type="text"], input[type="search"], [contenteditable="true"]')
        && !a.readOnly && !a.disabled;
    const filters = box && (a.getAttribute('role') === 'combobox' || a.hasAttribute('aria-autocomplete'));
    const typable = !!box && (filters || !(a.value || a.textContent || '').trim());
    return JSON.stringify({rows: rows.slice(0, args.limit).map((r) => textOf(r).slice(0, 80)), typable});
}"""


class ListOps(Protocol):
    """The browser operations pick_option needs (agent: SessionListOps; tests: a Playwright page)."""

    async def tag(self, index: int) -> str | None: ...
    async def select_native(self, index: int, option: str) -> ActionResult: ...
    async def open(self, index: int) -> str | None: ...
    async def evaluate(self, script: str, args: dict) -> Any: ...
    async def click_at(self, x: float, y: float) -> None: ...
    async def type_text(self, text: str) -> None: ...
    async def sleep(self, seconds: float) -> None: ...


async def _find(ops: ListOps, option: str) -> dict:
    """The matching row's place, or the rows shown; waits a little for rows to appear."""
    found: dict = {}
    for attempt in range(_TRIES):
        raw = await ops.evaluate(PICK_ROW_JS, {"option": option, "limit": _SHOWN_ROWS})
        found = json.loads(raw) if isinstance(raw, str) else (raw or {})
        if "x" in found or found.get("rows"):
            return found
        if attempt < _TRIES - 1:
            await ops.sleep(_PAUSE_S)
    return found


async def _click_row(ops: ListOps, found: dict, index: int) -> ActionResult:
    await ops.click_at(found["x"], found["y"])
    await ops.sleep(0.3)
    logger.info("pick_from_list: picked %r at index %d", found.get("text"), index)
    return ActionResult(extracted_content=f"Picked '{found.get('text', '')}' from the list at index {index}.")


async def pick_option(ops: ListOps, index: int, option: str) -> ActionResult:
    """Open the list at `index` and click the row reading `option`."""
    option = " ".join(str(option or "").split())
    if not option:
        return ActionResult(error="option is empty: give the answer as the list words it.")
    tag = await ops.tag(index)
    if tag is None:
        return ActionResult(error=f"Element index {index} {MISSING_INDEX}. Take the box's index from the "
                                  "current element list.")
    if tag == "select":
        return await ops.select_native(index, option)
    failed = await ops.open(index)
    if failed:
        return ActionResult(error=failed)
    first = await _find(ops, option)
    if "x" in first:
        return await _click_row(ops, first, index)
    if first.get("typable"):
        await ops.type_text(option)
        typed = await _find(ops, option)
        if "x" in typed:
            return await _click_row(ops, typed, index)
        if not typed.get("rows") and not first.get("rows"):
            return ActionResult(extracted_content=f"No list appeared; '{option}' is typed in the box at index {index}.")
    rows = first.get("rows") or []
    if rows:
        return ActionResult(error=f"No row '{option}' in the list at index {index}. Its rows: "
                                  + "; ".join(rows) + ". Call pick_from_list again with one of them as written.")
    return ActionResult(error=f"No list opened after clicking index {index}. A text box: type the answer with "
                              "input(). Otherwise click the box and pick the row you see.")


class SessionListOps:
    """pick_option's operations on browser-use's session: its own click and select_dropdown actions, CDP."""

    def __init__(self, browser_session: Any, registry: Any) -> None:
        self.session, self.registry = browser_session, registry

    async def tag(self, index: int) -> str | None:
        node = await self.session.get_element_by_index(index)
        return (getattr(node, "tag_name", "") or "").lower() if node is not None else None

    async def select_native(self, index: int, option: str) -> ActionResult:
        return await self.registry.execute_action("select_dropdown", {"index": index, "text": option},
                                                  browser_session=self.session)

    async def open(self, index: int) -> str | None:
        result = await self.registry.execute_action("click", {"index": index}, browser_session=self.session)
        return getattr(result, "error", None)

    async def evaluate(self, script: str, args: dict) -> Any:
        page = await self.session.get_current_page()
        return await page.evaluate(script, args)

    async def _cdp(self, method: str, params: dict) -> None:
        cdp = await self.session.get_or_create_cdp_session()
        await cdp.cdp_client.send_raw(method, params, session_id=cdp.session_id)

    async def click_at(self, x: float, y: float) -> None:
        for event in ("mousePressed", "mouseReleased"):
            await self._cdp("Input.dispatchMouseEvent",
                            {"type": event, "x": x, "y": y, "button": "left", "clickCount": 1})

    async def type_text(self, text: str) -> None:
        await self._cdp("Input.insertText", {"text": text})

    async def sleep(self, seconds: float) -> None:
        import asyncio

        await asyncio.sleep(seconds)
