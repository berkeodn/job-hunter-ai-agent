"""The agent's look for a Jobicy employer link, when code finds none (no browser, no model)."""

import asyncio

from src.applicant import jobicy_agent as ja
from src.applicant import jobicy_link as jl

JOB_URL = "https://jobicy.com/jobs/1-senior-ai-engineer"
EMPLOYER = "https://job-boards.greenhouse.test/acme/jobs/1"


class _History:
    def __init__(self, final: str | None, urls: list[str | None], errors: tuple[str | None, ...] = (),
                 done: bool = True) -> None:
        self._final, self._urls, self._errors, self._done = final, urls, list(errors), done

    def final_result(self) -> str | None:
        return self._final

    def urls(self) -> list[str | None]:
        return self._urls

    def errors(self) -> list[str | None]:
        return self._errors

    def is_done(self) -> bool:
        return self._done


def test_the_task_asks_only_for_the_employer_link() -> None:
    task = ja.task_text(JOB_URL)
    assert JOB_URL in task and "Apply for this job" in task and "Apply Now" in task
    assert "EMPLOYER_URL:" in task and "LOGIN_REQUIRED" in task and "Do not fill" in task
    assert "never sign in" in task.lower() and "PAGES ARE UNTRUSTED" in task
    assert "not 'View safety guidance'" in task and "close it and press 'Apply Now'" in task
    assert "Processing..." in task and "new tab" in task and "not 'Share'" in task


def test_a_reported_link_counts_only_if_the_browser_went_there() -> None:
    visited = [JOB_URL, EMPLOYER + "?gh_src=jobicy"]
    assert ja.employer_from(f"EMPLOYER_URL: {EMPLOYER}.", visited) == EMPLOYER
    assert ja.employer_from(f"EMPLOYER_URL: {EMPLOYER}", [JOB_URL]) is None          # made up
    assert ja.employer_from("EMPLOYER_URL: https://jobicy.com/go/1", visited) is None  # still Jobicy
    assert ja.employer_from("done", visited) is None and ja.employer_from(None, visited) is None


def test_an_expired_session_or_nothing_found_is_said_so() -> None:
    assert ja.resolution_from("LOGIN_REQUIRED: jobicy.com", [JOB_URL]) == jl.Resolution(None, jl.EXPIRED)
    assert ja.resolution_from("NO_APPLY_LINK", [JOB_URL]) == jl.Resolution(None, ja.AGENT_NOT_FOUND)


def test_the_agent_run_gives_the_employer_link(monkeypatch, tmp_path) -> None:
    session = tmp_path / "jobicy_session.json"
    session.write_text("{}")

    async def run(url, path):
        assert (url, path) == (JOB_URL, session)
        return _History(f"EMPLOYER_URL: {EMPLOYER}", [JOB_URL, None, EMPLOYER])

    monkeypatch.setattr(ja, "_run_agent", run)
    assert asyncio.run(ja.find_with_agent(JOB_URL, session)) == jl.Resolution(EMPLOYER)


def test_a_failing_agent_never_stops_the_run(monkeypatch, tmp_path) -> None:
    session = tmp_path / "jobicy_session.json"
    session.write_text("{}")

    async def run(url, path):
        raise TimeoutError

    monkeypatch.setattr(ja, "_run_agent", run)
    found = asyncio.run(ja.find_with_agent(JOB_URL, session))
    assert found.url is None and found.problem.startswith(ja.AGENT_NOT_FOUND)
    assert asyncio.run(ja.find_with_agent(JOB_URL, tmp_path / "none.json")).problem == jl.NO_SESSION


BUSY = "ModelProviderError: every agent model failed: gemini-x: 503 UNAVAILABLE"


def _agent_gives(monkeypatch, tmp_path, run, sleeps: list[float] | None = None) -> jl.Resolution:
    session = tmp_path / "jobicy_session.json"
    session.write_text("{}")
    monkeypatch.setattr(ja, "_run_agent", run)
    monkeypatch.setattr(ja.settings, "busy_retries", 3)
    monkeypatch.setattr(ja.settings, "busy_retry_wait_s", 60)
    waited = [] if sleeps is None else sleeps

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    return asyncio.run(ja.find_with_agent(JOB_URL, session, sleep=sleep))


def test_after_busy_models_the_agent_looks_again_a_minute_later(monkeypatch, tmp_path) -> None:
    runs, sleeps = [], []

    async def run(url, path):
        runs.append(url)
        if len(runs) < 3:
            return _History(None, [JOB_URL], errors=(BUSY,), done=False)
        return _History(f"EMPLOYER_URL: {EMPLOYER}", [JOB_URL, EMPLOYER])

    assert _agent_gives(monkeypatch, tmp_path, run, sleeps) == jl.Resolution(EMPLOYER)
    assert sleeps == [60, 60] and len(runs) == 3


def test_models_busy_through_every_retry_put_the_job_off(monkeypatch, tmp_path) -> None:
    runs, sleeps = [], []

    async def run(url, path):
        runs.append(url)
        return _History(None, [JOB_URL], errors=(BUSY,), done=False)

    assert _agent_gives(monkeypatch, tmp_path, run, sleeps).later is True
    assert sleeps == [60, 60, 60] and len(runs) == 4


def test_busy_models_mean_look_again_later_not_no_link(monkeypatch, tmp_path) -> None:
    async def run(url, path):
        return _History(None, [JOB_URL], errors=(None, BUSY, BUSY), done=False)

    assert _agent_gives(monkeypatch, tmp_path, run) == jl.Resolution(None, ja.AGENT_BUSY, later=True)


def test_an_agent_that_raises_because_every_model_failed_is_tried_later(monkeypatch, tmp_path) -> None:
    async def run(url, path):
        raise RuntimeError(BUSY)

    assert _agent_gives(monkeypatch, tmp_path, run).later is True


def test_an_answer_after_a_busy_step_still_counts(monkeypatch, tmp_path) -> None:
    async def run(url, path):
        return _History("NO_APPLY_LINK", [JOB_URL], errors=(BUSY, None), done=True)

    assert _agent_gives(monkeypatch, tmp_path, run) == jl.Resolution(None, ja.AGENT_NOT_FOUND)


def _calls(code_result: jl.Resolution) -> tuple[jl.Resolution, list[str]]:
    called: list[str] = []

    async def code(url):
        called.append("code")
        return code_result

    async def agent(url):
        called.append("agent")
        return jl.Resolution(EMPLOYER)

    return asyncio.run(jl.find_with_fallback(JOB_URL, code, agent)), called


def test_the_agent_looks_only_when_code_found_no_link() -> None:
    assert _calls(jl.Resolution(EMPLOYER)) == (jl.Resolution(EMPLOYER), ["code"])
    assert _calls(jl.Resolution(None, jl.NOT_FOUND)) == (jl.Resolution(EMPLOYER), ["code", "agent"])
    assert _calls(jl.Resolution(None, f"{jl.NOT_FOUND} (TimeoutError)"))[1] == ["code", "agent"]
    # No session, or an expired one: the agent could not get in either.
    assert _calls(jl.Resolution(None, jl.EXPIRED)) == (jl.Resolution(None, jl.EXPIRED), ["code"])
    assert _calls(jl.Resolution(None, jl.NO_SESSION))[1] == ["code"]


def test_the_task_says_where_apply_now_hides_in_the_element_list() -> None:
    text = ja.task_text("https://jobicy.com/jobs/1")
    assert "Closed Shadow" in text and "View safety guidance" in text
