"""Local fingerprint tracking for optional hard-stop (pairs with register_should_stop_callback).

Mid-run loop prompt (extra ``UserMessage`` when browser-use's loop detector nudges) lives in
``agent_adapter``; this module does not inject prompts.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, deque
from typing import Any

logger = logging.getLogger(__name__)

# Actions that change nothing on the form. A run of steps made only of these is no progress, whatever
# the amounts: the Somerset run scrolled up and down by 3, 5 and 10 pages for 25 steps, which no
# fingerprint count caught.
IDLE_ACTIONS = frozenset({"scroll", "wait", "find_text", "screenshot", "search_page", "find_elements"})


def idle_stop_reason(idle_steps: int, limit: int) -> str | None:
    """Why the run stops after `idle_steps` steps in a row that only scrolled or waited (limit 0 = never)."""
    if limit <= 0 or idle_steps < limit:
        return None
    return f"{idle_steps} steps in a row only scrolled or waited (limit {limit})"


# What browser-use returns (as a plain result, not an error) for an index that is not on the page.
# A run clicked index 530 seven times while the form's indices were above 10,000.
MISSING_INDEX = "not available - page may have changed"


def missing_index_stop_reason(steps: int, limit: int) -> str | None:
    """Why the run stops after `steps` recent steps used an index not on the page (limit 0 = never)."""
    if limit <= 0 or steps < limit:
        return None
    return f"{steps} recent steps used an element index that is not on the page (limit {limit})"


# Actions the repeat guard neither counts nor lets break a repeat: the idle guard covers them.
REPEAT_FREE = IDLE_ACTIONS | {"done"}


class RepeatGuard:
    """Refuses an action identical (name and parameters) to the last `limit` ones run.

    Run 47314337259 typed the same address into the same field six times: the field held the value, but
    browser-use shows a private value as a <secret> name and the model took that for a wrong value.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._last: str | None = None
        self._count = 0

    def refusal(self, name: str, params: Any) -> str | None:
        """None to run the action, or the message the model gets instead (limit 0 = never refuse)."""
        if self._limit <= 0 or name in REPEAT_FREE:
            return None
        signature = f"{name}|{json.dumps(params, sort_keys=True, default=str)}"
        if signature != self._last:
            self._last, self._count = signature, 1
            return None
        if self._count >= self._limit:
            return (f"Not run: you already did exactly this {self._count} times in a row; again will not help. "
                    "If the field shows a <secret> name, it is filled. Otherwise do it another way (upload_file "
                    "for a file box, a click to pick from a list) or go on to the next field.")
        self._count += 1
        return None


def _hit_missing_index(result: Any) -> bool:
    text = f"{getattr(result, 'extracted_content', '') or ''} {getattr(result, 'error', '') or ''}"
    return MISSING_INDEX in text


def _action_name(action: Any) -> str:
    try:
        data = action.model_dump(exclude_unset=True)
    except Exception:
        return ""
    return next(iter(data), "") if data else ""


def _fingerprint_action(action: Any) -> str:
    try:
        data = action.model_dump(exclude_unset=True)
    except Exception:
        return f"unknown|{type(action).__name__}"
    if not data:
        return "empty"
    name = next(iter(data.keys()))
    params = data.get(name, {})
    if isinstance(params, dict):
        return f"{name}|{json.dumps(params, sort_keys=True, default=str)}"
    return f"{name}|{params!r}"


class ActionLoopWatchdog:
    """Tracks per-action fingerprints across steps; optional stop_reason for hard-stop mode."""

    def __init__(
        self,
        window_size: int = 24,
        max_identical_in_window: int = 6,
        max_consecutive_identical: int = 5,
        missing_index_window: int = 8,
    ) -> None:
        self._window_size = max(8, window_size)
        self._max_in_window = max(3, max_identical_in_window)
        self._max_consecutive = max(3, max_consecutive_identical)
        self._recent: deque[str] = deque(maxlen=self._window_size)
        self._consecutive = 0
        self._last_fp: str | None = None
        self.stop_reason: str | None = None
        # Steps in a row whose every action was in IDLE_ACTIONS.
        self.idle_streak = 0
        # Of the last missing_index_window steps, which had an action on an index not on the page.
        self._missing_hits: deque[bool] = deque(maxlen=max(1, missing_index_window))

    def record_model_output(self, model_output: Any) -> None:
        """Call from register_new_step_callback after each LLM step."""
        if self.stop_reason:
            return
        if model_output is None:
            return
        actions = getattr(model_output, "action", None)
        if not actions:
            return
        idle = all(_action_name(action) in IDLE_ACTIONS for action in actions)
        self.idle_streak = self.idle_streak + 1 if idle else 0
        for action in actions:
            fp = _fingerprint_action(action)
            self._record_fingerprint(fp)

    @property
    def missing_index_recent(self) -> int:
        """How many of the recent steps used an index not on the page."""
        return sum(self._missing_hits)

    @property
    def missing_index_hit_now(self) -> bool:
        """Whether the last recorded step used an index not on the page."""
        return bool(self._missing_hits) and self._missing_hits[-1]

    def record_results(self, results: Any) -> None:
        """Call with the previous step's ActionResults (browser-use's agent.state.last_result)."""
        if not results:
            return
        self._missing_hits.append(any(_hit_missing_index(result) for result in results))

    def _record_fingerprint(self, fp: str) -> None:
        self._recent.append(fp)
        if fp == self._last_fp:
            self._consecutive += 1
        else:
            self._last_fp = fp
            self._consecutive = 1

    def is_loop_pattern(self) -> bool:
        """True if current fingerprints show repetitive behaviour (no side effects)."""
        if len(self._recent) < 3:
            return False
        if self._consecutive >= self._max_consecutive:
            return True
        counts = Counter(self._recent)
        _top, cnt = counts.most_common(1)[0]
        return cnt >= self._max_in_window

    def should_stop_now(self) -> bool:
        """Return True once when thresholds exceeded; sets stop_reason (hard-stop mode)."""
        if self.stop_reason:
            return True
        if not self.is_loop_pattern():
            return False
        if self._consecutive >= self._max_consecutive:
            fp_short = (self._last_fp or "")[:120]
            self.stop_reason = (
                f"same action fingerprint repeated {self._consecutive} times in a row "
                f"(threshold {self._max_consecutive}); last={fp_short!r}"
            )
        else:
            counts = Counter(self._recent)
            top, cnt = counts.most_common(1)[0]
            self.stop_reason = (
                f"one action appeared {cnt} times in the last {len(self._recent)} actions "
                f"(threshold {self._max_in_window}); fp={top[:120]!r}..."
            )
        logger.warning("Loop watchdog (hard stop): %s", self.stop_reason)
        return True
