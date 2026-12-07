import pytest

from src.applicant.base import ApplicantProfile
from src.applicant.runner import profile_for_job
from src.db.models import Job

_BASE = {f: "" for f in (
    "first_name last_name email phone linkedin_url location address_line city "
    "postal_code district education university current_company summary"
).split()}


def _profile(intl: str = "", by_region: dict[str, str] | None = None) -> ApplicantProfile:
    return ApplicantProfile(
        **_BASE,
        salary_expectation="100 TL net/month",
        salary_expectation_international=intl,
        salary_by_region=by_region or {},
    )


def test_domestic_job_keeps_tl_salary() -> None:
    p = _profile()
    assert profile_for_job(p, Job(eligibility="turkey")) is p
    assert profile_for_job(p, Job(eligibility=None, location="Istanbul, Türkiye")) is p


def test_unknown_verdict_abroad_is_held_back() -> None:
    # No scorer verdict (old row or failed scoring) and a foreign location: never send TL figures.
    assert profile_for_job(_profile(), Job(eligibility=None, location="Berlin, Germany")) is None
    assert profile_for_job(_profile(), Job(eligibility=None, location=None)) is None


def test_international_job_uses_international_salary() -> None:
    p = _profile("EUR 10,000 gross/year")
    out = profile_for_job(p, Job(eligibility="relocation_visa"))
    assert out.salary_expectation == "EUR 10,000 gross/year"
    assert p.salary_expectation == "100 TL net/month"   # original untouched


def test_international_job_without_salary_is_held_back() -> None:
    assert profile_for_job(_profile(), Job(eligibility="remote_ok")) is None


_SCALES = {"germany": "EUR 20,000 gross/year", "us": "USD 30,000 gross/year",
           "remote": "USD 80,000 gross/year", "default": "EUR 10,000 gross/year"}


@pytest.mark.parametrize("job, salary", [
    (Job(eligibility="relocation_visa", location="Munich, Germany"), "EUR 20,000 gross/year"),
    (Job(eligibility="relocation_visa", location="San Francisco, CA"), "USD 30,000 gross/year"),
    (Job(eligibility="remote_ok", location="Berlin, Germany"), "USD 80,000 gross/year"),
    (Job(eligibility="relocation_unclear", location="Madrid, Spain"), "EUR 10,000 gross/year"),
])
def test_international_job_uses_its_region_scale(job: Job, salary: str) -> None:
    out = profile_for_job(_profile("EUR 1 gross/year", _SCALES), job)
    assert out.salary_expectation == salary


def test_region_scale_wins_over_the_single_international_figure() -> None:
    p = _profile("EUR 1 gross/year", {"germany": "EUR 20,000 gross/year"})
    assert profile_for_job(p, Job(eligibility="relocation_visa", location="Paris")).salary_expectation == "EUR 1 gross/year"
    assert profile_for_job(p, Job(eligibility="relocation_visa", location="Berlin")).salary_expectation == "EUR 20,000 gross/year"


def test_domestic_job_ignores_region_scales() -> None:
    p = _profile(by_region=_SCALES)
    assert profile_for_job(p, Job(eligibility="turkey", location="Istanbul")).salary_expectation == "100 TL net/month"


def test_apply_dedup_keeps_posting_ids_in_the_query() -> None:
    from src.applicant.runner import _normalize_url_for_apply_dedup as norm

    a = norm("https://stripe.com/jobs/search?gh_jid=111&utm_source=x")
    b = norm("https://stripe.com/jobs/search?gh_jid=222")
    assert a != b
    assert a == norm("https://stripe.com/jobs/search/?utm_source=y&gh_jid=111")
    assert norm("https://news.ycombinator.com/item?id=1") != norm("https://news.ycombinator.com/item?id=2")
    assert norm("https://www.linkedin.com/jobs/view/123/?refId=abc") == "https://www.linkedin.com/jobs/view/123"


@pytest.mark.parametrize("job, intl, salary", [
    (Job(job_id="j1", eligibility="relocation_visa", location="Berlin, Germany"), "EUR 10,000 gross/year",
     "EUR 10,000 gross/year"),
    (Job(job_id="j2", eligibility="turkey", location="Istanbul"), "EUR 10,000 gross/year", "100 TL net/month"),
    (Job(job_id="j3", eligibility="relocation_visa", location="Berlin, Germany"), "", ""),   # no line: no TL figure
])
def test_stored_documents_carry_the_jobs_own_salary_line(job: Job, intl: str, salary: str, tmp_path,
                                                         monkeypatch) -> None:
    from src.applicant import runner
    sent: list[str] = []
    monkeypatch.setattr(runner, "load_docs", lambda folder: object())
    monkeypatch.setattr(runner, "send_for_manual",
                        lambda job, docs, profile, apply_url="": sent.append(profile.salary_expectation) or True)
    runner._send_stored_docs_to_owner(job, _profile(intl), tmp_path)
    assert sent == [salary]
