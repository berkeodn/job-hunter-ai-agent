import httpx
import pytest

from src.scraper import linkedin_detail
from src.scraper.linkedin_detail import DetailResult, fetch_detail, parse_detail

PAGE = """<html><body>
<div class="show-more-less-html__markup"><p>We build data platforms.</p><ul><li>Python</li><li>Spark</li></ul></div>
<ul><li class="description__job-criteria-item"><h3>Workplace type</h3><span>Hybrid</span></li></ul>
</body></html>"""
CLOSED = "<html><body><figure class='closed-job'>No longer accepting applications</figure>" \
         "<div class='show-more-less-html__markup'>Old text</div></body></html>"


class FakePacer:
    def __init__(self) -> None:
        self.waits = 0
        self.holds: list[float] = []

    def wait(self) -> None:
        self.waits += 1

    def hold(self, seconds: float) -> None:
        self.holds.append(seconds)


def _client(*responses: tuple[int, str]) -> tuple[httpx.Client, list[str]]:
    queue = list(responses)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        status, body = queue.pop(0)
        return httpx.Response(status, text=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def _fetch(client: httpx.Client, pacer: FakePacer) -> DetailResult:
    return fetch_detail(client, "https://www.linkedin.com/jobs/view/1", "Data Engineer", pacer=pacer,
                        retries=2, retry_wait=(3.0, 5.0))


def test_parse_detail_reads_description_and_work_type() -> None:
    description, work_type = parse_detail(PAGE, "Data Engineer")
    assert "We build data platforms." in description and "Spark" in description
    assert work_type == "Hybrid"


def test_ok_page() -> None:
    client, seen = _client((200, PAGE))
    pacer = FakePacer()
    result = _fetch(client, pacer)
    assert result.status == "ok" and "Python" in result.description and result.work_type == "Hybrid"
    assert pacer.waits == 1 and len(seen) == 1


def test_429_holds_every_fetcher_3_to_5_s_and_retries() -> None:
    client, seen = _client((429, ""), (200, PAGE))
    pacer = FakePacer()
    assert _fetch(client, pacer).status == "ok"
    assert len(seen) == 2 and pacer.waits == 2
    assert len(pacer.holds) == 1 and 3.0 <= pacer.holds[0] <= 5.0


def test_429_after_every_retry_fails_without_a_description() -> None:
    client, seen = _client((429, ""), (429, ""), (429, ""))
    result = _fetch(client, FakePacer())
    assert result.status == "failed" and "429" in result.reason and len(seen) == 3


@pytest.mark.parametrize("status", [404, 410])
def test_gone_page_is_closed(status: int) -> None:
    client, _ = _client((status, ""))
    assert _fetch(client, FakePacer()).status == "closed"


def test_page_saying_no_longer_accepting_is_closed() -> None:
    client, _ = _client((200, CLOSED))
    assert _fetch(client, FakePacer()).status == "closed"


def test_page_without_a_description_fails() -> None:
    # A login wall or a new page layout: scoring it blind would waste the call.
    client, _ = _client((200, "<html><body>Sign in to view</body></html>"))
    result = _fetch(client, FakePacer())
    assert result.status == "failed" and "no description" in result.reason


def test_network_error_fails(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert _fetch(client, FakePacer()).status == "failed"


def test_other_http_error_fails() -> None:
    client, _ = _client((500, ""))
    assert _fetch(client, FakePacer()).reason == "HTTP 500"


def test_module_exposes_work_type_parser() -> None:
    assert linkedin_detail.parse_work_type is not None
