"""The apply agent is stopped before it signs in to another site with the owner's LinkedIn account
(Diverse Jobs Matter, 2026-12-07). The OAuth addresses are the ones the agent opened that day,
with their tokens cut."""

import asyncio
import inspect

import pytest

from src.applicant.adapters import agent_adapter
from src.applicant.adapters.sign_in_guard import linkedin_sign_in_elsewhere, sign_in_stop_reason


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/uas/login?session_redirect=%2Foauth%2Fv2%2Flogin-success%3Fapp_id%3D203382692"
    "%26auth_type%3DAC",
    "https://www.linkedin.com/oauth/v2/authorization?response_type=code&client_id=X&redirect_uri=https%3A%2F%2F"
    "www.example.co.uk%2Flinkedin",
    "https://www.linkedin.com/oauth/v2/login-success?app_id=203382692&auth_type=AC",
    "https://linkedin.com/login?session_redirect=https%3A%2F%2Fwww.linkedin.com%2Foauth%2Fv2%2Fauthorization",
    "https://www.linkedin.com/uas/oauth2/authorization?client_id=X",
])
def test_a_linkedin_sign_in_for_another_site(url: str) -> None:
    assert linkedin_sign_in_elsewhere(url) is True


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/jobs/view/4123456789/",
    "https://www.linkedin.com/jobs/view/oauth-engineer-at-acme-4123456789/",
    "https://www.linkedin.com/jobs/search/?keywords=oauth%20engineer",
    "https://www.linkedin.com/login?session_redirect=%2Fjobs%2Fview%2F4123456789%2F",
    "https://www.linkedin.com/checkpoint/challenge/AgH",
    "https://boards.greenhouse.io/acme/jobs/123?gh_src=oauth",
    "https://www.example.co.uk/oauth/v2/authorization",
    "https://evil.example/linkedin.com/oauth/v2/authorization",
    "about:blank",
    "",
])
def test_not_a_linkedin_sign_in_for_another_site(url: str) -> None:
    assert linkedin_sign_in_elsewhere(url) is False


class _Session:
    def __init__(self, url: str | Exception) -> None:
        self._url = url

    async def get_current_page_url(self) -> str:
        if isinstance(self._url, Exception):
            raise self._url
        return self._url


class _Agent:
    def __init__(self, url: str | Exception) -> None:
        self.browser_session = _Session(url)


def test_the_stop_reason_names_the_sign_in() -> None:
    reason = asyncio.run(sign_in_stop_reason(_Agent("https://www.linkedin.com/oauth/v2/authorization?client_id=X")))
    assert reason is not None and "Sign in with LinkedIn" in reason


@pytest.mark.parametrize("agent", [_Agent("https://www.linkedin.com/jobs/view/1/"), _Agent(RuntimeError("closed")),
                                   object(), None])
def test_no_stop_reason_off_the_sign_in(agent: object) -> None:
    assert asyncio.run(sign_in_stop_reason(agent)) is None


def test_the_adapter_stops_the_run_and_reports_login_required() -> None:
    source = inspect.getsource(agent_adapter)
    assert "await sign_in_stop_reason(ag)" in source
    assert 'message=f"login_required:{sign_in_stop[0]}"' in source
