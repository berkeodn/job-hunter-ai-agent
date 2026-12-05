"""Shared browser stealth utilities for all adapters.

Provides anti-detection measures so headless Chromium looks like a regular
Chrome browser to bot-detection systems (LinkedIn, hCaptcha, etc.).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext, Playwright

from config import settings

logger = logging.getLogger(__name__)

SESSION_PATH = Path("linkedin_session.json")
# Cookie keys Playwright's storageState refuses: browser-use writes the session back during a run
# with partitionKey as an object (run 47391650410 stopped on it, 2026-12-04).
_COOKIE_STRIP_KEYS = frozenset({"partitionKey", "_crHasCrossSiteAncestor"})

_CHROME_VERSION = "124.0.0.0"

_USER_AGENT = (
    f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    f"AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/{_CHROME_VERSION} Safari/537.36"
)

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-infobars",
    "--disable-background-timer-throttling",
    "--disable-popup-blocking",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--window-size=1280,800",
]

_STEALTH_JS = """
// --- webdriver ---------------------------------------------------------------
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});

// --- chrome runtime ----------------------------------------------------------
window.chrome = {
    runtime: { onConnect: { addListener: () => {}, removeListener: () => {} },
               onMessage: { addListener: () => {}, removeListener: () => {} },
               sendMessage: () => {},
               connect: () => ({ onMessage: { addListener: () => {} } }) },
    loadTimes: () => ({ commitLoadTime: Date.now() / 1000 }),
    csi: () => ({ startE: Date.now(), onloadT: Date.now() }),
    app: { isInstalled: false, getDetails: () => null, getIsInstalled: () => false,
           installState: () => "disabled", runningState: () => "cannot_run" },
};

// --- plugins -----------------------------------------------------------------
Object.defineProperty(navigator, 'plugins', {
    get: () => {
        const plugins = [
            { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer',
              description: 'Portable Document Format',
              length: 1, item: () => ({type: 'application/pdf'}) },
            { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai',
              description: '', length: 1, item: () => ({type: 'application/pdf'}) },
            { name: 'Native Client', filename: 'internal-nacl-plugin',
              description: '', length: 2, item: () => ({type: 'application/x-nacl'}) },
        ];
        plugins.refresh = () => {};
        return plugins;
    }
});

// --- mimeTypes ---------------------------------------------------------------
Object.defineProperty(navigator, 'mimeTypes', {
    get: () => {
        const mimes = [
            { type: 'application/pdf', suffixes: 'pdf', description: 'Portable Document Format',
              enabledPlugin: { name: 'Chrome PDF Plugin' } },
        ];
        mimes.refresh = () => {};
        return mimes;
    }
});

// --- languages ---------------------------------------------------------------
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en', 'tr'] });
Object.defineProperty(navigator, 'language',  { get: () => 'en-US' });

// --- permissions -------------------------------------------------------------
const origQuery = window.navigator.permissions.query.bind(window.navigator.permissions);
window.navigator.permissions.query = (params) =>
    params.name === 'notifications'
        ? Promise.resolve({ state: Notification.permission })
        : origQuery(params);

// --- WebGL -------------------------------------------------------------------
const getParam = WebGLRenderingContext.prototype.getParameter;
WebGLRenderingContext.prototype.getParameter = function(p) {
    if (p === 37445) return 'Intel Inc.';
    if (p === 37446) return 'Intel Iris OpenGL Engine';
    return getParam.call(this, p);
};

// --- connection --------------------------------------------------------------
Object.defineProperty(navigator, 'connection', {
    get: () => ({ effectiveType: '4g', rtt: 50, downlink: 10, saveData: false })
});

// --- hardware concurrency & device memory ------------------------------------
Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
Object.defineProperty(navigator, 'deviceMemory',        { get: () => 8 });

// --- headless detection via iframe -------------------------------------------
// Some sites create an iframe and check navigator.webdriver inside it.
const _attachShadow = Element.prototype.attachShadow;
Element.prototype.attachShadow = function() {
    return _attachShadow.apply(this, arguments);
};

// --- screen dimensions (match viewport) --------------------------------------
Object.defineProperty(screen, 'width',    { get: () => 1280 });
Object.defineProperty(screen, 'height',   { get: () => 800 });
Object.defineProperty(screen, 'availWidth',  { get: () => 1280 });
Object.defineProperty(screen, 'availHeight', { get: () => 800 });
Object.defineProperty(screen, 'colorDepth',  { get: () => 24 });
Object.defineProperty(screen, 'pixelDepth',  { get: () => 24 });

// --- Notification ------------------------------------------------------------
if (!window.Notification) {
    window.Notification = { permission: 'default' };
}
"""


def session_state(path: Path) -> dict[str, Any] | None:
    """The saved session at `path` as Playwright takes it, or None (no file, or not a session)."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if path.exists():
            logger.warning("Saved session %s not used: %s", path.name, type(exc).__name__)
        return None
    if not isinstance(state, dict):
        logger.warning("Saved session %s not used: not a session", path.name)
        return None
    cookies = [{k: v for k, v in cookie.items() if k not in _COOKIE_STRIP_KEYS}
               for cookie in state.get("cookies") or [] if isinstance(cookie, dict)]
    return {**state, "cookies": cookies, "origins": _origins(state.get("origins"))}


def _origins(origins: Any) -> list[dict[str, Any]]:
    """Origins Playwright accepts: each with its address and a localStorage list (browser-use can leave it out)."""
    kept = []
    for origin in origins if isinstance(origins, list) else []:
        if not isinstance(origin, dict) or not isinstance(origin.get("origin"), str):
            continue
        storage = origin.get("localStorage")
        items = [item for item in storage if isinstance(item, dict)] if isinstance(storage, list) else []
        kept.append({**origin, "localStorage": items})
    return kept


async def create_stealth_context(
    pw: Playwright,
    *,
    locale: str = "en-US",
    timezone: str = "Europe/Istanbul",
) -> tuple:
    """Launch browser + context with full stealth.

    If linkedin_session.json exists, loads saved cookies/localStorage
    so LinkedIn recognises the browser as a returning device.

    Returns (browser, context) — caller is responsible for closing.
    """
    browser = await pw.chromium.launch(
        headless=settings.headless,
        args=_LAUNCH_ARGS,
    )

    ctx_kwargs: dict = dict(
        user_agent=_USER_AGENT,
        viewport={"width": 1280, "height": 800},
        locale=locale,
        timezone_id=timezone,
        color_scheme="light",
        java_script_enabled=True,
        bypass_csp=False,
        extra_http_headers={
            "Accept-Language": "en-US,en;q=0.9,tr;q=0.8",
        },
    )
    state = session_state(SESSION_PATH)
    if state is not None:
        ctx_kwargs["storage_state"] = state

    context: BrowserContext = await browser.new_context(**ctx_kwargs)
    await context.add_init_script(_STEALTH_JS)
    return browser, context
