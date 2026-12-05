import asyncio

import httpx
import pytest

from src.scraper import linkedin


def _run(monkeypatch, statuses: list[int]) -> tuple[httpx.Response | None, list[float], int]:
    queue = list(statuses)
    calls = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(queue.pop(0), text="<li>card</li>")

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(linkedin.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(linkedin.settings, "linkedin_retries", 2)
    monkeypatch.setattr(linkedin.settings, "linkedin_retry_wait_s", (3.0, 5.0))

    async def go() -> httpx.Response | None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await linkedin.get_search_page(client, "https://www.linkedin.com/jobs/search?x=1", 3)

    return asyncio.run(go()), sleeps, calls


def test_429_is_retried_after_3_to_5_seconds(monkeypatch) -> None:
    resp, sleeps, calls = _run(monkeypatch, [429, 200])
    assert resp is not None and resp.status_code == 200
    assert calls == 2 and len(sleeps) == 1 and 3.0 <= sleeps[0] <= 5.0


def test_gives_up_after_the_retries(monkeypatch) -> None:
    resp, sleeps, calls = _run(monkeypatch, [429, 429, 429])
    assert resp is None and calls == 3 and len(sleeps) == 2


@pytest.mark.parametrize("status", [400, 404, 500])
def test_other_errors_are_not_retried(monkeypatch, status: int) -> None:
    resp, sleeps, calls = _run(monkeypatch, [status])
    assert resp is None and calls == 1 and sleeps == []
