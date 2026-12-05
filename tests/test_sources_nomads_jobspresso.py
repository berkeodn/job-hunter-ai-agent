import asyncio
import json
from datetime import datetime, timezone

import httpx

from src.sources import jobspresso, workingnomads
from src.sources.config import DEFAULT_TITLE_PATTERNS, JobspressoConfig, WorkingNomadsConfig, load_sources_config
from src.sources.pipeline import default_fetchers

NOMADS = [
    {
        "url": "https://www.workingnomads.com/job/go/1234567/",
        "title": "Senior Data Engineer",
        "description": "<p>Build pipelines. We offer <b>visa sponsorship</b>.</p>",
        "company_name": "Acme",
        "category_name": "Development",
        "tags": "python,sql",
        "location": "Europe",
        "pub_date": "2026-12-02T10:00:00-05:00",
    },
    {"url": "https://www.workingnomads.com/job/go/7/", "title": "AI Engineer", "company_name": "B",
     "location": "", "pub_date": "2026-12-01T08:00:00Z", "description": ""},
    {"url": "", "title": "No link"},
    "not a job",
]

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:job_listing="https://jobspresso.co/job_listing/">
<channel><title>Jobspresso</title>
<item>
  <title>Data Engineer</title>
  <link>https://jobspresso.co/job/acme-data-engineer/</link>
  <pubDate>Tue, 02 Dec 2026 09:00:00 +0000</pubDate>
  <description>Short</description>
  <content:encoded><![CDATA[<p>Remote data role.</p>]]></content:encoded>
  <job_listing:company>Acme</job_listing:company>
  <job_listing:location>Anywhere</job_listing:location>
</item>
<item>
  <title>Customer Success Manager</title>
  <link>https://jobspresso.co/job/b-csm/</link>
  <pubDate>Tue, 02 Dec 2026 08:00:00 +0000</pubDate>
</item>
<item><title></title><link>https://jobspresso.co/job/empty/</link></item>
</channel></rss>"""

PAGE = """<div class="job_application application">
  <a class="application_button button" href="https://jobs.lever.co/acme/abc-123" target="_blank">
    Apply for job
  </a></div>"""


def test_working_nomads_parses_jobs_and_skips_bad_items() -> None:
    first, second = workingnomads.parse(NOMADS)
    assert (first.source, first.external_id, first.title, first.company) == (
        "workingnomads", "1234567", "Senior Data Engineer", "Acme")
    assert first.location == "Europe" and first.remote is True
    assert first.apply_url == first.url == "https://www.workingnomads.com/job/go/1234567/"
    assert first.posted_at == datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)
    assert "Build pipelines" in first.description and "<p>" not in first.description
    assert first.visa_sponsorship is True
    assert second.location == "Remote" and second.external_id == "7"


def test_working_nomads_ignores_a_non_list_answer() -> None:
    assert workingnomads.parse({"detail": "error"}) == []


SEARCH = {"hits": {"hits": [
    {"_source": {"id": 1234567, "slug": "senior-data-engineer-acme", "title": "Senior Data Engineer",
                 "company": "Acme", "description": "<p>Pipelines.</p>", "locations": ["Europe"],
                 "location_base": "", "pub_date": "2026-12-02T10:00:00Z",
                 "apply_url": "https://jobs.lever.test/acme/1"}},
    {"_source": {"id": 7, "slug": "ai-engineer-b", "title": "AI Engineer", "company": "B",
                 "locations": [], "location_base": "USA", "pub_date": "2026-12-01T08:00:00Z", "apply_url": ""}},
    {"_source": {"id": 8, "title": ""}},
    {"_score": 1},
]}}


def test_working_nomads_search_hits_become_postings() -> None:
    first, second = workingnomads.parse_search(SEARCH)
    assert (first.source, first.external_id, first.title, first.company) == (
        "workingnomads", "1234567", "Senior Data Engineer", "Acme")
    assert first.url == "https://www.workingnomads.com/jobs/senior-data-engineer-acme"
    assert first.apply_url == "https://jobs.lever.test/acme/1"          # straight to the employer
    assert first.location == "Europe" and first.description == "Pipelines."
    assert first.posted_at == datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    assert second.location == "USA" and second.apply_url == second.url
    assert workingnomads.parse_search({"error": "x"}) == []


def test_working_nomads_searches_each_query_by_title(monkeypatch) -> None:
    bodies: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=SEARCH)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await workingnomads.fetch(client, WorkingNomadsConfig(queries=("data engineer", "ai engineer")))

    postings = asyncio.run(run())
    assert len(postings) == 2                                            # the same jobs from both searches
    assert [b["query"]["match_phrase"]["title"] for b in bodies] == ["data engineer", "ai engineer"]
    assert bodies[0]["size"] == 100 and bodies[0]["sort"] == [{"pub_date": {"order": "desc"}}]


def test_working_nomads_falls_back_to_the_latest_jobs_list(monkeypatch) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, json=NOMADS)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await workingnomads.fetch(client, WorkingNomadsConfig(queries=("data engineer",)))

    assert [p.external_id for p in asyncio.run(run())] == ["1234567", "7"]


def test_jobspresso_reads_company_and_location_from_its_namespace() -> None:
    data, other = jobspresso.parse(FEED)
    assert (data.source, data.external_id, data.title) == ("jobspresso", "acme-data-engineer", "Data Engineer")
    assert (data.company, data.location) == ("Acme", "Anywhere")
    assert data.description == "Remote data role."
    assert data.posted_at == datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
    assert other.location == "Remote" and other.company == ""


def test_jobspresso_bad_feed_is_a_source_error() -> None:
    try:
        jobspresso.parse("<html>Cloudflare")
    except Exception as exc:  # noqa: BLE001
        assert type(exc).__name__ == "SourceError"
    else:
        raise AssertionError("expected SourceError")


def test_jobspresso_apply_link_is_the_employers_page() -> None:
    assert jobspresso.apply_link(PAGE) == "https://jobs.lever.co/acme/abc-123"
    assert jobspresso.apply_link('<a href="https://jobspresso.co/x">Apply for job</a>') is None
    assert jobspresso.apply_link("<p>Email jobs@acme.test</p>") is None


def test_jobspresso_fetch_reads_the_apply_link_only_for_wanted_titles(monkeypatch) -> None:
    monkeypatch.setattr(jobspresso, "_PAGE_DELAY_S", 0)
    pages: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("feed") == "job_feed":
            return httpx.Response(200, text=FEED)
        pages.append(str(request.url))
        return httpx.Response(200, text=PAGE)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await jobspresso.fetch(client, JobspressoConfig(queries=("data engineer", "ai engineer")),
                                          DEFAULT_TITLE_PATTERNS)

    postings = asyncio.run(run())
    by_title = {p.title: p for p in postings}
    assert len(postings) == 2  # the same job from two searches counts once
    assert by_title["Data Engineer"].apply_url == "https://jobs.lever.co/acme/abc-123"
    assert by_title["Customer Success Manager"].apply_url == "https://jobspresso.co/job/b-csm/"
    assert pages == ["https://jobspresso.co/job/acme-data-engineer/"]


def test_new_boards_are_fetched_and_the_probe_sees_disabled_ones() -> None:
    assert {"workingnomads", "jobspresso"} <= set(default_fetchers(load_sources_config({})))
    off = load_sources_config({"workingnomads": {"enabled": False}, "remotive": {"enabled": False}})
    assert not {"workingnomads", "remotive"} & set(default_fetchers(off))
    assert {"workingnomads", "remotive"} <= set(default_fetchers(off, include_disabled=True))
