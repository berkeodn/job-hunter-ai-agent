"""The UK Home Office register of licensed sponsors (workers): companies that may sponsor a Skilled
Worker visa. A free CSV on gov.uk, refreshed on working days; its file name changes with each
update, so the link is read from the publication page.

Only a ranking signal: a UK job at a licensed sponsor is scored before other UK jobs, unless the
posting itself rules sponsorship out. Names in the register are legal entity names, so a company
known by another trading name is missed (no fuzzy matching: a false "sponsor" is worse).
"""

from __future__ import annotations

import csv
import io
import logging
import re
import unicodedata

import httpx

logger = logging.getLogger(__name__)

REGISTER_PAGE = "https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers"
_CSV_LINK = re.compile(r'href="(https://assets\.publishing\.service\.gov\.uk/[^"]+\.csv)"')
_ROUTE = "Skilled Worker"
# Dropped from the end of a name (and "the" from the start): "Acme (UK) Limited" = "Acme".
_LEGAL_SUFFIXES = frozenset({"ltd", "limited", "plc", "llp", "llc", "lp", "inc", "uk", "gmbh", "co"})
_NON_WORD = re.compile(r"[^a-z0-9]+")
_DOTLESS = str.maketrans({"ı": "i", "İ": "I"})


def normalize_company(name: str) -> str:
    """Lower case, ASCII, '&' as 'and', no punctuation, no legal suffix or leading 'the'."""
    folded = unicodedata.normalize("NFKD", (name or "").translate(_DOTLESS))
    plain = "".join(c for c in folded if not unicodedata.combining(c)).lower().replace("&", " and ")
    words = _NON_WORD.sub(" ", plain).split()
    while words and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    if words and words[0] == "the":
        words.pop(0)
    return " ".join(words)


def csv_link(page_html: str) -> str | None:
    """The register file linked from the publication page."""
    match = _CSV_LINK.search(page_html or "")
    return match.group(1) if match else None


def parse_register(text: str) -> frozenset[str]:
    """Normalised names of the organisations licensed for the Skilled Worker route."""
    rows = csv.DictReader(io.StringIO(text))
    names = (normalize_company(row.get("Organisation Name") or "") for row in rows
             if _ROUTE in (row.get("Route") or ""))
    return frozenset(name for name in names if name)


def load_sponsors(client: httpx.Client) -> frozenset[str]:
    """The current register; empty (with a warning) when gov.uk cannot be read, so ranking goes on."""
    try:
        page = client.get(REGISTER_PAGE, follow_redirects=True)
        page.raise_for_status()
        link = csv_link(page.text)
        if not link:
            logger.warning("UK sponsor register: no CSV link on the gov.uk page (layout changed?)")
            return frozenset()
        register = client.get(link, follow_redirects=True)
        register.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("UK sponsor register unavailable: %s", type(exc).__name__)
        return frozenset()
    sponsors = parse_register(register.content.decode("utf-8-sig", errors="replace"))
    logger.info("UK sponsor register: %d Skilled Worker sponsors", len(sponsors))
    return sponsors


def is_uk_sponsor(company: str, sponsors: frozenset[str]) -> bool:
    name = normalize_company(company)
    return bool(name) and name in sponsors
