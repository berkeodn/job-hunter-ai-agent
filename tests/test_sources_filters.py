from datetime import datetime, timedelta, timezone

import pytest

from src.sources.config import DEFAULT_TITLE_PATTERNS
from src.sources.filters import assess_location, is_recent, title_matches, visa_signal
from src.sources.models import Posting

NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def _p(location: str = "", remote: bool | None = None, restrictions=(), visa=None, desc: str = "") -> Posting:
    return Posting(
        source="t", external_id="1", title="Data Engineer", company="C", location=location,
        url="https://x", remote=remote, location_restrictions=tuple(restrictions),
        visa_sponsorship=visa, description=desc,
    )


@pytest.mark.parametrize("title", [
    "Senior Data Engineer, Customer & Data", "AI Engineer", "Generative AI Engineer", "Applied AI Engineer",
    "GenAI Engineer", "Gen-AI Engineer", "AI/ML Engineer", "ML/AI Engineer", "AI & ML Engineer",
    "Big Data Engineer", "Senior Data Engineer (m/w/d)", "KI-Engineer", "Lead AI Engineer - Agents",
    "Data Engineer II", "Veri Mühendisi", "Kıdemli Veri Mühendisi", "Yapay Zeka Mühendisi",
])
def test_title_matches_ai_and_data_engineers(title: str) -> None:
    assert title_matches(title, DEFAULT_TITLE_PATTERNS)


# Data analytics and BI roles too (owner, 2026-12-03).
@pytest.mark.parametrize("title", [
    "Data Analyst", "Senior Data Analyst", "Data Analyst (No Experience Required)", "Analytics Engineer",
    "Senior Analytics Engineer / BI Developer (dbt, SQL & Power BI)", "Data Analytics Engineer", "BI Developer",
    "Power BI Developer", "BI Engineer", "BI Analyst", "Business Intelligence Analyst",
    "Business Intelligence Developer", "Business-Intelligence Engineer", "Analytics Developer",
    "Veri Analisti", "Kıdemli Veri Analisti", "İş Zekası Uzmanı", "İş Zekası Geliştiricisi",
    # LinkedIn Türkiye, 2026-12-05/11: three such postings were dropped by the title filter.
    "Veri Analitiği Uzmanı", "Big Data & GCP | Veri Analitiği Uzmanı", "VERİ ANALİTİĞİ UZMANI",
    "Veri Analitik Uzmanı",
])
def test_title_matches_data_analytics_and_bi_roles(title: str) -> None:
    assert title_matches(title, DEFAULT_TITLE_PATTERNS)


@pytest.mark.parametrize("title", [
    "Account Executive, AI Native", "Senior React Full-stack Developer",
    "Software Engineer, Front-End", "Senior Full-Stack Engineer (Python/Django)", "Retail Manager",
    # Close but not the roles searched for.
    "Machine Learning Engineer", "LLM Engineer (Agents)", "MLOps Engineer",
    "Data Scientist", "Software Engineer, Machine Learning", "Software Engineer - AI",
    "Data Platform Engineer", "Data Engineering Manager", "AI Product Manager", "AI Platform Engineer",
    # "AI <something> Engineer" and AI developers stay out (owner, 2026-12-03).
    "AI Product Engineer", "AI Automation Engineer", "AI Developer", "AI/ML Developer",
    "AI Forward Deployed Engineer", "Bioinformatics Analyst", "Financial Analyst", "Product Analyst",
])
def test_title_rejects_other_roles(title: str) -> None:
    assert not title_matches(title, DEFAULT_TITLE_PATTERNS)


def test_is_recent() -> None:
    assert is_recent(NOW - timedelta(days=3), 14, NOW)
    assert not is_recent(NOW - timedelta(days=30), 14, NOW)
    assert is_recent(None, 14, NOW)


@pytest.mark.parametrize("posting, keep", [
    (_p(remote=True), True),                                           # remote, no restriction
    (_p(remote=True, restrictions=["Germany", "Turkey"]), True),
    (_p(remote=True, restrictions=["United States"]), False),
    (_p("USA", remote=True), False),
    (_p("Worldwide", remote=True), True),
    (_p("Europe, EMEA, Germany, European timezones", remote=True), True),
    (_p("Americas, LATAM, Canada, USA timezones", remote=True), False),
    (_p("REMOTE (US; East Coast time preferred)", remote=True), False),
    (_p("Hub - Berlin", remote=False), True),                         # relocation Europe
    (_p("London, United Kingdom", remote=False), True),
    (_p("San Francisco, CA | Seattle, WA", remote=False), False),     # US onsite, no visa
    (_p("San Francisco, CA", remote=False, desc="We sponsor visas for this role."), True),
    (_p("San Francisco, CA", remote=False, desc="We are unable to sponsor visas."), False),
    (_p("Singapore, Singapore", remote=False), False),
    (_p("Istanbul, Turkey", remote=False), True),
    (_p("", remote=None), True),                                       # unknown: LLM decides
    (_p("REMOTE (India) | Full-time", remote=True), False),
    (_p("Seoul, South Korea", remote=False), False),
    (_p("REMOTE (EU) | Full-time", remote=True), True),
    # review 2026-12-02: Greenhouse remote rows without the word "remote"
    (_p("EMEA"), True),
    (_p("Home based - Worldwide"), True),
    (_p("Home based - EMEA"), True),
    (_p("Distributed"), True),
    # bare German / UK / NL / CH cities
    (_p("Düsseldorf"), True),
    (_p("Glasgow, Scotland"), True),
    (_p("Den Haag"), True),
    (_p("Basel"), True),
    (_p("Somewhere Small", visa=True), True),                          # visa offered: keep, AI decides
    # U.S. spelled with dots, and "us" as a word
    (_p("Remote (U.S. only)", remote=True), False),
    (_p("Remote - U.S.", remote=True), False),
    (_p("REMOTE | https://acme.com/about-us", remote=True), True),
    # two-letter codes
    (_p("Remote, DE", remote=True), True),
    (_p("Bengaluru, IN"), False),
    # Gulf: Dubai / Abu Dhabi / Doha are relocation targets; Greece and Eastern Europe are not.
    (_p("Dubai, UAE"), True),
    (_p("Abu Dhabi, United Arab Emirates"), True),
    (_p("Doha, Qatar"), True),
    (_p("Remote - Dubai", remote=True), False),                        # remote limited to the UAE
    (_p("Riyadh, Saudi Arabia"), False),
    (_p("Athens, Greece"), False),
    (_p("Warsaw, Poland"), False),
    (_p("Bucharest, Romania"), False),
    (_p("Remote - Europe (Poland, Germany)", remote=True), True),       # remote across Europe stays
])
def test_assess_location(posting: Posting, keep: bool) -> None:
    assert assess_location(posting).keep is keep


@pytest.mark.parametrize("text, expected", [
    ("Visa sponsorship available", True),
    ("We offer relocation support and help with your visa", True),
    ("| ONSITE | VISA + relocation |", True),
    ("We are not able to sponsor visas at this time", False),
    ("Candidates must be authorized to work in the U.S. without sponsorship", False),
    ("Great team, great product", None),
    ("We are unable to provide visa sponsorship", False),
    ("Visa sponsorship is not available for this role", False),
    ("This role is not eligible for visa sponsorship", False),
    ("We do not provide visa sponsorship", False),
    ("We are not sponsoring visas at this time", False),
    ("We offer relocation assistance to Berlin", None),
    ("| NO VISA | ONSITE |", False),
    ("VISA: no", False),
    # Company-wide boilerplate is not an offer for this role (American Express, 2026-12-03).
    ("Depending on factors such as business requirements, the nature of the position, cost and applicable laws, "
     "American Express may provide visa sponsorship for certain positions.", None),
    ("Visa sponsorship may be available for select roles.", None),
    ("We may offer visa sponsorship in some cases.", None),
    ("Visa sponsorship is available for this role.", True),
])
def test_visa_signal(text: str, expected) -> None:
    assert visa_signal(text) is expected


@pytest.mark.parametrize("title, blocked", [
    ("Data Engineer, Internal Tools", False),
    ("Data Engineer, International Payments", False),
    ("Member of Technical Staff, ML", False),
    ("Data Engineering Intern", True),
    ("Staff Data Engineer", True),
    ("Engineering Manager, Data", True),
    ("Senior ML Engineer (C#)", True),
    ("iOS Engineer - AI Model Evaluator", True),
    ("Customer Success Engineer - AI SaaS", True),
    ("LLM Agent Engineer - Production", False),
])
def test_deal_breakers_match_whole_words(title: str, blocked: bool) -> None:
    from src.sources.config import SourcesConfig
    from src.sources.filters import has_deal_breaker

    assert has_deal_breaker(title, (*SourcesConfig().title_deal_breakers, "c#")) is blocked


@pytest.mark.parametrize("where, out", [
    ("Warsaw, Mazowieckie, Poland", True),
    ("Athens, Attica, Greece", True),
    ("Bucharest, Romania (Remote)", True),
    ("European Union", False),
    ("Poland or Germany", False),          # names a target too
    ("Berlin, Germany", False),
    ("", False),
])
def test_outside_targets_drops_linkedin_cards_only_in_unwanted_places(where: str, out: bool) -> None:
    from src.sources.filters import outside_targets

    assert outside_targets(where) is out
