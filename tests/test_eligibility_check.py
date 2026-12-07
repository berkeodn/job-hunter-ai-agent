"""The posting text, not the scorer, decides whether a job abroad offers a visa or relocation."""

import json

import pytest

from src.matcher import gemini
from src.matcher.eligibility import check_eligibility, support_offered
from tests.test_scoring_fallback import FakeClient

NO_WORD = "We build data pipelines on AWS with Spark and Redshift. Hybrid, 3 days in the London office."


@pytest.mark.parametrize("text, offered", [
    (NO_WORD, None),
    ("We offer visa sponsorship for this role.", True),
    ("Relocation package provided.", True),
    ("We provide relocation support and help with your visa.", True),
    ("Relocation paid: yes", True),
    ("We are unable to sponsor visas for this position.", False),
    ("Candidates must be authorized to work in the UK without sponsorship.", False),
    ("Candidates must be willing to relocate to Munich.", None),        # a requirement, not an offer
    ("No relocation assistance is available.", None),
    ("Relocation is not provided.", None),
    # A plain "we do sponsor" wins over a hedge after it (Anthropic's postings, 2026-12-03).
    ("Visa sponsorship: We do sponsor visas! However, we aren't able to successfully sponsor visas for "
     "every role and every candidate.", True),
    ("We sponsor work visas for this role.", True),
    ("Visa sponsorship: yes", True),
    ("Visa sponsorship is available.", True),
    ("No visa sponsorship available.", False),
    ("Visa sponsorship is not available.", False),
    ("We can not sponsor visas.", False),
    ("We do not sponsor visas.", False),
])
def test_support_offered_reads_the_text(text: str, offered: bool | None) -> None:
    assert support_offered(text) is offered


@pytest.mark.parametrize("eligibility, text, expected", [
    ("relocation_visa", NO_WORD, ("relocation_unclear", 82)),               # Sony, 2026-12-03
    ("relocation_visa", "Visa sponsorship available.", ("relocation_visa", 82)),
    ("relocation_unclear", "Relocation package provided.", ("relocation_visa", 82)),
    ("relocation_visa", "We cannot sponsor work visas.", ("not_eligible", 20)),
    ("relocation_unclear", "We do not offer visa sponsorship.", ("not_eligible", 20)),
    ("remote_ok", "Applicants from any country are welcome. We cannot sponsor work visas.",
     ("remote_ok", 82)),                                                    # remote: no visa needed
    ("remote_ok", "We cannot sponsor work visas.", ("remote_unclear", 82)),   # not a word on where from
    ("remote_ok", "This role can be based remotely within the EU.", ("not_eligible", 20)),
    ("remote_ok", "Remote within the UK. Visa sponsorship available.", ("relocation_visa", 82)),
    ("turkey", NO_WORD, ("turkey", 82)),
    ("", NO_WORD, ("", 82)),
])
def test_check_eligibility(eligibility: str, text: str, expected: tuple[str, int]) -> None:
    assert check_eligibility(eligibility, 82, text, max_score=20) == expected


def test_check_eligibility_reads_the_title_and_the_source_of_a_remote_job() -> None:
    assert check_eligibility("remote_ok", 82, "Fully remote.", max_score=20, title="AMER Data Analyst") == (
        "not_eligible", 20)
    assert check_eligibility("remote_ok", 82, "Fully remote.", max_score=20, source="himalayas") == ("remote_ok", 82)
    assert check_eligibility("relocation_visa", 82, "Visa sponsorship available.", max_score=20,
                             title="AMER Data Analyst") == ("relocation_visa", 82)


def test_score_job_checks_the_label_against_the_description(monkeypatch) -> None:
    reply = json.dumps({"score": 82, "reasons": ["ok"], "missing_skills": [], "eligibility": "relocation_visa"})
    monkeypatch.setattr(gemini.settings, "gemini_model", "gemma-a")
    monkeypatch.setattr(gemini.settings, "gemini_fallback_models", "")
    monkeypatch.setattr(gemini.settings, "model_rate_limits", {"gemma-a": {"rpm": 1000, "tpm": 0, "rpd": 100_000}})
    monkeypatch.setattr(gemini, "_limiters", {})
    monkeypatch.setattr(gemini, "_get_client", lambda: FakeClient({"gemma-a": [reply]}))
    out = gemini.score_job(gemini.Profile(), "Lead Data Engineer", "Sony", "London, UK", NO_WORD)
    assert out["eligibility"] == "relocation_unclear" and out["score"] == 82


def test_sources_filter_reads_a_plain_offer_too() -> None:
    from src.sources.filters import visa_signal

    assert visa_signal("We do sponsor visas! However, we aren't able to sponsor every candidate.") is True


def test_prompt_says_the_candidates_need_is_not_enough() -> None:
    assert "the candidate needing a visa is not enough" in gemini.SCORE_PROMPT
