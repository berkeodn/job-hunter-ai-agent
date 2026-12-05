"""Start the apply workflow (apply.yml) right after an Apply or Send press.

The Windows ingest runs `gh workflow run` (gh is logged in there for artifact downloads). A failure is
logged and never stops the ingest: the workflow watchdog (workflow_watchdog.py) starts it later, and
apply.yml's concurrency group queues a run behind one in progress.
"""

from __future__ import annotations

import logging
import re
import subprocess
from collections.abc import Callable

logger = logging.getLogger(__name__)

APPLY_WORKFLOW = "apply.yml"
GH_TIMEOUT_S = 30
# owner/name as GitHub allows them; anything else (empty, a flag, extra words) is refused.
_REPO_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/[A-Za-z0-9._-]+")


def valid_repo(repo: str) -> bool:
    return bool(_REPO_PATTERN.fullmatch(repo or ""))


def start_workflow(
    repo: str,
    workflow: str,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> bool:
    """Run `gh workflow run <workflow> -R <repo>`. True when gh accepted it; never raises.
    Logs the exit code only, never gh's output."""
    if not valid_repo(repo):
        logger.warning("Workflow trigger: apply_workflow_repo is not owner/name; %s not started", workflow)
        return False
    command = ["gh", "workflow", "run", workflow, "-R", repo]
    try:
        result = run(command, timeout=GH_TIMEOUT_S, capture_output=True, check=False)
    except subprocess.TimeoutExpired:
        logger.warning("Workflow trigger: gh gave no answer in %s s; %s not started", GH_TIMEOUT_S, workflow)
        return False
    except OSError as e:
        logger.warning("Workflow trigger: gh could not start (%s); %s not started", type(e).__name__, workflow)
        return False
    if result.returncode != 0:
        logger.warning("Workflow trigger: gh exited with code %s; %s not started", result.returncode, workflow)
        return False
    logger.info("Workflow trigger: %s started", workflow)
    return True


def trigger_apply_workflow(
    repo: str,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> bool:
    """Start apply.yml; see start_workflow."""
    return start_workflow(repo, APPLY_WORKFLOW, run)
