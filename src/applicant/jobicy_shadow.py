"""Jobicy's "Apply Now" when it sits inside a shadow root (seen 2026-12-04, run 47372211284).

A closed shadow root is out of reach of the page's own scripts and of Playwright's locators, so the
code found no Apply Now, and the AI agent kept pressing "View safety guidance" next to it. The
browser's DOM view (CDP DOM.getDocument with pierce) still shows the button, and a mouse click at
its place on screen presses it as a member's click does (the page opened the employer only on a
trusted click).
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

_BARE_APPLY = re.compile(r"^apply now$", re.I)
_CLICKABLE = frozenset({"BUTTON", "A"})
_PAGE_MADE = frozenset({"open", "closed"})     # not the browser's own ("user-agent") roots


def _text(node: dict) -> str:
    if node.get("nodeType") == 3:
        return node.get("nodeValue") or ""
    return " ".join(_text(child) for child in node.get("children") or [])


def _is_control(node: dict) -> bool:
    flat = node.get("attributes") or []
    role = dict(zip(flat[::2], flat[1::2])).get("role")
    return node.get("nodeName") in _CLICKABLE or role == "button"


def shadow_apply_id(node: dict, inside: bool = False) -> int | None:
    """backendNodeId of a button or link reading just "Apply Now" inside a page-made shadow root of a
    DOM.getDocument(pierce=True) tree; None when there is none."""
    if inside and _is_control(node) and _BARE_APPLY.match(" ".join(_text(node).split())):
        return node.get("backendNodeId")
    for root in node.get("shadowRoots") or []:
        found = shadow_apply_id(root, True) if root.get("shadowRootType") in _PAGE_MADE else None
        if found:
            return found
    for child in node.get("children") or []:
        found = shadow_apply_id(child, inside)
        if found:
            return found
    return None


async def _with_cdp(page: Any, work: Any) -> Any:
    """`work(cdp)` on a DevTools session of `page`; None when the browser offers none (not Chromium)."""
    try:
        cdp = await page.context.new_cdp_session(page)
    except Exception as exc:  # noqa: BLE001 - another browser or a closed page: no shadow lookup
        logger.debug("No DevTools session for the Jobicy page: %s", exc)
        return None
    try:
        return await work(cdp)
    except Exception as exc:  # noqa: BLE001 - the page changed under us: nothing found this time
        logger.debug("Jobicy shadow lookup failed: %s", exc)
        return None
    finally:
        await cdp.detach()


async def _apply_id(cdp: Any) -> int | None:
    doc = await cdp.send("DOM.getDocument", {"depth": -1, "pierce": True})
    return shadow_apply_id(doc["root"])


async def find_shadow_apply(page: Any) -> ShadowApply | None:
    """The shadow-root Apply Now of `page` as a control `jobicy_link` can press, or None."""
    return ShadowApply(page) if await _with_cdp(page, _apply_id) else None


async def _centre(cdp: Any) -> tuple[float, float] | None:
    backend = await _apply_id(cdp)
    if not backend:
        return None
    await cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": backend})
    quad = (await cdp.send("DOM.getBoxModel", {"backendNodeId": backend}))["model"]["border"]
    return sum(quad[0::2]) / 4, sum(quad[1::2]) / 4


class ShadowApply:
    """Looks like the Playwright locators `jobicy_link` presses: no href, reads "Apply Now", and a click
    finds the button again (the page may have redrawn it) and clicks the middle of it with the mouse."""

    def __init__(self, page: Any) -> None:
        self.page = page

    async def get_attribute(self, _name: str) -> None:
        return None

    async def inner_text(self) -> str:
        return "Apply Now"

    async def is_visible(self) -> bool:
        return True

    async def click(self) -> None:
        point = await _with_cdp(self.page, _centre)
        if point is None:
            logger.info("Jobicy page: the shadow-root Apply Now was gone before the click")
            return
        logger.info("Jobicy page: pressing the Apply Now inside a shadow root")
        await self.page.mouse.click(*point)
