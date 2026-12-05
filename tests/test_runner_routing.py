import asyncio
from pathlib import Path

import pytest

from src.applicant import runner
from src.applicant.base import ApplicantProfile, ApplyResult
from src.db.models import Job

_PROFILE = ApplicantProfile(**dict.fromkeys(
    ["first_name", "last_name", "email", "phone", "linkedin_url", "location", "address_line", "city",
     "postal_code", "district", "education", "university", "current_company", "summary"], ""))


class FakeAdapter:
    def __init__(self, name: str, result: ApplyResult) -> None:
        self.name, self.result, self.calls = name, result, []

    async def apply(self, url, profile, context=None):
        self.calls.append((url, context))
        return self.result


@pytest.mark.parametrize("url, key", [
    ("https://www.linkedin.com/jobs/view/1", "agent"),
    ("https://jobs.lever.co/acme/1", "form"),
    ("https://job-boards.greenhouse.io/acme/jobs/2", "form"),
    ("https://jobs.ashbyhq.com/acme/3", "form"),
    ("https://acme.wd1.myworkdayjobs.com/job/4", "agent"),
    ("https://acme.com/careers?gh_jid=42", "form"),
])
def test_pick_adapter(url: str, key: str) -> None:
    assert runner._pick_adapter(url) == key


def test_pick_adapter_uses_the_greenhouse_job_id() -> None:
    assert runner._pick_adapter("https://careers.acme.com/jobs/42", _job()) == "form"


def _install(monkeypatch, form: ApplyResult, agent: ApplyResult) -> tuple[FakeAdapter, FakeAdapter]:
    adapters = {"form": FakeAdapter("form", form), "agent": FakeAdapter("agent", agent)}
    monkeypatch.setattr(runner, "_ADAPTERS", adapters)
    return adapters["form"], adapters["agent"]


def _job() -> Job:
    return Job(job_id="greenhouse:acme:42", source="greenhouse", title="DE", company="Acme",
               location="Berlin", description="d", url="https://job-boards.greenhouse.io/acme/jobs/42")


def test_form_engine_success_skips_the_agent(monkeypatch) -> None:
    form, agent = _install(monkeypatch, ApplyResult(True, "Submitted"), ApplyResult(False, "x"))
    result = asyncio.run(runner._run_adapter("form", _job().url, _job(), _PROFILE))
    assert result.success and not agent.calls
    url, context = form.calls[0]
    assert url == "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=42"
    assert context.title == "DE" and context.description == "d"


def test_form_engine_hands_over_to_the_agent(monkeypatch) -> None:
    _form, agent = _install(monkeypatch, ApplyResult(False, "fallback: no form"), ApplyResult(True, "ok"))
    result = asyncio.run(runner._run_adapter("form", _job().url, _job(), _PROFILE))
    assert result.message == "ok"
    assert agent.calls[0][0] == _job().url          # the agent starts from the job's own link


@pytest.mark.parametrize("message", ["captcha challenge after submit", "job_closed: gone",
                                     "unconfirmed: submit clicked, no confirmation seen",
                                     "form model unavailable: x", "models_busy: form models busy"])
def test_final_form_outcomes_do_not_reach_the_agent(monkeypatch, message: str) -> None:
    _form, agent = _install(monkeypatch, ApplyResult(False, message), ApplyResult(True, "ok"))
    result = asyncio.run(runner._run_adapter("form", _job().url, _job(), _PROFILE))
    assert result.message == message and not agent.calls


def test_agent_route_goes_straight_to_the_agent(monkeypatch) -> None:
    form, agent = _install(monkeypatch, ApplyResult(True, "x"), ApplyResult(True, "ok"))
    asyncio.run(runner._run_adapter("agent", "https://example.com/job", _job(), _PROFILE))
    assert agent.calls and not form.calls


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def test_unconfirmed_submission_is_final_and_not_retried(monkeypatch) -> None:
    message = "unconfirmed: submit clicked, no confirmation seen (9 fields); check your email"
    _form, agent = _install(monkeypatch, ApplyResult(False, message), ApplyResult(True, "ok"))
    job, session = _job(), FakeSession()
    result = asyncio.run(runner._apply_to_job(job, _PROFILE, session))
    assert job.apply_status == "unconfirmed" and job.applied_at is not None
    assert not result.success and not agent.calls and session.commits


def _busy_apply(monkeypatch, minutes_since_send: int) -> tuple[Job, ApplyResult]:
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(runner.settings, "letter_wait_hours", 6)
    _form, agent = _install(monkeypatch, ApplyResult(False, "models_busy: form models busy"), ApplyResult(True, "ok"))
    job = _job()
    job.apply_status, job.approved_at = "reviewed", datetime.now(timezone.utc) - timedelta(minutes=minutes_since_send)
    result = asyncio.run(runner._apply_to_job(job, _PROFILE, FakeSession()))
    assert not agent.calls
    return job, result


def test_busy_models_leave_a_sent_job_waiting_for_a_later_run(monkeypatch) -> None:
    job, result = _busy_apply(monkeypatch, minutes_since_send=10)
    assert job.apply_status == "reviewed" and job.applied_at is None
    assert result.message.startswith(runner.WAITS) and not result.success


def test_busy_models_long_after_send_fail_the_job(monkeypatch) -> None:
    job, result = _busy_apply(monkeypatch, minutes_since_send=7 * 60)
    assert job.apply_status == "failed" and not result.message.startswith(runner.WAITS)


def test_member_only_board_is_handed_to_the_user_without_running_an_adapter(monkeypatch) -> None:
    form, agent = _install(monkeypatch, ApplyResult(True, "x"), ApplyResult(True, "ok"))
    alerts: list[tuple[str, list]] = []
    monkeypatch.setattr(runner, "send_alert", lambda text, buttons=None, **k: alerts.append((text, buttons)))
    job = Job(job_id="weworkremotely:acme-data-engineer", source="weworkremotely", title="Data Engineer",
              company="Acme", url="https://weworkremotely.com/remote-jobs/acme-data-engineer",
              apply_url="https://weworkremotely.com/remote-jobs/acme-data-engineer")
    session = FakeSession()

    assert runner.hand_to_user_if_blocked(job, session) is True
    assert job.apply_status == "manual" and session.commits
    assert not form.calls and not agent.calls
    [(text, buttons)] = alerts
    assert "Acme" in text and "signed-in members" in text
    assert buttons == [[{"text": "\U0001f4dd Apply on the site", "url": job.apply_url}]]      # no Retry


def test_other_sources_are_not_handed_over(monkeypatch) -> None:
    monkeypatch.setattr(runner, "send_alert", lambda *a, **k: pytest.fail("no alert expected"))
    job = Job(job_id="greenhouse:a:1", source="greenhouse", title="T", company="C", url="https://x")
    assert runner.hand_to_user_if_blocked(job, FakeSession()) is False
    assert job.apply_status is None


def test_agent_reporting_an_account_wall_hands_the_job_to_the_user(monkeypatch) -> None:
    _install(monkeypatch, ApplyResult(False, "fallback: no application form found"),
             ApplyResult(False, "login_required: acme.wd3.myworkdayjobs.com needs an account"))
    job, session = _job(), FakeSession()
    result = asyncio.run(runner._apply_to_job(job, _PROFILE, session))
    assert job.apply_status == "manual" and not result.success
    assert result.message.startswith("manual:") and "myworkdayjobs" in result.message


class CrashingAdapter(FakeAdapter):
    async def apply(self, url, profile, context=None):
        self.calls.append((url, context))
        raise RuntimeError("storageState.cookies[5].partitionKey: expected string, got object")


def test_a_crashing_adapter_fails_its_job_instead_of_stopping_the_run(monkeypatch) -> None:
    # Run 47391650410: the form engine raised on the 4th of 10 jobs and the other 6 never ran.
    crashing = CrashingAdapter("form", ApplyResult(False, "unused"))
    agent = FakeAdapter("agent", ApplyResult(True, "ok"))
    monkeypatch.setattr(runner, "_ADAPTERS", {"form": crashing, "agent": agent})
    result = asyncio.run(runner._run_adapter("form", _job().url, _job(), _PROFILE))
    assert not result.success and result.message.startswith("crashed:") and "RuntimeError" in result.message
    assert not agent.calls                       # a crash may come after submit: no second try on its own


@pytest.mark.parametrize(("success", "message", "owner"), [
    (False, "captcha:https://x", True),
    (False, "manual: Workday asks you to sign in", True),
    (False, "unconfirmed: blank page after Submit", True),
    (False, "browser_loop_detected: stuck", True),
    (False, "crashed: ValidationError: x", True),
    (False, "job_closed: posting removed", False),
    (False, "waits: models busy", False),
    (True, "applied", False),
])
def test_the_owner_gets_the_documents_whenever_the_bot_did_not_apply(success: bool, message: str,
                                                                    owner: bool) -> None:
    assert runner.owner_applies(ApplyResult(success=success, message=message)) is owner


def test_the_run_sends_the_documents_after_each_outcome_the_owner_finishes() -> None:
    src = Path(runner.__file__).read_text(encoding="utf-8")
    assert src.count("_send_docs_to_owner(job, prepared, result)") >= 2  # the manual branch and the rest
    assert "_send_stored_docs_to_owner(job, profile, docs_root)" in src  # Jobicy handover, before drafting


def test_letters_go_without_a_review_step_by_default() -> None:
    # The owner, 2026-12-05: the letters look good, apply without asking.
    from config import Settings

    assert Settings.model_fields["tailored_docs_review"].default is False


def test_no_idle_wait_between_applications() -> None:
    # Each application takes minutes already; the 30-90 s pause only kept the next run waiting.
    src = Path(runner.__file__).read_text(encoding="utf-8")
    assert "before next application" not in src and "random.uniform" not in src


def test_the_apply_button_opens_the_form_the_bot_was_on() -> None:
    job = Job(job_id="j", title="t", company="c", url="https://www.linkedin.com/jobs/view/1", apply_url="")
    form = "https://jobs.ashbyhq.com/x/1/application"
    assert runner.apply_link(job, ApplyResult(False, f"captcha:{form}")) == form
    assert runner.apply_link(job, ApplyResult(False, "failed: x")) == "https://www.linkedin.com/jobs/view/1"
    job.apply_url = "https://boards.greenhouse.io/x/jobs/2"
    assert runner.apply_link(job, ApplyResult(False, "manual: sign in")) == job.apply_url
    assert runner.apply_link(job, None) == job.apply_url
