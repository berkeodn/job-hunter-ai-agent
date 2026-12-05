import json
from datetime import datetime
from pathlib import Path

from src.sources import arbeitnow, ats, himalayas, hn, remotive

FIX = Path(__file__).parent / "fixtures" / "sources"


def _load(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_himalayas_parse() -> None:
    postings = himalayas.parse(_load("himalayas.json"))
    assert len(postings) == 4
    p = postings[2]
    assert p.source == "himalayas"
    assert p.title == "Senior Data Engineer, Customer & Data"
    assert p.company == "Bluprintx"
    assert p.remote is True
    assert "Turkey" in p.location_restrictions
    assert p.job_id.startswith("himalayas:")
    assert isinstance(p.posted_at, datetime)
    assert p.url.startswith("https://himalayas.app/")


def test_remotive_parse() -> None:
    postings = remotive.parse(_load("remotive.json"))
    assert [p.location for p in postings][:2] == ["Worldwide", "Europe, EMEA, Germany, European timezones"]
    assert postings[0].job_id == "remotive:2091165"
    assert all(p.remote for p in postings)


def test_arbeitnow_parse_reads_visa_from_text() -> None:
    postings = arbeitnow.parse(_load("arbeitnow.json"), visa_filter=True)
    assert len(postings) == 3
    assert postings[0].location == "Hub - Berlin"
    assert postings[0].remote is False
    assert postings[0].visa_sponsorship is None          # the posting never mentions a visa
    assert postings[0].job_id.startswith("arbeitnow:software-engineer-front-end-berlin")
    row = {"slug": "x-1", "title": "Data Engineer", "description": "<p>We offer visa sponsorship.</p>"}
    assert arbeitnow.parse({"data": [row]}, visa_filter=True)[0].visa_sponsorship is True
    assert arbeitnow.parse({"data": [row]}, visa_filter=False)[0].visa_sponsorship is None


def test_job_ids_fit_a_telegram_button() -> None:
    long_slug = "sales-development-representative-german-speaking-berlin-15417"
    p = arbeitnow.parse({"data": [{"slug": long_slug, "title": "T"}]}, visa_filter=False)[0]
    assert len(f"apply:{p.job_id}".encode()) <= 64
    assert p.job_id == arbeitnow.parse({"data": [{"slug": long_slug, "title": "T"}]}, visa_filter=False)[0].job_id
    short = arbeitnow.parse({"data": [{"slug": "a-1", "title": "T"}]}, visa_filter=False)[0]
    assert short.job_id == "arbeitnow:a-1"


def test_himalayas_ids_include_the_company() -> None:
    jobs = [
        {"title": "Senior Data Engineer", "guid": "https://himalayas.app/companies/acme/jobs/senior-data-engineer"},
        {"title": "Senior Data Engineer", "guid": "https://himalayas.app/companies/globex/jobs/senior-data-engineer"},
    ]
    ids = {p.job_id for p in himalayas.parse({"jobs": jobs})}
    assert len(ids) == 2


def test_himalayas_location_uses_timezones_and_ellipsis_only_when_cut() -> None:
    base = {"title": "Data Engineer", "guid": "https://himalayas.app/companies/a/jobs/b"}
    tz = himalayas.parse({"jobs": [{**base, "timezoneRestrictions": [-8, -5]}]})[0]
    assert tz.location == "Remote (timezones UTC-8 to UTC-5)"
    few = himalayas.parse({"jobs": [{**base, "locationRestrictions": ["Germany", "Turkey"]}]})[0]
    assert few.location == "Remote (Germany, Turkey)"


def test_greenhouse_parse() -> None:
    postings = ats.parse_greenhouse(_load("greenhouse.json"), "anthropic")
    assert postings[0].job_id == "greenhouse:anthropic:5456619008"
    assert postings[0].location == "San Francisco, CA | Seattle, WA"
    assert postings[0].company == "Anthropic"
    assert postings[0].apply_url == postings[0].url


def test_greenhouse_description_is_plain_text() -> None:
    postings = ats.parse_greenhouse(_load("greenhouse.json"), "anthropic")
    assert "<div" not in postings[0].description
    assert "<strong>" not in postings[0].description


def test_greenhouse_null_location_name_is_tolerated() -> None:
    data = {"jobs": [{"id": 1, "title": "Data Engineer", "location": {"name": None}}]}
    assert ats.parse_greenhouse(data, "acme")[0].location == ""


def test_lever_description_includes_requirement_lists() -> None:
    job = {"id": "1", "text": "Data Engineer", "descriptionPlain": "Intro.",
           "lists": [{"text": "Requirements", "content": "<li>Python</li><li>Visa sponsorship available</li>"}],
           "additionalPlain": "Closing.", "categories": {"allLocations": [None, "London"]}}
    p = ats.parse_lever([job], "acme")[0]
    assert "Requirements" in p.description and "Python" in p.description and "Closing." in p.description
    assert p.location == "London"


def test_lever_parse() -> None:
    postings = ats.parse_lever(_load("lever.json"), "palantir")
    assert postings[1].location == "London, United Kingdom"
    assert postings[1].remote is False
    assert postings[1].apply_url.endswith("/apply")
    assert postings[1].company == "Palantir"


def test_ashby_parse() -> None:
    postings = ats.parse_ashby(_load("ashby.json"), "openai")
    assert postings[0].remote is False   # isRemote=True but workplaceType=Hybrid
    assert postings[0].apply_url.endswith("/application")
    assert postings[0].company == "Openai"


def test_hn_latest_thread_id_skips_who_wants_to_be_hired() -> None:
    assert hn.latest_thread_id(_load("hn_search.json")) == 50716606


def test_hn_parse_thread_flags_remote_and_visa() -> None:
    postings = hn.parse_thread(_load("hn_item.json"))
    by_company = {p.company: p for p in postings}
    assert by_company["We The Flywheel"].remote is True
    assert by_company["We The Flywheel"].title == "Agentic QA Engineer"
    mesmer = by_company["Mesmer (YC P25)"]
    assert mesmer.visa_sponsorship is True
    assert mesmer.remote is False
    assert "Berlin" in mesmer.location
    assert mesmer.url == "https://news.ycombinator.com/item?id=50716965"
    assert "<p>" not in mesmer.description


def test_hn_negated_tags_are_not_offers() -> None:
    item = {"children": [
        {"id": 1, "created_at_i": 1795000000, "text": "Acme | Data Engineer | New York | ONSITE | NO VISA | NO REMOTE"},
        {"id": 2, "created_at_i": 1795000000, "text": "Globex | ML Engineer | Berlin | VISA | REMOTE"},
    ]}
    by_company = {p.company: p for p in hn.parse_thread(item)}
    assert by_company["Acme"].visa_sponsorship is False
    assert by_company["Acme"].remote is False
    assert by_company["Globex"].visa_sponsorship is True
    assert by_company["Globex"].remote is True


def test_one_malformed_board_does_not_drop_the_others(monkeypatch) -> None:
    import asyncio

    from src.sources.config import AtsConfig

    async def fake_get_json(client, url, params=None):
        if "broken" in url:
            return {"jobs": "not-a-list-of-dicts"}
        return {"jobs": [{"id": 1, "title": "Data Engineer", "location": {"name": "Berlin"}}]}

    monkeypatch.setattr(ats, "get_json", fake_get_json)
    postings = asyncio.run(ats.fetch(None, AtsConfig(greenhouse=("broken", "good"))))
    assert [p.job_id for p in postings] == ["greenhouse:good:1"]


# ── We Work Remotely, Jobicy, Landing.jobs (added 2026-12-03) ──────────────

def test_weworkremotely_parse() -> None:
    from src.sources import weworkremotely

    postings = weworkremotely.parse((FIX / "weworkremotely.xml").read_text(encoding="utf-8"))
    assert len(postings) == 2
    p = postings[0]
    assert (p.company, p.title) == ("Arcadia", "VBC Modeling Actuary")    # "Company: Title"
    assert p.location == "USA Only" and p.remote is True
    assert p.url.startswith("https://weworkremotely.com/") and p.apply_url == p.url
    assert p.job_id.startswith("weworkremotely:")
    assert isinstance(p.posted_at, datetime) and p.posted_at.tzinfo is not None
    assert "<" not in p.description


def test_weworkremotely_title_without_company_and_bad_xml() -> None:
    import pytest

    from src.sources import weworkremotely
    from src.sources.http import SourceError

    rss = ("<rss><channel><item><title>Data Engineer</title><region>EMEA Only</region>"
           "<guid>https://weworkremotely.com/remote-jobs/acme-data-engineer</guid></item>"
           "<item><title>No link</title></item></channel></rss>")
    [p] = weworkremotely.parse(rss)
    assert (p.company, p.title, p.location) == ("", "Data Engineer", "EMEA Only")
    assert p.job_id == "weworkremotely:acme-data-engineer"
    with pytest.raises(SourceError):
        weworkremotely.parse("<rss><channel><item>")


def test_jobicy_parse() -> None:
    from src.sources import jobicy

    postings = jobicy.parse(_load("jobicy.json"))
    assert [p.location for p in postings] == ["USA", "Poland", "Canada"]
    assert all(p.remote and p.job_id.startswith("jobicy:") for p in postings)
    assert postings[0].url.startswith("https://jobicy.com/jobs/")
    assert isinstance(postings[0].posted_at, datetime)
    assert jobicy.parse({"jobs": [{"id": 1, "jobTitle": "Data &amp; AI Engineer"}]})[0].title == "Data & AI Engineer"


def test_landingjobs_parse() -> None:
    from src.sources import landingjobs

    remote, data, java = landingjobs.parse(_load("landingjobs.json"))
    assert (remote.remote, remote.location) == (True, "Remote")
    assert data.title == "(Senior) Data Engineer" and data.remote is False
    assert data.location == "Munich, Germany; Lisbon, Portugal; Cologne, Germany"
    assert data.job_id == "landingjobs:19410"
    assert data.url.startswith("https://landing.jobs/")
    assert "gross/year" in java.description               # the salary range is kept for the model
    assert "Relocation paid" not in data.description
    row = {"id": 7, "title": "AI Engineer", "url": "https://landing.jobs/at/x/ai", "relocation_paid": True,
           "locations": [{"city": "Braga", "country_code": "PT"}]}
    [p] = landingjobs.parse([row])
    assert "Relocation paid: yes" in p.description and p.location == "Braga, Portugal"
    assert landingjobs.parse({"not": "a list"}) == []


def test_jobicy_queries_cover_tags_and_regions() -> None:
    from src.sources import jobicy
    from src.sources.config import JobicyConfig

    params = jobicy.queries(JobicyConfig(tags=("data engineer",), geos=("europe", "uk"),
                                         industries=("data-science", "engineering")))
    assert params == [
        {"count": 100, "tag": "data engineer"},
        {"count": 100, "geo": "europe,uk", "industry": "data-science,engineering"},
    ]
    assert jobicy.queries(JobicyConfig(tags=(), geos=())) == []
    assert jobicy.parse({"success": True, "message": "No jobs found for the applied filters."}) == []


# ── Relocate.me (added 2026-12-03) ─────────────────────────────────────────

_RELOCATE_JOB_URL = "https://relocate.me/netherlands/amsterdam/acme/senior-data-engineer-platform-10401"


def _relocate_page(posting: dict, package: str = "") -> str:
    return (f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script></head>'
            f"<body>{package}</body></html>")


def test_relocateme_sitemap_lists_job_pages_only() -> None:
    from src.sources import relocateme

    urls = relocateme.parse_sitemap((FIX / "relocateme_sitemap.xml").read_text(encoding="utf-8"))
    assert urls == [
        _RELOCATE_JOB_URL,
        "https://relocate.me/spain/barcelona/globex/ai-ml-engineer-10402",
        "https://relocate.me/japan/tokyo/initech/backend-engineer-10403",
        "https://relocate.me/remote/remote/hooli/data-engineer-10404",
    ]


def test_relocateme_bad_sitemap_raises() -> None:
    import pytest

    from src.sources import relocateme
    from src.sources.http import SourceError

    with pytest.raises(SourceError):
        relocateme.parse_sitemap("<urlset><url>")


def test_relocateme_slug_title() -> None:
    from src.sources import relocateme

    assert relocateme.slug_title(_RELOCATE_JOB_URL) == "senior data engineer platform"
    assert relocateme.slug_title("https://relocate.me/spain/barcelona/globex/ai-ml-engineer-10402") == "ai ml engineer"


def test_relocateme_parse_job_page() -> None:
    from src.sources import relocateme

    html = (FIX / "relocateme_job.html").read_text(encoding="utf-8")
    p = relocateme.parse_job_page(html, _RELOCATE_JOB_URL)
    assert p is not None
    assert p.source == "relocateme" and p.job_id == "relocateme:10401"
    assert (p.title, p.company, p.location) == ("Senior Data Engineer, Platform", "Acme", "Amsterdam, Netherlands")
    assert p.url == p.apply_url == _RELOCATE_JOB_URL
    assert p.remote is False
    # The sitemap lists open jobs only and datePosted can be months old: no date, like Landing.jobs.
    assert p.posted_at is None
    assert "We build pipelines & models." in p.description and "<" not in p.description
    assert "Advanced relocation package: Flight ticket, Temporary housing, Visa services" in p.description
    assert p.visa_sponsorship is True


def test_relocateme_package_without_visa_leaves_sponsorship_open() -> None:
    from src.sources import relocateme

    package = ('<section class="job-package"><h2 class="job-title">Basic relocation package</h2><ul>'
               '<li class="job-package__item"><span>Flight ticket</span></li></ul></section>')
    posting = {"@type": "JobPosting", "title": "Data Engineer", "hiringOrganization": {"name": "Acme"}}
    p = relocateme.parse_job_page(_relocate_page(posting, package), _RELOCATE_JOB_URL)
    assert p is not None and p.visa_sponsorship is None
    assert "Basic relocation package: Flight ticket" in p.description


def test_relocateme_remote_and_list_locations() -> None:
    from src.sources import relocateme

    remote_url = "https://relocate.me/remote/remote/hooli/data-engineer-10404"
    posting = {"@graph": [{"@type": "JobPosting", "title": "Data Engineer", "hiringOrganization": {"name": "Hooli"},
                           "jobLocation": [{"address": {"addressLocality": "Berlin", "addressCountry": "Germany"}},
                                           {"address": {"addressCountry": "Spain"}}]}]}
    p = relocateme.parse_job_page(_relocate_page(posting), remote_url)
    assert p is not None
    assert p.remote is True and p.location == "Berlin, Germany; Spain"
    assert p.job_id == "relocateme:10404"


def test_relocateme_page_without_job_posting_is_skipped() -> None:
    from src.sources import relocateme

    assert relocateme.parse_job_page("<html><body>Not found</body></html>", _RELOCATE_JOB_URL) is None
    no_title = {"@type": "JobPosting", "hiringOrganization": {"name": "Acme"}}
    assert relocateme.parse_job_page(_relocate_page(no_title), _RELOCATE_JOB_URL) is None


def test_relocateme_fetch_opens_only_matching_titles_and_survives_a_bad_page(monkeypatch) -> None:
    import asyncio

    from src.sources import relocateme
    from src.sources.config import DEFAULT_TITLE_PATTERNS, RelocateMeConfig
    from src.sources.http import SourceError

    sitemap = (FIX / "relocateme_sitemap.xml").read_text(encoding="utf-8")
    opened: list[str] = []

    async def fake_get_text(client, url, params=None):
        if url == relocateme.SITEMAP_URL:
            return sitemap
        opened.append(url)
        if "globex" in url:
            raise SourceError(f"{url}: HTTP 500")
        title = relocateme.slug_title(url).title()
        return _relocate_page({"@type": "JobPosting", "title": title, "hiringOrganization": {"name": "X"}})

    monkeypatch.setattr(relocateme, "get_text", fake_get_text)
    cfg = RelocateMeConfig(request_delay_seconds=0)
    postings = asyncio.run(relocateme.fetch(None, cfg, DEFAULT_TITLE_PATTERNS))
    # The backend job's slug does not match a wanted title, so its page is never opened.
    assert opened == [_RELOCATE_JOB_URL, "https://relocate.me/spain/barcelona/globex/ai-ml-engineer-10402",
                      "https://relocate.me/remote/remote/hooli/data-engineer-10404"]
    assert [p.job_id for p in postings] == ["relocateme:10401", "relocateme:10404"]


def test_relocateme_fetch_caps_the_pages_opened(monkeypatch) -> None:
    import asyncio

    from src.sources import relocateme
    from src.sources.config import DEFAULT_TITLE_PATTERNS, RelocateMeConfig

    sitemap = (FIX / "relocateme_sitemap.xml").read_text(encoding="utf-8")
    opened: list[str] = []

    async def fake_get_text(client, url, params=None):
        if url == relocateme.SITEMAP_URL:
            return sitemap
        opened.append(url)
        return _relocate_page({"@type": "JobPosting", "title": "Data Engineer", "hiringOrganization": {"name": "X"}})

    monkeypatch.setattr(relocateme, "get_text", fake_get_text)
    asyncio.run(relocateme.fetch(None, RelocateMeConfig(request_delay_seconds=0, max_job_pages=1), DEFAULT_TITLE_PATTERNS))
    assert opened == [_RELOCATE_JOB_URL]


def test_hn_apply_links_are_unescaped() -> None:
    comment = {
        "id": 42, "created_at_i": 1764547200,
        "text": 'Acme | Data Engineer | Remote<p>Apply: <a href="https:&#x2F;&#x2F;acme.test&#x2F;jobs?a=1&amp;b=2" '
                'rel="nofollow">acme.test</a>',
    }
    (posting,) = hn.parse_thread({"children": [comment]})
    assert posting.apply_url == "https://acme.test/jobs?a=1&b=2"
