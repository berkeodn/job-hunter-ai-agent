import asyncio
from datetime import datetime, timedelta

import pytest

from src.matcher.profile import SearchQuery
from src.scraper import linkedin
from src.scraper.linkedin import RawJob, search_window

HOUR = 3600


@pytest.mark.parametrize("configured, since_last_h, expected", [
    ("r86400", 6, "r28800"),            # 6 h since the last scrape + 2 h margin
    ("r86400", 1, "r14400"),            # never below 4 h
    ("r86400", 30, "r86400"),           # runs were skipped: up to the search's own window
    ("r604800", 6, "r28800"),           # Türkiye's 7 days shrink the same way
    ("r86400", None, "r86400"),         # first run: the configured window
    ("not-a-window", 6, "not-a-window"),  # unknown format: left as configured
])
def test_search_window(configured: str, since_last_h: float | None, expected: str) -> None:
    since = None if since_last_h is None else since_last_h * HOUR
    assert search_window(configured, since, margin_s=2 * HOUR, min_s=4 * HOUR) == expected


def test_last_scrape_age(monkeypatch) -> None:
    now = datetime(2026, 12, 3, 12, 0)
    assert linkedin.seconds_since(datetime(2026, 12, 3, 6, 0), now=now) == 6 * HOUR
    assert linkedin.seconds_since(None, now=now) is None


class _Resp:
    def __init__(self, page: int) -> None:
        self.text = str(page)
        self.url = f"https://www.linkedin.com/jobs/search?start={page}"


def test_pages_stop_at_the_cap(monkeypatch) -> None:
    requested: list[int] = []

    async def fake_get(client, url, page):
        requested.append(page)
        return _Resp(page)

    async def no_sleep(_):
        return None

    def cards(text: str) -> list[RawJob]:
        page = int(text)
        return [RawJob(f"{page}-{i}", "Data Engineer", "C", "Berlin", "u", "") for i in range(10)]

    monkeypatch.setattr(linkedin, "get_search_page", fake_get)
    monkeypatch.setattr(linkedin, "_parse_job_cards", cards)
    monkeypatch.setattr(linkedin, "_parse_total_results", lambda text: 10_000)
    monkeypatch.setattr(linkedin.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(linkedin.settings, "linkedin_max_pages", 3)

    jobs = asyncio.run(linkedin.scrape_all_pages(SearchQuery(keywords="data engineer", location="EU")))
    assert requested == [1, 2, 3] and len(jobs) == 30
