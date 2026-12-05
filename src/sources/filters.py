"""Cheap checks that run before any LLM call: role title, posting age, and whether the
owner (based in Türkiye, needs visa sponsorship abroad) can take the job at all."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache

from .models import Posting

_TURKEY = re.compile(r"(?i)\b(turkey|türkiye|turkiye|istanbul|ankara|izmir)\b")
_WORLDWIDE = re.compile(r"(?i)\b(worldwide|anywhere|global|globally|emea|europe|european|eu|cet|cest|utc\s*[+±])\b")
_EUROPE = re.compile(
    r"(?i)\b(germany|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|"
    r"netherlands|amsterdam|rotterdam|utrecht|eindhoven|united kingdom|uk|england|london|manchester|"
    r"edinburgh|ireland|dublin|france|paris|lyon|spain|madrid|barcelona|valencia|portugal|lisbon|porto|"
    r"sweden|stockholm|gothenburg|denmark|copenhagen|finland|helsinki|"
    r"norway|oslo|switzerland|zurich|zürich|geneva|lausanne|austria|vienna|belgium|brussels|antwerp|"
    r"italy|milan|rome|"
    r"luxembourg|cyprus|limassol|malta|"
    r"iceland|reykjavik|"
    r"düsseldorf|dusseldorf|leipzig|nürnberg|nuremberg|nurnberg|karlsruhe|hannover|hanover|dresden|bonn|"
    r"essen|dortmund|bremen|mannheim|heidelberg|freiburg|aachen|münster|potsdam|darmstadt|"
    r"bristol|glasgow|scotland|wales|cardiff|cambridge|oxford|leeds|birmingham|belfast|"
    r"the hague|den haag|delft|leiden|haarlem|basel|bern|ghent|gent|leuven|"
    r"bilbao|malaga|málaga|seville|sevilla|turin|torino|"
    r"bologna|naples|marseille|toulouse|nantes|lille|bordeaux|nice|grenoble|montpellier|"
    r"aarhus|malmö|malmo|uppsala|tampere|espoo|bergen|trondheim|graz|salzburg|linz|innsbruck)\b"
)
US_STATE_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|"
    "NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
_NORTH_AMERICA_NAMES = re.compile(
    r"\b(united states|usa|americas|north america|latam|canada|toronto|vancouver|montreal|"
    r"new york|nyc|san francisco|seattle|boston|austin|chicago|los angeles|denver|atlanta|miami|"
    r"washington|bay area|silicon valley|san jose|palo alto|mountain view|menlo park|"
    r"sunnyvale|san diego|portland|philadelphia|pittsburgh|dallas|houston)\b"
    r"|\bu\.s\.(a\.)?(?!\w)",
    re.IGNORECASE,
)
# Not relocation targets (owner's choice, 2026-12-03): on-site roles there are dropped, and they are
# scored last. A remote role open across Europe is still fine.
_UNWANTED_PLACES = re.compile(
    r"(?i)\b(greece|athens|thessaloniki|poland|polska|warsaw|warszawa|krakow|kraków|wroclaw|wrocław|gdansk|"
    r"gdańsk|poznan|poznań|lodz|łódź|czechia|czech republic|prague|praha|brno|romania|bucharest|cluj|iasi|"
    r"timisoara|hungary|budapest|bulgaria|sofia|plovdiv|estonia|tallinn|tartu|latvia|riga|lithuania|vilnius|"
    r"kaunas|croatia|zagreb|serbia|belgrade|novi sad|slovenia|ljubljana|slovakia|bratislava|bosnia|sarajevo|"
    r"north macedonia|skopje|albania|tirana|montenegro|podgorica|moldova|chisinau|ukraine|kyiv|kiev|lviv|"
    r"belarus|minsk)\b"
)
# Gulf cities the owner would relocate to; remote roles limited to them stay out (_OTHER_REGION).
_GULF = re.compile(r"(?i)\b(united arab emirates|uae|dubai|abu dhabi|sharjah|qatar|doha)\b")
# "US" as a country code is upper case; "us" is a word ("about us", "join us").
_US_CODE = re.compile(r"\bUS\b")
# Regions the owner did not ask for; a remote role limited to one of them is not takeable.
_OTHER_REGION = re.compile(
    r"(?i)\b(india|apac|asia|asia[- ]pacific|latam|latin america|south america|brazil|mexico|"
    r"argentina|colombia|philippines|pakistan|bangladesh|vietnam|indonesia|malaysia|australia|"
    r"new zealand|japan|singapore|south korea|korea|seoul|china|hong kong|taiwan|africa|nigeria|kenya|"
    r"bengaluru|bangalore|hyderabad|pune|chennai|mumbai|delhi|new delhi|gurgaon|gurugram|noida|kolkata|"
    r"tokyo|osaka|sydney|melbourne|shanghai|beijing|shenzhen|taipei|manila|jakarta|kuala lumpur|"
    r"bangkok|ho chi minh|hanoi|são paulo|sao paulo|buenos aires|bogota|bogotá|mexico city|lagos|nairobi|"
    r"cape town|johannesburg|dubai|abu dhabi|riyadh|doha|tel aviv|cairo)\b"
)
# Case-sensitive on purpose: ", IN" / ", OR" are states, ", in" / ", or" are words.
_US_STATE_SUFFIX = re.compile(rf",\s*({US_STATE_CODES})\b")
_VISA_NEGATIVE = re.compile(
    r"(?i)("
    r"\b(unable|not able|cannot|can't|can not|do not|does not|don't|doesn't|won't|will not|are not|is not|"
    r"isn't|aren't|not)\b[^.\n]{0,40}\bsponsor"
    r"|\bsponsorship\b[^.\n]{0,30}\b(not available|unavailable|not provided|not offered|not possible)"
    r"|not eligible for (visa |immigration )?sponsorship|\bno (visa |immigration )?sponsorship"
    r"|without (the need for )?(visa |immigration )?sponsorship"
    r"|must be (legally )?(authori[sz]ed|eligible) to work in the (u\.?s|united states|us)"
    r"|us citizens? only|u\.s\. citizens? only|security clearance|\bno visas?\b|\bvisa\s*:\s*no\b"
    r")"
)
# Relocation help alone is not a visa offer (relevant for US onsite roles).
_VISA_POSITIVE = re.compile(
    r"(visa sponsorship|sponsor(ing|s)? (your |work |a |the )?visas?|visa support|help with (your |the )?visa|"
    r"immigration support|\bVISA\b)",
    re.IGNORECASE,
)
_VISA_TOKEN = re.compile(r"\bVISA\b")  # HN convention, upper case only
# Company-wide boilerplate that some roles may be sponsored is not an offer for this one:
# "American Express may provide visa sponsorship for certain positions" (2026-12-03).
_VISA_HEDGED = re.compile(
    r"(?i)(\b(may|might|could)\b[^.\n]{0,25}\b(provide|offer|consider|support)\b[^.\n]{0,15}\bsponsorship\b"
    r"[^.\n]{0,30}\b(certain|some|select|specific)\b"
    r"|\bsponsorship\b[^.\n]{0,20}\b(may|might)\b[^.\n]{0,10}\bbe\b[^.\n]{0,15}\bfor\b[^.\n]{0,10}"
    r"\b(certain|some|select|specific)\b)"
)
# A plain offer wins over a hedge after it: "We do sponsor visas! However, we aren't able to
# sponsor visas for every role" (Anthropic). Worded so that no negation matches.
_VISA_AFFIRMED = re.compile(
    r"(?i)(\bwe (do |can |will |are happy to |are able to )?sponsor (work )?visas?\b"
    r"|(?<!no )\bvisa sponsorship (is )?(available|offered|provided)\b"
    r"|\bvisa sponsorship\s*:\s*(yes|available|provided)\b)"
)


_REMOTE_HINT = re.compile(r"(?i)\b(remote|home[- ]based|distributed|work from home|wfh|anywhere)\b")


@dataclass(frozen=True)
class LocationVerdict:
    keep: bool
    reason: str


@lru_cache(maxsize=32)
def _compile(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


def title_matches(title: str, patterns: tuple[str, ...]) -> bool:
    return any(rx.search(title or "") for rx in _compile(tuple(patterns)))


def has_deal_breaker(title: str, terms: tuple[str, ...]) -> bool:
    """Whole-word match: "intern" must not hit "Internal Tools" or "International"."""
    lowered = (title or "").lower()
    return any(
        re.search(rf"(?<!\w){re.escape(term.strip().lower())}(?!\w)", lowered)
        for term in terms
        if term.strip()
    )


def is_recent(posted_at: datetime | None, max_age_days: int, now: datetime) -> bool:
    if posted_at is None or max_age_days <= 0:
        return True
    return posted_at >= now - timedelta(days=max_age_days)


def visa_signal(text: str) -> bool | None:
    """True if the text offers sponsorship/relocation, False if it rules it out, else None."""
    if not text:
        return None
    if _VISA_AFFIRMED.search(text):
        return True
    if _VISA_NEGATIVE.search(text):
        return False
    if _VISA_HEDGED.search(text):
        return None
    hit = _VISA_POSITIVE.search(text)
    # A bare "visa" only counts in HN's upper-case VISA convention ("Visa: not provided" is not an offer).
    if hit and (hit.group(0).lower() != "visa" or _VISA_TOKEN.search(text)):
        return True
    return None


def names_turkey(where: str) -> bool:
    """True when a location names Türkiye or one of its big cities."""
    return bool(_TURKEY.search(where or ""))


def unwanted_place(where: str) -> bool:
    """True when a location names Greece or Eastern Europe, which the owner does not target."""
    return bool(_UNWANTED_PLACES.search(where or ""))


def outside_targets(where: str) -> bool:
    """True when a place names only Greece / Eastern Europe (no other target, Europe-wide or
    Türkiye): such LinkedIn cards are dropped before their details are fetched."""
    where = where or ""
    if not unwanted_place(where):
        return False
    return not (_EUROPE.search(where) or _WORLDWIDE.search(where) or _TURKEY.search(where))


def in_north_america(where: str, *, state_codes: bool = True) -> bool:
    # Two-letter suffixes are ambiguous on remote rows ("Remote, DE" is Germany, not Delaware).
    if _NORTH_AMERICA_NAMES.search(where) or _US_CODE.search(where):
        return True
    return state_codes and bool(_US_STATE_SUFFIX.search(where))


def _remote_verdict(p: Posting, where: str) -> LocationVerdict:
    if p.location_restrictions:
        ok = any(_TURKEY.search(c) for c in p.location_restrictions)
        return LocationVerdict(ok, "remote, Türkiye allowed" if ok else "remote, Türkiye not in hiring countries")
    if _TURKEY.search(where) or _WORLDWIDE.search(where) or _EUROPE.search(where) or unwanted_place(where):
        return LocationVerdict(True, "remote, worldwide/EMEA/Europe")
    if in_north_america(where, state_codes=False):
        return LocationVerdict(False, "remote, North America only")
    if _OTHER_REGION.search(where):
        return LocationVerdict(False, "remote, limited to another region")
    return LocationVerdict(True, "remote, region not stated")


def _visa_offered(p: Posting) -> bool:
    return bool(p.visa_sponsorship if p.visa_sponsorship is not None else visa_signal(p.description))


def assess_location(p: Posting) -> LocationVerdict:
    where = p.location or ""
    if _TURKEY.search(where):
        return LocationVerdict(True, "Türkiye")
    if p.remote or _REMOTE_HINT.search(where):
        return _remote_verdict(p, where)
    if not where.strip():
        return LocationVerdict(True, "location not stated")
    if _EUROPE.search(where) or _WORLDWIDE.search(where):
        return LocationVerdict(True, "Europe/EMEA (relocation or remote)")
    if _GULF.search(where):
        return LocationVerdict(True, "UAE/Qatar (relocation)")
    if unwanted_place(where):
        return LocationVerdict(False, "Greece/Eastern Europe (not a relocation target)")
    if _OTHER_REGION.search(where):
        return LocationVerdict(False, "outside Türkiye/Europe/North America")
    if in_north_america(where):
        visa = _visa_offered(p)
        return LocationVerdict(visa, "North America, visa offered" if visa else "North America, no visa offer")
    if _visa_offered(p):
        return LocationVerdict(True, "unknown place, visa offered")
    return LocationVerdict(False, "outside Türkiye/Europe/North America")
