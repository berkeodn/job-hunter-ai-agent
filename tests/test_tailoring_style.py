import pytest

from src.applicant.tailoring.style import BANNED_PHRASES, banned_found, close_edit, new_terms, numbers_not_in

_BULLET = "Built an agentic text-to-SQL service that replaced complex UI filtering for customers."


def test_banned_phrases_are_found_case_insensitively() -> None:
    assert banned_found("I'm Excited to LEVERAGE data — really") == ["excited", "leverage", "—"]


def test_banned_words_match_whole_words_only() -> None:
    assert banned_found("Dynamics 365 work as a journeyman in passionfruit logistics") == []


def test_banned_list_has_the_spec_entries() -> None:
    for phrase in ("passionate", "i am confident", "align with", "unique opportunity", "great fit", "—"):
        assert phrase in BANNED_PHRASES


@pytest.mark.parametrize(("text", "source", "missing"), [
    ("Cut costs 40% across 3 teams", "cut 40% of time", ["3"]),
    ("Merged 9 feeds into 400K+ CVEs", "merges 9 security feeds into 400K+ CVEs", []),
    ("About 1B in volume since 2024", "about 1B in trading volume, January 2024", []),
    ("4+ years", "4+ years of experience", []),
    ("5 years", "4+ years of experience", ["5"]),
    ("Handled 350M records", "about 350M records", []),
])
def test_numbers_must_come_from_the_cv(text: str, source: str, missing: list[str]) -> None:
    assert numbers_not_in(text, source) == missing


def test_new_terms_flags_unknown_tools() -> None:
    assert new_terms("Built pipelines with Kubernetes and Spark.", "Apache Spark (PySpark)") == ["Kubernetes"]


def test_sentence_start_words_are_not_terms() -> None:
    assert new_terms("Designed ETL jobs. Shipped dbt models! Then wrote docs.", "ETL dbt") == []


def test_tokens_with_digits_or_symbols_are_terms() -> None:
    assert new_terms("Wrote C++ and used S3 and node.js", "S3 storage") == ["C++", "node.js"]


def test_known_terms_match_case_insensitively() -> None:
    assert new_terms("Ran jobs on AWS Glue with PySpark", "aws glue, pyspark") == []


def test_close_edit_limits() -> None:
    assert close_edit(_BULLET, _BULLET.replace("customers", "clients"))
    assert not close_edit(_BULLET, "Totally different sentence about something else entirely.")
    assert not close_edit(_BULLET, _BULLET + " It also handled billing, onboarding, reporting and support for all teams.")


def test_number_suffixes_are_not_terms() -> None:
    assert new_terms("Merged feeds into 400K+ CVEs worth 1B and 350M rows", "CVEs") == []
