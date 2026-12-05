import pytest

from src.applicant.form_fill.ats import engine_handles, form_ats, form_url


@pytest.mark.parametrize("url, ats", [
    ("https://jobs.lever.co/acme/1234-abcd", "lever"),
    ("https://jobs.eu.lever.co/acme/1234-abcd/apply", "lever"),
    ("https://boards.greenhouse.io/acme/jobs/42", "greenhouse"),
    ("https://job-boards.greenhouse.io/acme/jobs/42", "greenhouse"),
    ("https://job-boards.eu.greenhouse.io/acme/jobs/42", "greenhouse"),
    ("https://jobs.ashbyhq.com/acme/0b1c-uuid", "ashby"),
    ("https://apply.workable.com/acme/j/ABC123/", "workable"),
    ("https://acme.com/careers?gh_jid=42", "greenhouse"),   # company page embedding the form
    ("https://www.linkedin.com/jobs/view/1", ""),
    ("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/x", ""),
    ("", ""),
])
def test_form_ats_from_url(url: str, ats: str) -> None:
    assert form_ats(url) == ats


def test_greenhouse_job_id_gives_the_embed_form() -> None:
    # Company career pages wrap the Greenhouse form in an iframe; the embed URL is the bare form.
    url = form_url("https://acme.com/careers?gh_jid=42", source="greenhouse", job_id="greenhouse:acme:42")
    assert url == "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=42"


def test_greenhouse_hashed_job_id_keeps_the_url() -> None:
    url = "https://boards.greenhouse.io/acme/jobs/42"
    assert form_url(url, source="greenhouse", job_id="greenhouse:0123456789abcdef0123") == url


@pytest.mark.parametrize("url, expected", [
    ("https://jobs.lever.co/acme/1234-abcd", "https://jobs.lever.co/acme/1234-abcd/apply"),
    ("https://jobs.lever.co/acme/1234-abcd/", "https://jobs.lever.co/acme/1234-abcd/apply"),
    ("https://jobs.lever.co/acme/1234-abcd/apply", "https://jobs.lever.co/acme/1234-abcd/apply"),
    ("https://jobs.ashbyhq.com/acme/uuid-1", "https://jobs.ashbyhq.com/acme/uuid-1/application"),
    ("https://jobs.ashbyhq.com/acme/uuid-1/application", "https://jobs.ashbyhq.com/acme/uuid-1/application"),
    ("https://apply.workable.com/acme/j/ABC123/", "https://apply.workable.com/acme/j/ABC123/apply/"),
    ("https://boards.greenhouse.io/acme/jobs/42", "https://boards.greenhouse.io/acme/jobs/42"),
    ("https://example.com/job/1", "https://example.com/job/1"),
])
def test_form_url_opens_the_application_page(url: str, expected: str) -> None:
    assert form_url(url, source="", job_id="") == expected


def test_query_string_survives() -> None:
    assert form_url("https://jobs.lever.co/acme/1?lever-source=x", source="", job_id="") == (
        "https://jobs.lever.co/acme/1/apply?lever-source=x"
    )


def test_greenhouse_job_on_a_company_url_goes_to_the_engine() -> None:
    # The Greenhouse API's absolute_url is often the company's own careers page.
    assert engine_handles("https://careers.acme.com/jobs/42", source="greenhouse", job_id="greenhouse:acme:42")
    assert not engine_handles("https://careers.acme.com/jobs/42", source="greenhouse",
                              job_id="greenhouse:0123456789abcdef0123")
    assert not engine_handles("https://careers.acme.com/jobs/42", source="linkedin", job_id="li:42")
    assert engine_handles("https://jobs.lever.co/acme/1", source="", job_id="")


def test_company_page_with_gh_jid_keeps_its_url_without_a_board() -> None:
    url = "https://acme.com/careers?gh_jid=42"
    assert form_url(url, source="linkedin", job_id="li:1") == url
