"""Only AI Engineer and Data Engineer jobs are scraped, scored and sent."""

import pytest

from src.db.models import Job
from src.matcher.profile import Profile, passes_prefilter
from src.score_stage import drop_other_roles


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


@pytest.mark.parametrize("title, keep", [
    ("Senior Data Engineer", True),
    ("AI Engineer", True),
    ("Veri Mühendisi", True),
    ("LLM Engineer", False),
    ("Machine Learning Engineer", False),
    ("Data Scientist", False),
    ("AI Product Engineer", False),
    # Data analytics and BI since 2026-12-03 (owner).
    ("Business Intelligence Analyst", True),
    ("Data Analyst", True),
])
def test_prefilter_keeps_only_the_searched_roles(title: str, keep: bool) -> None:
    assert passes_prefilter(title, "", Profile()) is keep


@pytest.mark.parametrize("title", [
    "Staff Data Engineer", "Staff AI Engineer", "Principal Data Engineer", "Junior Data Engineer",
    "Data Engineer Intern", "Head of Data Engineering",
])
def test_prefilter_drops_the_same_titles_as_other_sources(title: str) -> None:
    assert not passes_prefilter(title, "", Profile())


def test_title_deal_breakers_are_whole_words_on_the_title_only() -> None:
    assert passes_prefilter("Senior Data Engineer", "You will work with our staff engineers.", Profile())
    assert passes_prefilter("Data Engineer, Internal Tools", "", Profile())


def test_prefilter_still_applies_deal_breakers() -> None:
    profile = Profile(deal_breakers=["security clearance"])
    assert not passes_prefilter("Data Engineer", "Requires security clearance", profile)


def test_waiting_jobs_outside_the_two_roles_are_dropped() -> None:
    kept = Job(title="Data Engineer", company="c", passed_prefilter=True)
    other = Job(title="LLM Engineer", company="c", passed_prefilter=True)
    session = _Session()
    assert drop_other_roles(session, [kept, other], Profile()) == [kept]
    assert kept.passed_prefilter is True and other.passed_prefilter is False
    assert session.commits == 1


def test_nothing_to_drop_does_not_commit() -> None:
    session = _Session()
    jobs = [Job(title="AI Engineer", company="c", passed_prefilter=True)]
    assert drop_other_roles(session, jobs, Profile()) == jobs
    assert session.commits == 0


def test_real_profile_does_not_drop_jobs_for_names_in_the_description() -> None:
    from src.matcher.profile import load_profile

    description = ("Support the Head of Data and the Principal Data Engineer. Reports to the Director of "
                   "Engineering. Posted by: Head of Software & Systems.")
    profile = load_profile()
    assert passes_prefilter("Data Engineer", description, profile)
    assert not passes_prefilter("Data Engineer", "Active security clearance required.", profile)
    assert not passes_prefilter("Staff Data Engineer", "", profile)
