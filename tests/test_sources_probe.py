import asyncio
from datetime import datetime, timezone

import httpx

from src.matcher.profile import Profile
from src.sources import probe
from src.sources.models import Posting

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def _posting(title: str, apply_url: str) -> Posting:
    return Posting(source="t", external_id=title, title=title, company="C", location="Remote", url=apply_url,
                   apply_url=apply_url, remote=True, posted_at=NOW)


def test_probe_counts_and_follows_apply_links(capsys) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "board.test":
            return httpx.Response(200, text="<p>Log in to apply</p>")
        return httpx.Response(200, text="<form>Apply</form>")

    async def fetch(client, cfg):
        return [_posting("Senior Data Engineer", "https://jobs.lever.co/acme/1"),
                _posting("AI Engineer", "https://board.test/job/2"), _posting("Sales Lead", "https://x.test/3"),
                _posting("Data Scientist", "https://x.test/4"),
                Posting(source="t", external_id="5", title="Data Engineer", company="C", location="Remote",
                        url="https://x.test/5", remote=True, posted_at=datetime(2026, 10, 1, tzinfo=timezone.utc))]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await probe.probe_source(client, "demo", fetch, Profile(), NOW)

    asyncio.run(run())
    out = capsys.readouterr().out
    assert "demo: 5 fetched, 3 wanted titles, 2 kept" in out
    assert "demo dropped after the title: [('older than 14 days', 1)]" in out
    assert "demo titles in the field the title filter drops: ['Data Scientist']" in out
    assert "jobs.lever.co -> 200 jobs.lever.co\n" in out
    assert "board.test -> 200 board.test (asks for an account)" in out


def test_a_failing_source_is_reported_and_the_probe_goes_on(capsys) -> None:
    async def fetch(client, cfg):
        raise RuntimeError("HTTP 403")

    asyncio.run(probe.probe_source(None, "demo", fetch, Profile(), NOW))
    assert "demo: FAILED RuntimeError: HTTP 403" in capsys.readouterr().out


def test_jobicy_apply_tags_are_found_in_the_page() -> None:
    page = ('<a href="/jobs/1">Apply now ></a><div class="x"><button id="jv-open-apply-auth" '
            'data-job="1"><span>Apply Now</span></button></div>')
    tags = [m.group(0) for m in probe._JOBICY_APPLY_TAG.finditer(page)]
    assert tags == ['<a href="/jobs/1">Apply now',
                    '<div class="x"><button id="jv-open-apply-auth" data-job="1"><span>Apply Now']
