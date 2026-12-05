"""The employer link of a Jobicy job, found in a real browser on fake Jobicy pages (no network)."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.applicant import jobicy_link as jl
from src.applicant.jobicy_shadow import shadow_apply_id

JOB_URL = "https://jobicy.com/jobs/1-senior-ai-engineer"
EMPLOYER = "https://careers.acme.test/apply/1"   # reserved TLD: nothing leaves the machine
PAGE_TOP = (
    '<html><body><a href="https://jobicy.com/jobs/1-senior-ai-engineer">Apply now ></a>'
    '<p>About Acme: see <a href="https://acme.example">acme.example</a>.</p>'
    "<h3>Continue on the employer website</h3>"
)
PAGES = {
    "direct": PAGE_TOP + f'<a href="{EMPLOYER}" target="_blank">Apply Now</a></body></html>',
    "redirect": PAGE_TOP + '<a href="/go/1">Apply Now</a></body></html>',
    "popup": PAGE_TOP + "<button onclick=\"window.open('/go/1')\">Apply Now</button></body></html>",
    "same_tab": PAGE_TOP + "<button onclick=\"location.href='/go/1'\">Apply Now</button></body></html>",
    "guest": PAGE_TOP + (
        "<button id=\"jv-open-apply-auth\" onclick=\"document.getElementById('m').style.display='block'\">"
        "Apply Now</button><div id=\"m\" style=\"display:none\">One quick step before you apply. "
        "Sign in or create a free account to continue to the employer's application.</div></body></html>"),
    "none": PAGE_TOP + "</body></html>",
    # A sign-in window with a "Continue with Google" button: never pressed.
    "guest_oauth": PAGE_TOP + (
        "<button onclick=\"openGate()\">Apply Now</button>"
        "<div id=\"m\" role=\"dialog\" style=\"display:none\">"
        "<button onclick=\"window.open('https://accounts.google.test/signin')\">Continue with Google</button>"
        "</div><script>function openGate() { document.getElementById('m').style.display = 'block';"
        " setTimeout(function () { var t = document.createElement('p');"
        " t.textContent = 'Sign in or create a free account to continue to the employer application.';"
        " document.getElementById('m').appendChild(t); }, 1500); }</script></body></html>"),
    # A link back to the job page whose click handler opens the employer: it has to be pressed.
    "js_link": PAGE_TOP + (
        "<a href=\"https://jobicy.com/jobs/1-senior-ai-engineer#\" "
        "onclick=\"window.open('/go/1'); return false;\">Apply Now</a></body></html>"),
    # Signed in, the step may not say "Apply Now": a control styled as the apply button...
    "classed": PAGE_TOP + (
        "<button class=\"jv-apply-primary\" onclick=\"window.open('/go/1')\">Continue</button></body></html>"),
    # ... or a plain link to the employer in the application section.
    "section_link": PAGE_TOP + (
        f'<div id="job-application"><h3>Next step</h3><a href="{EMPLOYER}" target="_blank">Go</a></div>'
        "</body></html>"),
    # A jump to the application section is not the step itself and is not pressed.
    "jump_only": PAGE_TOP + '<a href="#job-application">Apply now</a><div id="job-application"></div></body></html>',
    # Signed in, Jobicy adds Apply Now once the application block is on screen (seen 2026-12-03).
    "on_screen": PAGE_TOP + (
        '<a href="#job-application">Apply for this job</a><div style="height:4000px"></div>'
        '<div id="job-application" class="jv-application-body"></div><script>'
        "new IntersectionObserver(function (entries, seen) { if (entries[0].isIntersecting) {"
        " seen.disconnect(); document.getElementById('job-application').innerHTML ="
        " '<button class=\"jv-apply-primary\" onclick=\"window.open(\\'/go/1\\')\">Apply Now</button>'; }"
        " }).observe(document.getElementById('job-application'));</script></body></html>"),
    # Seen 2026-12-03: Apply Now appears only after "Apply for this job" is pressed, and it opens a
    # safety-tips window whose button goes on to the employer.
    "jobicy_flow": PAGE_TOP + (
        "<a href=\"#job-application\" onclick=\"document.getElementById('job-application').innerHTML ="
        " '<button class=jv-apply-primary onclick=showTips()>Apply Now</button>'\">Apply for this job</a>"
        "<button class=\"jv-utility-button\">Share</button>"
        "<div id=\"job-application\" class=\"jv-application-body\"></div>"
        "<div id=\"tips\" role=\"dialog\" style=\"display:none\"><button aria-label=\"Close dialog\">x</button>"
        "<p>Protect your personal information.</p>"
        "<button onclick=\"window.open('/go/1')\">Continue to employer</button></div>"
        "<script>function showTips() { document.getElementById('tips').style.display = 'block'; }</script>"
        "</body></html>"),
    # The opener's text carries more than the words (an icon, a hidden label).
    "opener_icon": PAGE_TOP + (
        "<a href=\"#job-application\" onclick=\"document.getElementById('job-application').innerHTML ="
        " '<button onclick=window.open(\\'/go/1\\')>Apply Now</button>'\">Apply for this job "
        "<span class=\"sr-only\">(opens the application)</span> <i>&#8595;</i></a>"
        "<div id=\"job-application\"></div></body></html>"),
    # Signed in, Apply Now may be a plain element with a click handler, not a link or a button.
    "div_button": PAGE_TOP + (
        "<div class=\"jv-application-body\"><div class=\"jv-cta\" onclick=\"window.open('/go/1')\">"
        "<span>Apply Now</span></div></div></body></html>"),
    # WP Job Manager's own apply button: an <input> whose label is its value, not its text.
    "input_button": PAGE_TOP + (
        "<div class=\"job_application jv-application\"><input type=\"button\" class=\"application_button button\""
        " value=\"Apply Now\" onclick=\"window.open('/go/1')\"></div></body></html>"),
    # Seen 2026-12-04 (run 47372211284): "Apply for this job" adds the block, where Apply Now sits in a
    # closed shadow root (out of reach of page scripts and locators) and opens the employer only on a
    # real click; "View safety guidance" just before it opens a window with nothing that goes on.
    "closed_shadow": PAGE_TOP + (
        "<a href=\"#job-application\" onclick=\"openBlock()\">Apply for this job</a>"
        "<div id=\"job-application\" class=\"job_application jv-application\"></div>"
        "<div id=\"tips\" role=\"dialog\" style=\"display:none\"><button aria-label=\"Close dialog\">x</button>"
        "<p>Job Search Safety Tips</p></div><script>function openBlock() {"
        " var block = document.getElementById('job-application');"
        " block.innerHTML = '<div class=jv-apply-panel><h3>Continue on the employer website</h3>'"
        " + '<button onclick=showTips()>View safety guidance</button></div><jv-apply-now></jv-apply-now>';"
        " var root = block.querySelector('jv-apply-now').attachShadow({mode: 'closed'});"
        " root.innerHTML = '<button style=\"width:300px;height:40px\">Apply Now <svg width=10 height=10></svg></button>';"
        " root.querySelector('button').addEventListener('click', function (e) {"
        "  if (e.isTrusted) { window.open('/go/1'); } }); }"
        " function showTips() { document.getElementById('tips').style.display = 'block'; }</script></body></html>"),
    # The button is added by the page's script after it has loaded.
    "late": PAGE_TOP + (
        "<div id=\"slot\"></div><script>setTimeout(function () { document.getElementById('slot').innerHTML ="
        " '<button onclick=\\'window.open(\"/go/1\")\\'>Apply Now</button>'; }, 1200)</script></body></html>"),
}


def _find(kind: str) -> jl.Resolution:
    from playwright.async_api import async_playwright

    async def go():
        async with async_playwright() as pw:
            browser = None
            for kwargs in ({"channel": "chrome"}, {}):
                try:
                    browser = await pw.chromium.launch(headless=True, **kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                pytest.skip("no Chrome or Chromium for Playwright")
            try:
                context = await browser.new_context()

                async def handler(route):
                    url = route.request.url
                    if url.startswith(JOB_URL):
                        await route.fulfill(content_type="text/html", body=PAGES[kind])
                    elif url == "https://jobicy.com/go/1":      # a redirect page (route 302s are not re-routed)
                        await route.fulfill(content_type="text/html",
                                            body=f"<script>location.replace('{EMPLOYER}')</script>")
                    elif url.startswith(EMPLOYER):
                        await route.fulfill(content_type="text/html", body="<h1>Apply for Senior AI Engineer</h1>")
                    else:
                        await route.fulfill(status=404, body="")

                await context.route("**/*", handler)
                return await jl.find_employer_link(context, JOB_URL, wait_s=3)
            finally:
                await browser.close()

    return asyncio.run(go())


@pytest.mark.parametrize(
    "kind", ["direct", "redirect", "popup", "same_tab", "js_link", "late", "classed", "section_link", "on_screen",
             "jobicy_flow", "opener_icon", "div_button", "input_button", "closed_shadow"])
def test_the_employer_link_is_found(kind: str) -> None:
    assert _find(kind) == jl.Resolution(EMPLOYER)


def test_a_sign_in_window_is_never_used_to_sign_in(caplog) -> None:
    with caplog.at_level("INFO", logger=jl.__name__):
        found = _find("guest_oauth")
    assert found.url is None and found.problem == jl.EXPIRED
    assert "Continue with Google" not in caplog.text                # never pressed


def test_a_sign_in_box_means_the_session_expired() -> None:
    found = _find("guest")
    assert found.url is None and found.problem == jl.EXPIRED


def test_no_apply_step_is_reported_not_guessed(caplog) -> None:
    with caplog.at_level("INFO", logger=jl.__name__):
        found = _find("none")
    assert found.url is None and found.problem == jl.NOT_FOUND     # acme.example in the text is ignored
    assert 'a "Apply now >"' in caplog.text and "signed-out gate: no" in caplog.text   # for the run log


def test_a_jump_to_the_application_section_is_not_the_step() -> None:
    assert _find("jump_only").problem == jl.NOT_FOUND


def test_urls_inside_and_outside_jobicy() -> None:
    assert jl.is_jobicy("https://jobicy.com/jobs/1") and jl.is_jobicy("https://www.jobicy.com/x")
    assert not jl.is_jobicy("https://notjobicy.com/") and not jl.is_jobicy("")
    assert jl.external(EMPLOYER) == EMPLOYER
    assert jl.external("https://jobicy.com/go/1") is None and jl.external("mailto:a@b.c") is None


def test_without_a_session_file_the_owner_is_told_how_to_save_one(tmp_path) -> None:
    found = asyncio.run(jl.find_with_session(JOB_URL, tmp_path / "missing.json"))
    assert found.url is None and "save_site_session.py jobicy" in found.problem


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def _job(url: str, apply_url: str = "") -> SimpleNamespace:
    return SimpleNamespace(url=url, apply_url=apply_url or url, apply_status="approved", title="T", company="C")


def test_a_found_link_becomes_the_apply_url() -> None:
    job, session = _job(JOB_URL), _Session()

    async def find(url):
        assert url == JOB_URL
        return jl.Resolution(EMPLOYER)

    assert asyncio.run(jl.link_or_hand_over(job, session, find)) is None
    assert job.apply_url == EMPLOYER and job.apply_status == "approved" and session.commits == 1


def test_no_link_hands_the_job_to_the_owner() -> None:
    job, session = _job(JOB_URL), _Session()

    async def find(url):
        return jl.Resolution(None, jl.EXPIRED)

    assert asyncio.run(jl.link_or_hand_over(job, session, find)) == jl.EXPIRED
    assert job.apply_status == "manual" and job.apply_url == JOB_URL


def _busy_lookup(approved_hours_ago: float, monkeypatch) -> tuple[SimpleNamespace, _Session, str | None]:
    monkeypatch.setattr(jl.settings, "letter_wait_hours", 6)
    job, session = _job(JOB_URL), _Session()
    job.approved_at = datetime.now(timezone.utc) - timedelta(hours=approved_hours_ago)

    async def find(url):
        return jl.Resolution(None, "The AI models were busy", later=True)

    return job, session, asyncio.run(jl.link_or_hand_over(job, session, find))


def test_busy_models_leave_the_job_for_a_later_run(monkeypatch) -> None:
    job, session, outcome = _busy_lookup(1, monkeypatch)
    assert outcome == jl.LATER
    assert (job.apply_status, job.apply_url, session.commits) == ("approved", JOB_URL, 0)


def test_after_the_wait_busy_models_hand_the_job_over(monkeypatch) -> None:
    job, _, outcome = _busy_lookup(7, monkeypatch)
    assert outcome == "The AI models were busy" and job.apply_status == "manual"


def test_other_jobs_and_already_linked_jobicy_jobs_are_left_alone() -> None:
    async def find(url):
        raise AssertionError("no lookup")

    for job in (_job("https://arbeitnow.com/jobs/1"), _job(JOB_URL, apply_url=EMPLOYER)):
        assert asyncio.run(jl.link_or_hand_over(job, _Session(), find)) is None


def test_the_check_command_wants_one_jobicy_link(capsys) -> None:
    assert jl.main(["jobicy_link"]) == 2 and jl.main(["jobicy_link", "https://example.test/jobs/1"]) == 2
    assert "Usage" in capsys.readouterr().out


def _el(name: str, *children: dict, shadow: list | None = None, **attrs: str) -> dict:
    flat = [part for pair in attrs.items() for part in pair]
    node = {"nodeType": 1, "nodeName": name, "backendNodeId": hash(name) % 1000, "attributes": flat,
            "children": list(children)}
    return {**node, "shadowRoots": shadow} if shadow else node


def _txt(text: str) -> dict:
    return {"nodeType": 3, "nodeName": "#text", "nodeValue": text}


def _root(kind: str, *children: dict) -> dict:
    return {"nodeType": 11, "nodeName": "#document-fragment", "shadowRootType": kind, "children": list(children)}


def test_an_apply_now_inside_a_shadow_root_is_found_in_the_dom_tree() -> None:
    button = {**_el("BUTTON", _txt(" Apply\n Now "), _el("svg")), "backendNodeId": 42}
    tree = _el("#document", _el("BODY", _el("H3", _txt("Continue on the employer website")),
                                _el("JV-APPLY-NOW", shadow=[_root("closed", button)])))
    assert shadow_apply_id(tree) == 42


def test_only_a_bare_apply_now_control_in_a_page_made_shadow_root_counts() -> None:
    outside = _el("BUTTON", _txt("Apply Now"))                                  # locators already see it
    browser_made = _el("INPUT", shadow=[_root("user-agent", _el("DIV", _txt("Apply Now")))])
    wordy = _el("X-CARD", shadow=[_root("open", _el("BUTTON", _txt("Apply now for the newsletter")))])
    plain = _el("X-CARD", shadow=[_root("closed", _el("SPAN", _txt("Apply Now")))])
    assert shadow_apply_id(_el("#document", _el("BODY", outside, browser_made, wordy, plain))) is None


@pytest.mark.parametrize(("url", "closed"), [
    ("https://job-boards.greenhouse.io/monzo?error=true", True),       # Monzo, 2026-12-04: posting removed
    ("https://job-boards.greenhouse.io/monzo/jobs/6180814", False),
    ("https://boards.greenhouse.io/acme/jobs/1?gh_src=jobicy", False),
    (EMPLOYER, False),
])
def test_an_employer_page_that_says_the_posting_is_gone(url: str, closed: bool) -> None:
    assert jl.closed_posting(url) is closed


def test_a_link_to_a_removed_posting_closes_the_job_instead_of_drafting() -> None:
    job, session = _job(JOB_URL), _Session()

    async def find(url):
        return jl.Resolution("https://job-boards.greenhouse.io/monzo?error=true")

    assert asyncio.run(jl.link_or_hand_over(job, session, find)) == jl.CLOSED
    assert (job.apply_status, job.apply_url, session.commits) == ("closed", JOB_URL, 1)


def test_the_runner_skips_a_job_found_closed_without_sending_it_to_the_owner() -> None:
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src/applicant/runner.py").read_text("utf-8")
    assert "if jobicy_problem == CLOSED:" in src
