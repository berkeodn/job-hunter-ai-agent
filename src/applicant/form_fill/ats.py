"""The only per-site code of the form engine: which ATS a URL belongs to, and its form page.

Everything else (reading fields, answering, filling, submitting) is the same for every site.
Sites not listed here go to the browser agent.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

_ATS_HOSTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("lever", re.compile(r"(^|\.)lever\.co$")),
    ("greenhouse", re.compile(r"(^|\.)greenhouse\.io$")),
    ("ashby", re.compile(r"^jobs\.ashbyhq\.com$")),
    ("workable", re.compile(r"^apply\.workable\.com$")),
)
# Path suffix of the application page, added when the URL is the job description page.
_FORM_SUFFIX = {"lever": "/apply", "ashby": "/application", "workable": "/apply/"}
_GREENHOUSE_ID = re.compile(r"^greenhouse:([\w-]+):(\d+)$")
_GREENHOUSE_EMBED = "https://job-boards.greenhouse.io/embed/job_app?for={board}&token={job}"


def form_ats(url: str) -> str:
    """'lever' | 'greenhouse' | 'ashby' | 'workable', or '' when the engine does not handle the site."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    for name, pattern in _ATS_HOSTS:
        if pattern.search(host):
            return name
    # A company careers page that embeds a Greenhouse form names the job in `gh_jid`.
    if "gh_jid" in {k.lower() for k in parse_qs(parts.query)}:
        return "greenhouse"
    return ""


def engine_handles(url: str, *, source: str, job_id: str) -> bool:
    """True when the form engine can try this job: a known ATS URL, or a Greenhouse board job
    whose embed form can be built from its id (the API's link is often the company's own site)."""
    return bool(form_ats(url)) or (source == "greenhouse" and bool(_GREENHOUSE_ID.match(job_id or "")))


def _with_suffix(url: str, suffix: str) -> str:
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if path.endswith(suffix.rstrip("/")):
        return url
    return urlunsplit(parts._replace(path=path + suffix))


def form_url(url: str, *, source: str, job_id: str) -> str:
    """The page that holds the application form for this job."""
    if source == "greenhouse":
        match = _GREENHOUSE_ID.match(job_id or "")
        if match:
            return _GREENHOUSE_EMBED.format(board=match.group(1), job=match.group(2))
    suffix = _FORM_SUFFIX.get(form_ats(url))
    return _with_suffix(url, suffix) if suffix else url
