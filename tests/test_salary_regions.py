import pytest

from src.applicant.salary.regions import (
    SALARY_REGIONS,
    salary_for_region,
    salary_region,
)
from src.db.models import Job


@pytest.mark.parametrize("location, region", [
    ("San Francisco, CA", "us_high_cost"),
    ("New York, NY, United States", "us_high_cost"),
    ("Seattle, WA", "us_high_cost"),
    ("Boston, MA", "us_high_cost"),
    ("Austin, TX", "us"),
    ("Chicago, IL", "us"),
    ("United States", "us"),
    ("Toronto, Ontario, Canada", "canada"),
    ("London, Ontario", "canada"),
    ("London, UK", "uk_london"),
    ("London, England, United Kingdom", "uk_london"),
    ("Manchester, United Kingdom", "uk"),
    ("Cambridge, England", "uk"),
    ("Zürich, Switzerland", "switzerland"),
    ("Dublin, Ireland", "ireland"),
    ("Berlin, Germany", "germany"),
    ("München", "germany"),
    ("Amsterdam, Netherlands", "netherlands"),
    ("Stockholm, Sweden", "sweden"),
    ("Copenhagen", "denmark"),
    ("Oslo, Norway", "norway"),
    ("Helsinki, Finland", "finland"),
    ("Reykjavik, Iceland", "nordics"),
    ("Paris, France", "france"),
    ("Brussels, Belgium", "belgium"),
    ("Vienna, Austria", "austria"),
    ("Luxembourg", "luxembourg"),
    ("Monaco", "europe_west"),
    ("Madrid, Spain", "spain"),
    ("Lisbon, Portugal", "portugal"),
    ("Milan, Italy", "italy"),
    ("Limassol, Cyprus", "europe_south"),
    ("Dubai, United Arab Emirates", "uae"),
    ("Abu Dhabi", "uae"),
    ("Doha, Qatar", "qatar"),
    ("Warsaw, Poland", "default"),                 # not a target: no own scale
    ("Prague, Czech Republic", "default"),
    # US places that share a name with a European city: the state wins.
    ("Cambridge, Massachusetts", "us_high_cost"),
    ("Birmingham, AL", "us"),
    ("Birmingham, Alabama, United States", "us"),
    ("Dublin, OH", "us"),
    ("Athens, GA", "us"),
    ("Paris, TX", "us"),
    ("London, KY", "us"),
    ("Wilmington, DE", "us"),
    ("Berlin, DE", "germany"),
    ("Birmingham, UK", "uk"),
    ("Athens, Greece", "default"),
    ("Remote, DE", "remote"),
    ("Remote", "remote"),
    ("Remote - Europe", "remote"),
    ("EMEA", "remote"),
    ("Worldwide", "remote"),
    ("", "default"),
    ("Somewhere unknown", "default"),
])
def test_region_from_location(location: str, region: str) -> None:
    assert salary_region(Job(location=location, eligibility="relocation_visa")) == region


def test_remote_hiring_from_turkey_uses_the_remote_scale() -> None:
    # The owner stays in Türkiye; location-based pay makes the office city's scale too high.
    assert salary_region(Job(location="Berlin, Germany", eligibility="remote_ok")) == "remote"
    assert salary_region(Job(location="Berlin, Germany", eligibility="remote_unclear")) == "remote"


def test_remote_row_naming_a_country_uses_that_country() -> None:
    assert salary_region(Job(location="Remote, Germany", eligibility=None)) == "germany"
    assert salary_region(Job(location="Remote (US)", eligibility="relocation_unclear")) == "us"


def test_every_region_is_listed() -> None:
    cases = {"us_high_cost", "us", "canada", "uk_london", "uk", "switzerland", "ireland", "germany",
             "netherlands", "sweden", "denmark", "norway", "finland", "nordics", "france", "belgium",
             "austria", "luxembourg", "europe_west", "spain", "italy", "portugal", "europe_south",
             "uae", "qatar", "remote", "default"}
    assert set(SALARY_REGIONS) == cases


def test_salary_lookup_falls_back_to_parent_then_default() -> None:
    table = {"us": "USD 1", "uk": "GBP 2", "default": "EUR 3"}
    assert salary_for_region("us_high_cost", table) == "USD 1"
    assert salary_for_region("uk_london", table) == "GBP 2"
    assert salary_for_region("sweden", {"nordics": "EUR 5"}) == "EUR 5"
    assert salary_for_region("portugal", {"europe_south": "EUR 6"}) == "EUR 6"
    assert salary_for_region("austria", {"europe_west": "EUR 7"}) == "EUR 7"
    assert salary_for_region("germany", table) == "EUR 3"
    assert salary_for_region("germany", {}, legacy="EUR 4") == "EUR 4"
    assert salary_for_region("germany", {}) == ""


def test_salary_lookup_ignores_blank_values() -> None:
    assert salary_for_region("germany", {"germany": "  ", "default": "EUR 3"}) == "EUR 3"
