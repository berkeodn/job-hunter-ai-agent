import asyncio
from types import SimpleNamespace

import httpx
import pytest
from google.genai.errors import ClientError, ServerError

from src.applicant.form_fill.llm import FormModelBusy, FormModelError, ask_json
from src.rate_limit import ModelLimits, RateLimiter


class FakeModels:
    def __init__(self, script: dict[str, list]) -> None:
        self.script = script
        self.calls: list[str] = []

    async def generate_content(self, *, model: str, contents: str, config: dict):
        self.calls.append(model)
        step = self.script[model].pop(0)
        if isinstance(step, Exception):
            raise step
        return SimpleNamespace(text=step)


def _client(script: dict[str, list]):
    models = FakeModels(script)
    return SimpleNamespace(aio=SimpleNamespace(models=models)), models


def _limiters(**limits: ModelLimits):
    table = {name: RateLimiter(lim) for name, lim in limits.items()}
    return lambda name: table.setdefault(name, RateLimiter(ModelLimits(rpm=1000)))


def _daily_429() -> ClientError:
    return ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota",
                                       "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})


async def _no_sleep(_: float) -> None:
    return None


def _ask(client, models=("a", "b"), limiter_for=None):
    return asyncio.run(ask_json("prompt", list(models), client=client,
                                limiter_for=limiter_for or _limiters(), sleep=_no_sleep))


def test_first_model_answers() -> None:
    client, models = _client({"a": ['{"answers": {}}']})
    assert _ask(client) == '{"answers": {}}'
    assert models.calls == ["a"]


@pytest.mark.parametrize("error", [
    ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}}),
    httpx.ConnectError("down"),
])
def test_busy_or_unreachable_model_hands_over(error: Exception) -> None:
    client, models = _client({"a": [error], "b": ['{"answers": {}}']})
    assert _ask(client) == '{"answers": {}}'
    assert models.calls == ["a", "b"]


def test_daily_quota_retires_the_model_for_every_user() -> None:
    limiters = _limiters()
    client, models = _client({"a": [_daily_429()], "b": ["{}", "{}"]})
    _ask(client, limiter_for=limiters)
    assert limiters("a").daily_share_used()
    _ask(client, limiter_for=limiters)
    assert models.calls == ["a", "b", "b"]


def test_empty_or_non_json_reply_tries_the_next_model() -> None:
    client, _ = _client({"a": ["sorry, I cannot"], "b": ['{"answers": {"f1": "x"}}']})
    assert _ask(client) == '{"answers": {"f1": "x"}}'


def test_model_that_would_wait_too_long_is_skipped() -> None:
    limiters = _limiters(a=ModelLimits(rpm=1))
    limiters("a").record(10)
    client, models = _client({"b": ["{}"]})
    _ask(client, limiter_for=limiters)
    assert models.calls == ["b"]


def test_every_model_failing_raises() -> None:
    client, _ = _client({"a": [httpx.ConnectError("x")], "b": [ClientError(400, {"error": {"code": 400, "message": "bad"}})]})
    with pytest.raises(FormModelError):
        _ask(client)


def test_no_models_raises() -> None:
    client, _ = _client({})
    with pytest.raises(FormModelError):
        _ask(client, models=())


def test_temperature_reaches_the_model() -> None:
    seen: list[dict] = []

    class Models:
        async def generate_content(self, *, model: str, contents: str, config: dict):
            seen.append(config)
            return SimpleNamespace(text='{"ok": true}')

    client = SimpleNamespace(aio=SimpleNamespace(models=Models()))
    asyncio.run(ask_json("p", ["a"], client=client, limiter_for=_limiters(), sleep=_no_sleep, temperature=0.7))
    asyncio.run(ask_json("p", ["a"], client=client, limiter_for=_limiters(), sleep=_no_sleep))
    assert [c["temperature"] for c in seen] == [0.7, 0.2]
    assert all(c["response_mime_type"] == "application/json" for c in seen)


def _busy_503() -> ServerError:
    return ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "high demand"}})


def test_every_model_busy_is_worth_asking_again() -> None:
    client, _ = _client({"a": [_busy_503()], "b": [_busy_503()]})
    with pytest.raises(FormModelBusy):
        _ask(client)


def test_every_model_out_of_daily_quota_is_not_busy() -> None:
    client, _ = _client({"a": [_daily_429()], "b": [_daily_429()]})
    with pytest.raises(FormModelError) as raised:
        _ask(client)
    assert not isinstance(raised.value, FormModelBusy) and "daily quota" in str(raised.value)


class _Hangs:
    """A model call that never comes back (run 47372211284: gemini-3.8-flash, 300 s, no answer)."""


def test_a_model_that_never_answers_hands_over_after_its_time() -> None:
    class Models(FakeModels):
        async def generate_content(self, *, model: str, contents: str, config: dict):
            if self.script[model][0] is _Hangs:
                self.calls.append(model)
                await asyncio.sleep(3600)
            return await super().generate_content(model=model, contents=contents, config=config)

    models = Models({"a": [_Hangs], "b": ['{"answers": {}}']})
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    text = asyncio.run(ask_json("p", ["a", "b"], client=client, limiter_for=_limiters(), sleep=_no_sleep,
                                answer_timeout_s=0.05))
    assert text == '{"answers": {}}' and models.calls == ["a", "b"]


def test_every_model_hanging_is_worth_asking_again() -> None:
    class Models:
        async def generate_content(self, *, model: str, contents: str, config: dict):
            await asyncio.sleep(3600)

    client = SimpleNamespace(aio=SimpleNamespace(models=Models()))
    with pytest.raises(FormModelBusy):
        asyncio.run(ask_json("p", ["a", "b"], client=client, limiter_for=_limiters(), sleep=_no_sleep,
                             answer_timeout_s=0.02))


def test_writing_and_form_calls_give_each_model_a_time_limit() -> None:
    from pathlib import Path

    from config import Settings

    root = Path(__file__).resolve().parents[1]
    for path in ("src/applicant/tailoring/drafting.py", "src/applicant/adapters/form_adapter.py"):
        assert "answer_timeout_s=settings.model_answer_timeout_s" in (root / path).read_text("utf-8"), path
    limit = Settings().model_answer_timeout_s
    assert 30 <= limit <= Settings().writing_call_timeout_s / 3      # room for the next models in one call
