"""Search-as-you-type comboboxes: several suggestions contain the typed city."""

import pytest

from src.applicant.form_fill.browser import pick_option_text, place_hints

# What Greenhouse's Location (City) offered for "Ankara" (2026-12-03).
ANKARA = ["Ankara, Ankara Province, Turkey", "Ankaran, Slovenia", "Ankara, Uttar Pradesh, India",
          "Ankaravalli, Karnataka, India", "Ankara, Uttar Pradesh, India", "Ankarada, Odisha, India",
          "Ankara, Jharkhand, India", "Dunda Ankara, Uttarakhand, India"]


def test_the_candidates_country_breaks_the_tie() -> None:
    assert pick_option_text("Ankara", ANKARA, hints=place_hints("Ankara, Türkiye")) == "Ankara, Ankara Province, Turkey"


def test_without_a_hint_an_ambiguous_city_is_not_guessed() -> None:
    assert pick_option_text("Ankara", ANKARA) is None


def test_a_hint_that_fits_several_options_is_not_guessed() -> None:
    options = ["Springfield, Illinois, United States", "Springfield, Missouri, United States"]
    assert pick_option_text("Springfield", options, hints=("United States",)) is None


def test_exact_and_single_matches_work_as_before() -> None:
    assert pick_option_text("yes", ["Yes", "No"]) == "Yes"
    assert pick_option_text("Ankaran", ANKARA, hints=place_hints("Ankara, Türkiye")) == "Ankaran, Slovenia"


@pytest.mark.parametrize("location, hints", [
    ("Ankara, Türkiye", ("Türkiye", "Turkey", "Turkiye")),
    ("Ankara, Turkey", ("Turkey", "Türkiye", "Turkiye")),
    ("Berlin, Germany", ("Germany",)),
    ("Ankara", ()),
    ("", ()),
])
def test_place_hints(location: str, hints: tuple[str, ...]) -> None:
    assert place_hints(location) == hints
