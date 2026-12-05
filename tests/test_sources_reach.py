"""Sources read every page of their eligibility filters: Himalayas (open to Türkiye), Jobicy (regions
that can hire from Türkiye), plus RemoteOK, Indeed and Bayt."""

import asyncio
import math
from datetime import date

import httpx
import pytest

from src.sources import himalayas, jobicy, jobspy_boards, landingjobs, remoteok
from src.sources.config import (
    HimalayasConfig,
    JobicyConfig,
    JobSpyConfig,
    JobSpySearch,
    LandingJobsConfig,
    RemoteOkConfig,
    load_sources_config,
)
from src.sources.pipeline import default_fetchers


def _run(handler, fetch):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch(client)
    return asyncio.run(go())


def _himalayas_job(n: int) -> dict:
    return {"title": f"Data Engineer {n}", "companyName": "Acme",
            "guid": f"https://himalayas.app/companies/acme/jobs/data-engineer-{n}"}


def test_himalayas_reads_pages_until_one_comes_back_empty() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen.append(params)
        page = int(params["page"])
        return httpx.Response(200, json={"jobs": [_himalayas_job(page * 10 + i) for i in range(2)] if page < 3 else []})

    cfg = HimalayasConfig(queries=("data engineer",), country="Turkey", max_pages=5)
    postings = _run(handler, lambda c: himalayas.fetch(c, cfg))
    assert len(postings) == 4
    assert [p["page"] for p in seen] == ["1", "2", "3"]
    assert seen[0]["country"] == "Turkey" and seen[0]["sort"] == "recent" and "limit" not in seen[0]


def test_himalayas_stops_at_max_pages() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"jobs": [_himalayas_job(page)]})

    cfg = HimalayasConfig(queries=("data engineer",), max_pages=2)
    assert len(_run(handler, lambda c: himalayas.fetch(c, cfg))) == 2


def test_jobicy_defaults_reach_every_region_open_to_turkiye() -> None:
    cfg = JobicyConfig()
    assert {"anywhere", "emea", "europe", "uk", "turkiye"} <= set(cfg.geos)
    assert set(cfg.industries) == {"data-science", "engineering"}


def test_jobicy_asks_all_regions_at_once_and_follows_the_cursor() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/jobs"
        params = dict(request.url.params)
        seen.append(params)
        if "tag" in params:
            return httpx.Response(200, json={"jobs": [{"id": 1, "jobTitle": "Data Engineer"}], "nextCursor": None})
        if "cursor" not in params:
            return httpx.Response(200, json={"jobs": [{"id": 2, "jobTitle": "AI Engineer"}], "nextCursor": "c2"})
        return httpx.Response(200, json={"jobs": [{"id": 3, "jobTitle": "AI Engineer"}], "nextCursor": None})

    cfg = JobicyConfig(tags=("data engineer",), geos=("anywhere", "turkiye"), industries=("data-science", "engineering"))
    postings = _run(handler, lambda c: jobicy.fetch(c, cfg))
    assert sorted(p.external_id for p in postings) == ["1", "2", "3"]
    region = [p for p in seen if "geo" in p]
    assert region[0]["geo"] == "anywhere,turkiye" and region[0]["industry"] == "data-science,engineering"
    assert region[1]["cursor"] == "c2" and region[1]["geo"] == "anywhere,turkiye"


def test_jobicy_cursor_pages_are_capped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = len(request.url.params.get("cursor", ""))
        return httpx.Response(200, json={"jobs": [{"id": 10 + n, "jobTitle": "AI Engineer"}], "nextCursor": "x" * (n + 1)})

    cfg = JobicyConfig(tags=(), geos=("anywhere",), industries=("engineering",), max_pages=3)
    assert len(_run(handler, lambda c: jobicy.fetch(c, cfg))) == 3


def test_landingjobs_asks_like_a_browser() -> None:
    agents: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        agents.append(request.headers["user-agent"])
        assert request.headers["accept"].startswith("application/json")
        return httpx.Response(200, json=[])

    _run(handler, lambda c: landingjobs.fetch(c, LandingJobsConfig(pages=1)))
    assert agents and agents[0].startswith("Mozilla/5.0")


REMOTEOK_FEED = [
    {"last_updated": 1764770000, "legal": "API Terms of Service: Please link back to the URL on Remote OK"},
    {"id": "1138457", "slug": "remote-senior-data-engineer-acme-1138457", "epoch": 1796221219,
     "date": "2026-12-02T14:20:19+00:00", "company": "Acme", "position": "Senior Data Engineer",
     "tags": ["data", "python"], "description": "<p>Build pipelines.</p><p>Visa sponsorship available.</p>",
     "location": "Worldwide", "apply_url": "https://remoteok.com/l/1138457",
     "url": "https://remoteok.com/remote-jobs/remote-senior-data-engineer-acme-1138457"},
    {"id": "1138458", "position": "", "company": "NoTitle"},
]


def test_remoteok_parse_skips_the_terms_notice_and_links_back_to_remote_ok() -> None:
    postings = remoteok.parse(REMOTEOK_FEED)
    assert len(postings) == 1
    p = postings[0]
    assert p.job_id == "remoteok:1138457" and p.title == "Senior Data Engineer" and p.company == "Acme"
    assert p.url.startswith("https://remoteok.com/remote-jobs/") and p.apply_url == "https://remoteok.com/l/1138457"
    assert p.remote is True and p.location == "Worldwide"
    assert "Build pipelines." in p.description and p.posted_at.year == 2026
    assert p.visa_sponsorship is True


def test_remoteok_fetch_reads_the_feed_once() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json=REMOTEOK_FEED)

    assert len(_run(handler, lambda c: remoteok.fetch(c, RemoteOkConfig()))) == 1
    assert calls == [remoteok.API_URL]


def _row(**over) -> dict:
    row = {"id": "in-abc123", "site": "indeed", "job_url": "https://uk.indeed.com/viewjob?jk=abc123",
           "job_url_direct": "https://boards.greenhouse.io/acme/jobs/1", "title": "Data Engineer",
           "company": "Acme Ltd", "location": "London, UK", "date_posted": date(2026, 12, 2),
           "is_remote": False, "description": "We offer visa sponsorship for this role."}
    return {**row, **over}


def test_jobspy_rows_become_postings() -> None:
    p = jobspy_boards.parse_rows([_row()], "indeed")[0]
    assert p.job_id == "indeed:in-abc123" and p.source == "indeed"
    assert p.url == "https://uk.indeed.com/viewjob?jk=abc123" and p.apply_url == "https://boards.greenhouse.io/acme/jobs/1"
    assert p.location == "London, UK" and p.company == "Acme Ltd" and p.remote is False
    assert p.posted_at.date() == date(2026, 12, 2) and p.posted_at.tzinfo is not None
    assert p.visa_sponsorship is True


def test_jobspy_rows_survive_missing_values() -> None:
    nan = math.nan
    rows = [_row(job_url_direct=nan, company=nan, location=None, date_posted=nan, is_remote=nan, description=nan),
            _row(id=None), _row(title=nan)]
    postings = jobspy_boards.parse_rows(rows, "bayt")
    assert len(postings) == 1
    p = postings[0]
    assert p.apply_url == p.url and p.company == "" and p.location == "" and p.posted_at is None
    assert p.remote is None and p.description == ""


def test_jobspy_fetch_runs_each_search_and_survives_a_failing_one(monkeypatch) -> None:
    asked: list[dict] = []

    def fake_scrape(**kwargs):
        asked.append(kwargs)
        if kwargs["search_term"] == "broken":
            raise RuntimeError("blocked")
        return [_row(id=f"in-{kwargs['search_term']}")], {}

    monkeypatch.setattr(jobspy_boards, "_scrape", fake_scrape)
    cfg = JobSpyConfig(searches=(JobSpySearch(term='"data engineer" "visa sponsorship"', country="uk"),
                                 JobSpySearch(term="broken", country="germany"),
                                 JobSpySearch(term="ai engineer", location="UAE")),
                       results_wanted=25, hours_old=48)
    postings = asyncio.run(jobspy_boards.fetch(None, cfg, site="indeed"))
    assert len(postings) == 2
    first = asked[0]
    assert first["site_name"] == "indeed" and first["country_indeed"] == "uk" and first["results_wanted"] == 25
    assert first["hours_old"] == 48 and first["description_format"] == "markdown" and first["verbose"] == 0
    assert "location" not in first and asked[2]["location"] == "UAE"


def test_jobspy_without_searches_asks_nothing(monkeypatch) -> None:
    monkeypatch.setattr(jobspy_boards, "_scrape", lambda **kw: pytest.fail("no search configured"))
    assert asyncio.run(jobspy_boards.fetch(None, JobSpyConfig(), site="bayt")) == []


def test_new_sources_are_fetched_and_can_be_turned_off() -> None:
    names = set(default_fetchers(load_sources_config({})))
    assert {"remoteok", "indeed", "bayt"} <= names
    off = load_sources_config({"remoteok": {"enabled": False}, "indeed": {"enabled": False}})
    assert not {"remoteok", "indeed"} & set(default_fetchers(off))
