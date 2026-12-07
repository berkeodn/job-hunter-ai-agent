"""A remote job is shown as open to Türkiye only when its posting says so (owner, 2026-12-07:
"yanlış bilgi olmasın"). The cases are paraphrased from the remote_ok matches of 2026-11-30 to 12-07."""

import pytest

from src.matcher.remote_scope import remote_scope


@pytest.mark.parametrize("title, text", [
    ("Data Analytics Engineer", "Ruby Labs operates within the CET zone. Applicants from any country are welcome."),
    ("Senior AI Engineer", "This is a global and fully remote role. You must have the right to work for the "
                           "country you are based."),
    ("Data Engineer", "Fully remote. We hire candidates from Turkey, Poland and Romania."),
    ("Data Engineer", "Location: Remote - Worldwide."),
    ("Data Engineer", "We are open to candidates located anywhere in the world."),
    ("Data Engineer", "This position is open to applicants in EMEA."),
    ("Healthcare Data Scientist", "You can apply from any country except those where US sanctions or our own "
                                  "policy prevent us from contracting."),
])
def test_a_posting_that_opens_the_role_to_turkey(title: str, text: str) -> None:
    assert remote_scope(title, text) is True


@pytest.mark.parametrize("title, text", [
    ("Senior AI Engineer", "This is a remote opportunity and we would be interested in applicants from the "
                           "United Kingdom."),
    ("Machine Learning AI Engineer :: Remote", "Location: Remote\nPosition Type: W2/Fulltime"),
    ("AI Engineer", "Fluent English. Based in the European Union and available for daily team meetings in the "
                    "Central European time zone."),
    ("Senior AI Engineer", "This role can be based remotely within the EU."),
    ("Data Engineer", "Remote (US only)."),
    ("Data Engineer", "The role is open to candidates based in Canada."),
    ("Data Engineer", "You must have the right to work in the UK."),
    ("Data Engineer", "Applicants must be located in the U.S. and Canada."),
    ("Data Engineer", "Applicants from any country are welcome, except Turkey and Russia."),
    ("Data Engineer", "We hire anywhere in the world excluding Türkiye."),
])
def test_a_posting_that_limits_the_role_elsewhere(title: str, text: str) -> None:
    assert remote_scope(title, text) is False


@pytest.mark.parametrize("title", [
    "AMER Data Analyst - Sales Strategy and Operations",
    "Senior AI Engineer - Grafana AI/ML | United Kingdom | Remote",
    "AI Engineer, European Union (remote, full-time)",
])
def test_a_title_naming_another_region_limits_the_role(title: str) -> None:
    assert remote_scope(title, "Fully remote.") is False


@pytest.mark.parametrize("title, text", [
    # Europe may or may not take in Türkiye: the badge must not say so.
    ("Senior Data Engineer", "Fully remote, from anywhere in Europe, ideally within a couple of hours of CET. "
                             "All Your BI is a remote-first data agency based in Rotterdam."),
    ("Lead AI Engineer", "Fully remote across Europe, including Germany and Spain."),
    ("Senior Data Analyst", "Location: 100% remote from Europe (CET ±2h), B2B contract!"),
    ("AI Engineer", "Founding team | Remote (Europe or US East Coast) | Up to £150,000"),
    # Says nothing about where the employee may live.
    ("Data Analyst", "Close to 1 billion people worldwide live with a mental disorder. This is a remote position "
                     "based in Eastern Hours."),
    ("Senior Analytics Engineer", "We're 100% remote with team members across the globe. We work mostly on East "
                                  "Coast time, so if you're based in Europe expect early mornings."),
    ("Senior AI/ML Engineer", "A remote-first team across North America, the Middle East and APAC."),
    ("Senior AI Engineer", "For candidates in the United States, the salary range is $180k. Compensation for "
                           "candidates residing outside the United States will vary."),
    ("GTM AI Engineer", "Headquarters: Remote - US. Within the United States, our pay zones are defined by county."),
    ("Data Engineer", "Benefits: work from anywhere in the world for four weeks a year."),     # a perk
    ("Data Engineer", "Work remotely from anywhere."),
    ("AI Engineer", "REMOTE (2h CET overlap) | Full-time/Contract"),
    ("Data Engineer", "We build pipelines on AWS."),
    ("", ""),
])
def test_a_posting_that_does_not_say(title: str, text: str) -> None:
    assert remote_scope(title, text) is None


def test_himalayas_jobs_were_searched_for_turkey() -> None:
    # The Himalayas API is asked for jobs open to Türkiye; the text can still say otherwise.
    assert remote_scope("Data Engineer", "Fully remote-first environment.", source="himalayas") is True
    assert remote_scope("Data Engineer", "Remote (US only).", source="himalayas") is False
    assert remote_scope("Data Engineer", "Fully remote across Europe.", source="himalayas") is None
    assert remote_scope("Data Engineer", "Fully remote-first environment.", source="jobicy") is None
