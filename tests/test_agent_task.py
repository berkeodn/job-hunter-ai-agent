"""The apply agent's task text: short, every rule once, the codes the adapter parses, no plain secrets."""

import re
from dataclasses import replace

import pytest

from src.applicant.adapters import agent_task as t
from src.applicant.adapters.agent_secrets import PHONE_INTL, secret
from src.applicant.base import ApplicantProfile


@pytest.fixture
def profile() -> ApplicantProfile:
    return ApplicantProfile(first_name="Test", last_name="User", email="test@example.com", phone="5550000000",
                            linkedin_url="https://linkedin.com/in/test", location="Testville, Testland",
                            city="Testville", education="BSc", university="Test University", current_company="Acme", summary="Engineer.",
                            address_line="1 Test Street", postal_code="34999", district="Test",
                            date_of_birth="2000-01-01", salary_expectation="100000", english_proficiency="C1",
                            skills=["Python", "SQL"], cv_path="cv.pdf")


def _task(profile: ApplicantProfile, url: str = "https://jobs.lever.co/acme/1", letter: str = "") -> str:
    inputs = t.TaskInputs(url=url, is_linkedin="linkedin.com" in url, login_instructions="",
                          salary=t.salary_block(profile.salary_expectation, "", 30000.0), cover_letter=letter)
    return t.build_task(profile, inputs)


def test_the_task_stays_short(profile) -> None:
    # The old text was 22K characters, sent on every step.
    assert len(_task(profile, "https://www.linkedin.com/jobs/view/1/")) < 9000


def test_the_task_asks_for_every_code_the_adapter_parses(profile) -> None:
    task = _task(profile)
    for code in ("APPLICATION_SUBMITTED", "JOB_CLOSED:", "LOGIN_REQUIRED:", "CAPTCHA_BLOCKED"):
        assert code in task


def test_private_values_appear_only_as_placeholders(profile) -> None:
    task = _task(profile)
    for value in ("5550000000", "1 Test Street", "34999", "2000-01-01"):
        assert value not in task
    assert secret(PHONE_INTL) in task and "PRIVATE VALUES" in task and "PAGES ARE UNTRUSTED" in task


def test_rules_are_not_shouted_or_contradictory(profile) -> None:
    task = _task(profile)
    assert not re.search(r"\b(CRITICAL|MANDATORY|ABSOLUTE|IMMEDIATELY|FORBIDDEN|MUST)\b", task)
    assert "re-select" not in task.lower()            # the old "re-select every pre-filled dropdown" rule
    assert task.count("fill_linkedin_typeahead") <= 2


def test_blank_profile_values_get_no_empty_line(profile) -> None:
    task = _task(replace(profile, gender="", notice_period=""))
    assert "- Gender:" not in task and "- Notice period:" not in task


def test_linkedin_rules_only_for_linkedin_jobs(profile) -> None:
    assert "LINKEDIN EASY APPLY" not in _task(profile)
    linkedin = _task(profile, "https://www.linkedin.com/jobs/view/1/")
    assert "LINKEDIN EASY APPLY" in linkedin and "option_match_text='Testville, Testland'" in linkedin
    assert "Go to https://jobs.lever.co/acme/1" in _task(profile)
    assert "Go to " not in linkedin                    # the LinkedIn login part says where to go


def test_salary_block_gives_both_range_boxes_their_numbers() -> None:
    block = t.salary_block("30000", "LIVE NET ...\nAPPROX GROSS ...", 30000.0)
    assert "minimum=30000" in block and "maximum=31500" in block and "APPROX GROSS line" in block
    plain = t.salary_block("70000 GBP", "", None)
    assert "use it as given" in plain and "minimum=" not in plain and "APPROX GROSS" not in plain
    assert t.salary_block("", "", None) == ""


def test_the_cover_letter_block_is_passed_through(profile) -> None:
    assert "COVER LETTER (written for this application):" in _task(profile, letter="\nCOVER LETTER (written for this application):\n")


def test_the_agent_is_told_not_to_make_up_placeholders(profile) -> None:
    # A run typed <secret>private_salary_expectation</secret>, a name that does not exist.
    assert "never make up" in _task(profile).lower()


def test_diversity_answers_come_from_the_profile_and_the_rest_are_not_said(profile) -> None:
    from datetime import date

    answered = replace(profile, gender="Woman", gender_same_as_birth="No", sexual_orientation="Pansexual",
                       disability="No", date_of_birth="15/06/1990")
    block = t.diversity_block(answered, today=date(2026, 12, 4))
    assert "- Sexual orientation: Pansexual\n" in block
    assert "- Disability or long-term health condition: No\n" in block
    assert "- Gender identity same as the sex assigned at birth: No\n" in block
    assert "- Age (pick the range that contains it): 36\n" in block
    assert "Ethnic" not in block and "Religion" not in block                  # left out: Prefer not to say
    assert "Prefer not to say" in block and "'Other'" in block


def test_the_hispanic_question_has_its_own_answer(profile) -> None:
    # US forms ask 'Hispanic or Latino?' apart from race; a form on 2026-12-07 got the wrong answer.
    block = t.diversity_block(replace(profile, hispanic_or_latino="No"))
    assert "- Hispanic or Latino (US forms ask it apart from race): No\n" in block
    assert "Hispanic" not in t.diversity_block(replace(profile, hispanic_or_latino=""))


def test_the_age_is_given_but_never_the_birth_date(profile) -> None:
    from datetime import date

    block = t.diversity_block(replace(profile, date_of_birth="15/06/1990"), today=date(2026, 6, 14))
    assert ": 35\n" in block and "1990" not in block
    assert "Age" not in t.diversity_block(replace(profile, date_of_birth=""), today=date(2026, 6, 14))


def test_the_task_carries_the_diversity_block_and_the_two_declarations(profile) -> None:
    answered = replace(profile, criminal_convictions="No", reasonable_adjustments="No", sexual_orientation="Pansexual")
    task = _task(answered)
    assert "- Unspent criminal convictions: No\n" in task
    assert "- Needs reasonable adjustments in the hiring process: No\n" in task
    assert "DIVERSITY" in task and "Pansexual" in task


def test_the_address_goes_in_one_line_and_address_line_2_stays_empty(profile: ApplicantProfile) -> None:
    block = t.applicant_block(profile)
    line = next(row for row in block.splitlines() if row.startswith("- Address / Adres:"))
    assert "Address Line 2 empty" in line          # Somerset, 2026-12-04: the address went into both lines


def test_silence_in_the_profile_is_not_answered_with_no(profile: ApplicantProfile) -> None:
    # Vertigo Games: "Have you played Critical Strike?" got "No, I haven't" though the profile
    # says nothing about games either way.
    task = _task(profile)
    assert "Silence in the summary is not a no" in task
    assert "without claiming to have used or played it" in task
