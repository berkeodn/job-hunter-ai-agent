"""UK jobs at a licensed Skilled Worker sponsor (Home Office register) are ranked as visa offers."""

from datetime import datetime, timezone

import httpx

from src.db.models import Job
from src.matcher import uk_sponsors
from src.matcher.priority import relevance

PAGE = """<html><a class="govuk-link" href="https://assets.publishing.service.gov.uk/media/abc/2026-12-02_-_Worker_and_Temporary_Worker.csv">
Worker and Temporary Worker</a><a href="https://www.gov.uk/other.pdf">x</a></html>"""

CSV = (
    '"Organisation Name","Town/City","County","Type & Rating","Route"\n'
    '"Acme Analytics Ltd","London","","Worker (A rating)","Skilled Worker"\n'
    '"The Widget Company Limited","Leeds","West Yorkshire","Worker (A rating)","Skilled Worker"\n'
    '"Farm Hands LLP","Kent","","Temporary Worker (A rating)","Seasonal Worker"\n'
    '"Ünïcode & Partners PLC","Bristol","","Worker (A rating)","Skilled Worker"\n'
)


def test_company_names_drop_legal_suffixes_case_and_accents() -> None:
    assert uk_sponsors.normalize_company("Acme Analytics Ltd.") == "acme analytics"
    assert uk_sponsors.normalize_company("The Widget Company Limited") == "widget company"
    assert uk_sponsors.normalize_company("ACME ANALYTICS (UK) LIMITED") == "acme analytics"
    assert uk_sponsors.normalize_company("Ünïcode & Partners PLC") == "unicode and partners"
    assert uk_sponsors.normalize_company("  ") == ""


def test_csv_link_is_the_register_file() -> None:
    assert uk_sponsors.csv_link(PAGE).endswith("2026-12-02_-_Worker_and_Temporary_Worker.csv")
    assert uk_sponsors.csv_link("<html>no file</html>") is None


def test_register_keeps_skilled_worker_sponsors_only() -> None:
    sponsors = uk_sponsors.parse_register(CSV)
    assert sponsors == frozenset({"acme analytics", "widget company", "unicode and partners"})
    assert uk_sponsors.is_uk_sponsor("Acme Analytics", sponsors)
    assert uk_sponsors.is_uk_sponsor("Widget Company Ltd", sponsors)
    assert not uk_sponsors.is_uk_sponsor("Farm Hands", sponsors)
    assert not uk_sponsors.is_uk_sponsor("Acme", sponsors)            # whole names only
    assert not uk_sponsors.is_uk_sponsor("", sponsors)


def test_load_reads_the_page_then_its_csv() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.gov.uk":
            return httpx.Response(200, text=PAGE)
        return httpx.Response(200, text=CSV)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert "acme analytics" in uk_sponsors.load_sponsors(client)


def test_load_failure_gives_an_empty_register() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert uk_sponsors.load_sponsors(client) == frozenset()


def test_load_without_a_csv_link_gives_an_empty_register() -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html></html>"))) as client:
        assert uk_sponsors.load_sponsors(client) == frozenset()


def _job(title: str, company: str, location: str, description: str = "") -> Job:
    return Job(job_id=f"linkedin:{title}:{company}", title=title, company=company, location=location,
               url="https://example.com", description=description,
               created_at=datetime(2026, 12, 3, tzinfo=timezone.utc).replace(tzinfo=None))


def test_a_uk_job_at_a_licensed_sponsor_ranks_as_a_visa_offer() -> None:
    sponsors = uk_sponsors.parse_register(CSV)
    sponsor = _job("Data Engineer", "Acme Analytics", "London, England, United Kingdom")
    other = _job("Data Engineer", "Nobody Ltd", "London, England, United Kingdom")
    refuses = _job("Data Engineer", "Widget Company", "Leeds, United Kingdom",
                   description="We are unable to offer visa sponsorship.")
    abroad = _job("Data Engineer", "Acme Analytics", "Berlin, Germany")
    rank = lambda job: relevance(job, ["data engineer"], sponsors=sponsors)  # noqa: E731
    assert rank(sponsor)[0] == 0
    assert rank(other)[0] == 1
    assert rank(refuses)[0] == 2                # the posting itself says no
    assert rank(abroad)[0] == 1                 # the register is only for UK jobs
    assert relevance(sponsor, ["data engineer"])[0] == 1          # no register given
