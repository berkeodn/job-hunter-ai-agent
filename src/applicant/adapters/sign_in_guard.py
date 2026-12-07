"""Stop the apply agent before it signs in to another site with the owner's LinkedIn account.

Diverse Jobs Matter, 2026-12-07: the employer's page wanted an account; the agent clicked 'Sign in with
LinkedIn', typed the LinkedIn password on LinkedIn's login page, pressed Allow on the consent page and was
signed up there, and the site posted the CV as a resume. Motability Operations (Eploy) went the same way
in that run. The task already said never to create an account. LinkedIn's OAuth pages only ever serve a
sign-in for another site, so the run stops on them, whatever the model plans to do next.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import parse_qs, urlsplit

logger = logging.getLogger(__name__)

_OAUTH_PATHS = ("/oauth/", "/uas/oauth")
STOP_REASON = ("the site asks for an account through 'Sign in with LinkedIn'; "
               "the run stopped before signing in")


def _is_linkedin(host: str) -> bool:
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _is_oauth(path: str) -> bool:
    return path.lower().startswith(_OAUTH_PATHS)


def linkedin_sign_in_elsewhere(url: str) -> bool:
    """True on LinkedIn's OAuth pages, and on its login page when the login leads to one."""
    parts = urlsplit(url or "")
    if not _is_linkedin((parts.hostname or "").lower()):
        return False
    if _is_oauth(parts.path):
        return True
    redirects = parse_qs(parts.query).get("session_redirect", [])
    return any(_is_oauth(urlsplit(target).path) for target in redirects)


async def sign_in_stop_reason(agent: Any) -> str | None:
    """Why the run must stop now, or None. Asked before every step and every action."""
    session = getattr(agent, "browser_session", None)
    if session is None:
        return None
    try:
        url = await session.get_current_page_url()
    except Exception as exc:  # noqa: BLE001 - the page may be closing; the next check reads it again
        logger.debug("Sign-in guard could not read the page address: %s", exc)
        return None
    return STOP_REASON if linkedin_sign_in_elsewhere(url) else None
