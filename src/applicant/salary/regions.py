"""Which salary scale a job abroad gets: a region picked from where the job is.

The amounts live in the private profile (`salary_by_region`), one line per region below, in the
local currency and period the region's employers use (e.g. "EUR 20,000 gross/year"). This module
only picks the region; it never holds figures.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.sources.filters import US_STATE_CODES, in_north_america

if TYPE_CHECKING:
    from src.db.models import Job

# Region -> the broader region whose figure is used when this one has none.
_PARENT = {
    "us_high_cost": "us", "uk_london": "uk",
    "sweden": "nordics", "denmark": "nordics", "norway": "nordics", "finland": "nordics",
    "belgium": "europe_west", "austria": "europe_west", "luxembourg": "europe_west",
    "spain": "europe_south", "italy": "europe_south", "portugal": "europe_south",
}


def _words(*names: str) -> re.Pattern[str]:
    return re.compile(r"(?i)(?<!\w)(" + "|".join(names) + r")(?!\w)")


# Checked in order, first match wins: Canada before London ("London, Ontario"), the
# expensive US metros and London before their countries. US places named after European
# cities ("Dublin, OH", "Birmingham, AL") are caught before the European patterns: see place_region.
_REGION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("canada", _words(
        "canada", "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "waterloo",
        "ontario", "british columbia", "quebec", "québec", "alberta")),
    ("us_high_cost", _words(
        "san francisco", "bay area", "silicon valley", "san jose", "palo alto", "mountain view",
        "menlo park", "sunnyvale", "santa clara", "oakland", "redwood city", "new york", "nyc",
        "brooklyn", "manhattan", "seattle", "bellevue", "redmond", "boston", r"cambridge,\s*(ma|massachusetts)",
        "los angeles", "santa monica")),
    ("uk_london", _words("london")),
    ("uk", _words(
        "united kingdom", "uk", "england", "scotland", "wales", "northern ireland", "manchester",
        "edinburgh", "cambridge", "oxford", "bristol", "leeds", "glasgow", "belfast", "birmingham",
        "cardiff", "reading")),
    ("switzerland", _words(
        "switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "genève", "basel",
        "lausanne", "bern", "zug")),
    ("ireland", _words("ireland", "dublin", "cork", "galway", "limerick")),
    ("germany", _words(
        "germany", "deutschland", "berlin", "munich", "münchen", "muenchen", "hamburg", "frankfurt",
        "cologne", "köln", "stuttgart", "düsseldorf", "dusseldorf", "leipzig", "dresden", "nuremberg",
        "nürnberg", "karlsruhe", "hannover", "bonn")),
    ("netherlands", _words(
        "netherlands", "holland", "nederland", "amsterdam", "rotterdam", "utrecht", "the hague",
        "den haag", "eindhoven", "delft", "leiden", "groningen")),
    ("sweden", _words("sweden", "sverige", "stockholm", "gothenburg", "göteborg", "malmö", "malmo", "uppsala")),
    ("denmark", _words("denmark", "danmark", "copenhagen", "københavn", "aarhus", "odense")),
    ("norway", _words("norway", "norge", "oslo", "bergen", "trondheim", "stavanger")),
    ("finland", _words("finland", "suomi", "helsinki", "espoo", "tampere", "oulu", "turku")),
    ("nordics", _words("iceland", "reykjavik", "nordics", "scandinavia")),
    ("france", _words(
        "france", "paris", "lyon", "toulouse", "marseille", "nantes", "lille", "bordeaux", "grenoble",
        "nice", "montpellier", "sophia antipolis")),
    ("belgium", _words("belgium", "belgië", "belgique", "brussels", "bruxelles", "antwerp", "ghent", "gent",
                       "leuven", "liège", "liege")),
    ("austria", _words("austria", "österreich", "vienna", "wien", "graz", "linz", "salzburg", "innsbruck")),
    ("luxembourg", _words("luxembourg", "luxemburg")),
    ("europe_west", _words("monaco", "liechtenstein")),
    ("spain", _words("spain", "españa", "madrid", "barcelona", "valencia", "malaga", "málaga", "seville",
                     "sevilla", "bilbao")),
    ("italy", _words("italy", "italia", "milan", "milano", "rome", "roma", "turin", "torino", "bologna")),
    ("portugal", _words("portugal", "lisbon", "lisboa", "porto")),
    ("europe_south", _words("malta", "valletta", "sliema", "cyprus", "limassol", "nicosia")),
    # Greece and Eastern Europe are not targets (src/sources/filters.py): they get `default`.
    ("uae", _words("united arab emirates", "uae", "dubai", "abu dhabi", "sharjah")),
    ("qatar", _words("qatar", "doha")),
)
_REMOTE_PLACE = _words(
    "remote", "anywhere", "worldwide", "global", "emea", "europe", "eu", "distributed",
    "work from home", "home based", "home-based")

SALARY_REGIONS: tuple[str, ...] = (
    *(region for region, _ in _REGION_PATTERNS[:2]), "us",
    *(region for region, _ in _REGION_PATTERNS[2:]), "remote", "default",
)


# US states by name. Left out: Georgia (also a country), Washington (the city is matched by
# in_north_america), Maine and Nevada (parts of French and Spanish place names), New York (a metro).
_US_STATE_NAMES = _words(
    "united states", "usa", "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas",
    "kentucky", "louisiana", "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "new hampshire", "new jersey", "new mexico", "north carolina",
    "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina",
    "south dakota", "tennessee", "texas", "utah", "vermont", "virginia", "west virginia", "wisconsin",
    "wyoming")
# Upper case only: "Dublin, OH". A code after a comma, at the end or before a ZIP / another part.
_US_STATE_CODE = re.compile(rf",\s*({US_STATE_CODES})(?=\s*(,|$|\d))")
# State codes that are also the ISO codes of European countries, and the region of that country
# (None: a country this module does not price). "Berlin, DE" is Germany, "Wilmington, DE" Delaware.
_EUROPEAN_CODES = {"DE": "germany", "MT": "europe_south", "AL": None, "ME": None, "MD": None}


def _names_us_state(where: str, european_region: str | None) -> bool:
    if _US_STATE_NAMES.search(where):
        return True
    match = _US_STATE_CODE.search(where)
    if not match:
        return False
    code = match.group(1)
    if code not in _EUROPEAN_CODES:
        return True
    # "Remote, DE" is a remote role in Germany; "Berlin, DE" names a German city.
    return not _REMOTE_PLACE.search(where) and european_region != _EUROPEAN_CODES[code]


def place_region(where: str) -> str | None:
    """The salary region a place names (city or country), or None."""
    for region, pattern in _REGION_PATTERNS[:2]:  # Canada, then the expensive US metros
        if pattern.search(where):
            return region
    european = next((region for region, pattern in _REGION_PATTERNS[2:] if pattern.search(where)), None)
    if _names_us_state(where, european):
        return "us"
    if european:
        return european
    return "us" if in_north_america(where, state_codes=False) else None


def salary_region(job: Job) -> str:
    """The salary region of a job outside Türkiye (one of SALARY_REGIONS)."""
    if (job.eligibility or "") in ("remote_ok", "remote_unclear"):
        # Hired from Türkiye: employers pay by where the employee lives, not the office city.
        return "remote"
    where = job.location or ""
    region = place_region(where)
    if region:
        return region
    return "remote" if _REMOTE_PLACE.search(where) else "default"


def salary_for_region(region: str, table: dict[str, str], *, legacy: str = "") -> str:
    """The salary line for `region`: its own, its parent region's, `default`, then `legacy`."""
    for key in (region, _PARENT.get(region), "default"):
        value = (table.get(key) or "").strip() if key else ""
        if value:
            return value
    return legacy.strip()
