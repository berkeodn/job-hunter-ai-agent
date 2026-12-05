from datetime import datetime, timedelta, timezone

import pytest

from src.db.models import Job
from src.matcher.priority import (
    NOT_TARGET,
    country_of,
    notify_order,
    pick_for_scoring,
    pick_per_country,
    region_tier,
    relevance,
    split_stale,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("location, tier", [
    ("Berlin, Germany", 0),
    ("San Francisco, CA", 0),
    ("London, UK", 0),
    ("European Union", 0),
    ("Remote - Europe", 0),
    ("EMEA", 0),
    ("Remote", 1),
    ("Worldwide", 1),
    ("", 2),
    ("Somewhere", 2),
    ("Istanbul, Türkiye", 3),
    ("Remote, Turkey", 3),
    ("Dubai, United Arab Emirates", 0),
    ("Doha, Qatar", 0),
    ("Athens, Greece", 4),                  # not a target: after Türkiye
    ("Warsaw, Poland", 4),
    ("Remote - Poland", 4),
])
def test_region_tier_puts_eu_and_us_first(location: str, tier: int) -> None:
    assert region_tier(location) == tier


def _job(title: str, location: str, source: str = "linkedin", age_days: float = 0) -> Job:
    return Job(title=title, location=location, source=source, company="c",
               created_at=(NOW - timedelta(days=age_days)).replace(tzinfo=None))


def test_order_is_region_then_newest() -> None:
    jobs = [
        _job("Data Engineer", "Istanbul"),
        _job("AI Engineer", "Istanbul", age_days=1),
        _job("Data Engineer", "Berlin, Germany", age_days=2),
        _job("AI Engineer", "Amsterdam, Netherlands", age_days=1),
        _job("AI Engineer", "Remote"),
    ]
    picked = pick_for_scoring(jobs, limit=10, max_share=1.0)
    assert [(j.title, j.location) for j in picked] == [
        ("AI Engineer", "Amsterdam, Netherlands"),
        ("Data Engineer", "Berlin, Germany"),
        ("AI Engineer", "Remote"),
        ("Data Engineer", "Istanbul"),
        ("AI Engineer", "Istanbul"),
    ]


def test_notify_order_sends_turkiye_after_the_rest() -> None:
    def scored(location: str, score: float) -> Job:
        return Job(title="Data Engineer", company="c", location=location, match_score=score)

    jobs = [scored("Istanbul, Türkiye", 90), scored("Berlin, Germany", 70), scored("Remote", 80),
            scored("Ankara", 95)]
    assert [j.location for j in sorted(jobs, key=notify_order)] == [
        "Remote", "Berlin, Germany", "Ankara", "Istanbul, Türkiye",
    ]


def test_limit_keeps_the_best() -> None:
    jobs = [_job("Data Engineer", "Istanbul"), _job("AI Engineer", "Berlin, Germany")]
    assert [j.title for j in pick_for_scoring(jobs, limit=1, max_share=1.0)] == ["AI Engineer"]


def test_no_source_takes_more_than_its_share_while_others_wait() -> None:
    jobs = [_job("AI Engineer", "Berlin, Germany", source="linkedin") for _ in range(8)]
    jobs += [_job("Data Engineer", "Remote", source="himalayas") for _ in range(3)]
    picked = pick_for_scoring(jobs, limit=5, max_share=0.4)       # 2 per source while others wait
    assert sum(j.source == "himalayas" for j in picked) == 2         # gets in although its jobs rank lower
    assert sum(j.source == "linkedin" for j in picked) == 3          # 2 + the leftover slot, by priority


def test_share_does_not_leave_slots_empty() -> None:
    jobs = [_job("AI Engineer", "Berlin, Germany", source="linkedin") for _ in range(8)]
    assert len(pick_for_scoring(jobs, limit=5, max_share=0.4)) == 5


def test_missing_created_at_counts_as_new() -> None:
    old = _job("AI Engineer", "Berlin, Germany", age_days=3)
    new = Job(title="AI Engineer", location="Berlin, Germany", source="linkedin", company="c")
    assert pick_for_scoring([old, new], limit=1, max_share=1.0) == [new]


def test_split_stale() -> None:
    fresh, old = _job("A", "x", age_days=2), _job("B", "x", age_days=9)
    keep, stale = split_stale([fresh, old], now=NOW, max_age_days=7)
    assert keep == [fresh] and stale == [old]
    assert split_stale([old], now=NOW, max_age_days=0) == ([old], [])     # 0 = never expire


@pytest.mark.parametrize("location,country", [
    ("Berlin, Germany", "germany"), ("Austin, TX", "us"), ("San Francisco, CA", "us"),
    ("London, England, United Kingdom", "uk"), ("Manchester, UK", "uk"), ("Istanbul, Türkiye", "turkey"),
    ("Dubai, United Arab Emirates", "uae"), ("Remote", "remote"), ("Europe", "europe"), ("", "unknown"),
    ("Athens, Greece", NOT_TARGET),
])
def test_country_of(location: str, country: str) -> None:
    assert country_of(location) == country


def test_pick_per_country_takes_turns_and_caps_each_country() -> None:
    us = [_job(f"US {i}", "Austin, TX", age_days=i) for i in range(5)]
    de = [_job(f"DE {i}", "Berlin, Germany", age_days=i + 0.5) for i in range(2)]
    tr = [_job("TR 0", "Istanbul, Türkiye")]
    greece = [_job("GR 0", "Athens, Greece")]
    picked = pick_per_country(us + de + tr + greece, picks_per_country=3)
    assert [j.title for j in picked] == ["US 0", "DE 0", "TR 0", "US 1", "DE 1", "US 2"]


def test_relevance_puts_visa_offers_then_wanted_titles_then_the_newest_first() -> None:
    visa_analyst = _job("Data Analyst", "Berlin, Germany", age_days=3)
    visa_analyst.description = "We offer visa sponsorship and relocation support."
    no_visa = _job("AI Engineer", "Berlin, Germany")
    no_visa.description = "No visa sponsorship is available."
    wanted_new, wanted_old = _job("Data Engineer", "Berlin, Germany"), _job("AI Engineer", "Berlin, Germany", age_days=2)
    lead, analyst = _job("Lead Data Engineer", "Berlin, Germany"), _job("Data Analyst", "Berlin, Germany")
    ordered = sorted([no_visa, analyst, lead, wanted_old, wanted_new, visa_analyst],
                     key=lambda job: relevance(job, ["ai engineer", "data engineer"]))
    assert ordered == [visa_analyst, wanted_new, wanted_old, lead, analyst, no_visa]


def test_relevance_puts_other_sources_before_linkedin_once_visa_offers_are_first() -> None:
    # The other sources bring few jobs, three times as often a match as LinkedIn's (2026-12-05):
    # within a country they go first, right after the postings that offer a visa.
    linkedin_visa = _job("Data Analyst", "Berlin, Germany")
    linkedin_visa.description = "We offer visa sponsorship and relocation support."
    linkedin_wanted = _job("Data Engineer", "Berlin, Germany")
    board_old = _job("Data Analyst", "Berlin, Germany", source="arbeitnow", age_days=5)
    board_refuses = _job("Data Engineer", "Berlin, Germany", source="arbeitnow")
    board_refuses.description = "No visa sponsorship is available."
    no_source = _job("Data Engineer", "Berlin, Germany", source=None, age_days=1)  # old rows: LinkedIn
    ordered = sorted([linkedin_wanted, no_source, board_refuses, board_old, linkedin_visa],
                     key=lambda job: relevance(job, ["data engineer"]))
    assert ordered == [linkedin_visa, board_old, linkedin_wanted, no_source, board_refuses]


def test_a_countrys_scoring_slots_reach_the_other_sources_before_more_linkedin() -> None:
    linkedin = [_job(f"Data Engineer {i}", "Berlin, Germany") for i in range(5)]
    board = _job("Data Engineer", "Berlin, Germany", source="himalayas", age_days=3)
    picked = pick_per_country([*linkedin, board], 2, order=lambda job: relevance(job, ["data engineer"]))
    assert picked[0] is board and len(picked) == 2


def test_pick_per_country_uses_the_given_order_and_skips_full_countries() -> None:
    jobs = [_job("US old", "Austin, TX", age_days=2), _job("US new", "Austin, TX"), _job("DE", "Berlin, Germany")]
    picked = pick_per_country(jobs, 5, order=lambda job: job.title, skip={"germany"})
    assert [j.title for j in picked] == ["US new", "US old"]
