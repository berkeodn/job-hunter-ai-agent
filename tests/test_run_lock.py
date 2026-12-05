"""One apply run per machine: the scheduled task and a run started by hand must not overlap."""

import asyncio

from src.applicant import runner
from src.applicant.run_lock import single_run


def test_second_holder_is_refused_until_the_first_releases(tmp_path):
    lock = tmp_path / "apply.lock"
    with single_run(lock) as first:
        assert first is True
        with single_run(lock) as second:
            assert second is False
    with single_run(lock) as again:
        assert again is True


def test_creates_the_lock_folder(tmp_path):
    lock = tmp_path / "logs" / "apply.lock"
    with single_run(lock) as acquired:
        assert acquired is True
    assert lock.parent.is_dir()


def _fake_run(calls):
    async def fake() -> None:
        calls.append("run")
        await asyncio.sleep(0)
    return fake


def test_main_skips_the_run_while_another_holds_the_lock(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(runner, "run_applicant", _fake_run(calls))
    lock = tmp_path / "apply.lock"
    with single_run(lock):
        runner.main(lock)
    assert calls == []


def test_main_runs_when_the_lock_is_free(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(runner, "run_applicant", _fake_run(calls))
    runner.main(tmp_path / "apply.lock")
    assert calls == ["run"]
