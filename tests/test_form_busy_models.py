"""Busy form models: the form engine asks again after a minute, then the job waits (no model call)."""

import asyncio

import pytest

from src.applicant.adapters import form_adapter as fa
from src.applicant.form_fill.llm import FormModelBusy, FormModelError


class _Model:
    def __init__(self, busy_times: int) -> None:
        self.busy_times, self.calls = busy_times, 0

    async def ask(self, prompt: str) -> str:
        self.calls += 1
        if self.calls <= self.busy_times:
            raise FormModelBusy("no model answered")
        return "{}"


def _adapter(model: _Model, monkeypatch, sleeps: list[float]) -> fa.FormAdapter:
    monkeypatch.setattr(fa.settings, "busy_retries", 3)
    monkeypatch.setattr(fa.settings, "busy_retry_wait_s", 60)

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return fa.FormAdapter(ask=model.ask, dry_run=True, sleep=sleep)


def test_busy_models_are_asked_again_after_a_minute(monkeypatch) -> None:
    model, sleeps = _Model(busy_times=2), []
    assert asyncio.run(_adapter(model, monkeypatch, sleeps)._ask_patiently("p")) == "{}"
    assert sleeps == [60, 60] and model.calls == 3


def test_still_busy_after_the_retries_gives_up(monkeypatch) -> None:
    model, sleeps = _Model(busy_times=99), []
    with pytest.raises(FormModelBusy):
        asyncio.run(_adapter(model, monkeypatch, sleeps)._ask_patiently("p"))
    assert sleeps == [60, 60, 60] and model.calls == 4


def test_a_missing_key_is_not_waited_for(monkeypatch) -> None:
    sleeps: list[float] = []

    async def no_key(prompt: str) -> str:
        raise FormModelError("GEMINI_API_KEY is not set")

    adapter = _adapter(_Model(0), monkeypatch, sleeps)
    adapter._ask = no_key
    with pytest.raises(FormModelError):
        asyncio.run(adapter._ask_patiently("p"))
    assert sleeps == []


def test_busy_models_say_so_in_the_result() -> None:
    assert fa.model_failure(FormModelBusy("x")).message.startswith(fa.MODELS_BUSY)
    assert fa.model_failure(FormModelError("no key")).message.startswith("form model unavailable")
