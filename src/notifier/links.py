"""Links in Telegram messages."""

from __future__ import annotations

import re

# Card links use country hosts and slugs ("uk.linkedin.com/jobs/view/lead-data-engineer-at-x-123"):
# the LinkedIn app opens the form it shares itself, www.linkedin.com/jobs/view/<id>/.
_LINKEDIN_JOB = re.compile(
    r"^https?://(?:(?:www|[a-z]{2,3})\.)?linkedin\.com/jobs/view/(?:[^/?#]*-)?(\d+)/?(?:[?#].*)?$",
    re.IGNORECASE,
)


def job_link(url: str) -> str:
    """A LinkedIn job link in the form the LinkedIn app opens; other links unchanged."""
    match = _LINKEDIN_JOB.match(url or "")
    return f"https://www.linkedin.com/jobs/view/{match.group(1)}/" if match else url
