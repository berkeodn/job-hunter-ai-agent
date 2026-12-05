"""Client-side pacing so free-tier model quotas (requests and tokens per minute) are not exceeded.

Google counts per project and model in a rolling minute; this keeps a 60-second window of our
own calls per model and says how long to wait before the next one. It also stops a process from
using more than its share of the daily quota (the real daily count lives at Google: a daily 429
still ends the model's turn, and the caller moves to its fallback).

Thread-safe: parallel scoring threads book slots with reserve(), which counts each booking at
once, so two callers never squeeze into the same free slot.
"""

from __future__ import annotations

import bisect
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

WINDOW_S = 60.0
# Stay under the published numbers: other tools on the same project, clock skew, retries.
SAFETY_MARGIN = 0.9


@dataclass(frozen=True)
class ModelLimits:
    rpm: int
    tpm: int = 0  # input tokens per minute; 0 = no token limit
    rpd: int = 0  # requests per day; 0 = no daily limit

    @classmethod
    def from_mapping(cls, raw: dict[str, int]) -> ModelLimits:
        return cls(rpm=int(raw.get("rpm", 0)), tpm=int(raw.get("tpm", 0)), rpd=int(raw.get("rpd", 0)))


def limits_for(model: str, table: dict[str, dict[str, int]], default: dict[str, int]) -> ModelLimits:
    """Limits of `model` from the settings table, or the default for an unlisted model."""
    return ModelLimits.from_mapping(table.get(model) or default)


class RateLimiter:
    """Requests and tokens of one model in the last 60 seconds, plus this process's daily count."""

    def __init__(self, limits: ModelLimits, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._rpm = max(1, int(limits.rpm * SAFETY_MARGIN)) if limits.rpm else 0
        self._tpm = int(limits.tpm * SAFETY_MARGIN) if limits.tpm else 0
        self._rpd = int(limits.rpd * SAFETY_MARGIN) if limits.rpd else 0
        self._clock = clock
        # (send time, tokens), kept sorted; booked slots may lie in the future.
        self._window: list[tuple[float, int]] = []
        self._count = 0
        self._exhausted = False
        # Google asked us to wait ("Please retry in 54s"): no caller sends before this time.
        self._paused_until = 0.0
        self._lock = threading.RLock()

    def _expire(self, now: float) -> None:
        cut = bisect.bisect_right(self._window, (now - WINDOW_S, float("inf")))
        del self._window[:cut]

    def daily_share_used(self) -> bool:
        with self._lock:
            return self._exhausted or (bool(self._rpd) and self._count >= self._rpd)

    def mark_exhausted(self) -> None:
        """Google said the daily quota is gone: every user of this limiter stops for the run."""
        with self._lock:
            self._exhausted = True

    def pause(self, seconds: float) -> None:
        """Hold every caller for `seconds` (a per-minute 429 says how long); never shortens a pause."""
        with self._lock:
            self._paused_until = max(self._paused_until, self._clock() + max(0.0, seconds))

    def booked_tokens(self) -> int:
        """Input tokens booked in the current 60-second window."""
        with self._lock:
            self._expire(self._clock())
            return sum(t for _, t in self._window)

    def delay_for(self, tokens: int) -> float:
        """Seconds to wait so a request of `tokens` input tokens stays inside both per-minute limits."""
        with self._lock:
            now = self._clock()
            self._expire(now)
            waits = [0.0, self._paused_until - now]
            if self._rpm and len(self._window) >= self._rpm:
                oldest_to_leave = self._window[len(self._window) - self._rpm][0]
                waits.append(oldest_to_leave + WINDOW_S - now)
            if self._tpm:
                waits.append(self._token_wait(now, min(tokens, self._tpm)))
            return max(waits)

    def _token_wait(self, now: float, tokens: int) -> float:
        excess = sum(t for _, t in self._window) + tokens - self._tpm
        if excess <= 0:
            return 0.0
        freed = 0
        for stamp, used in self._window:
            freed += used
            if freed >= excess:
                return max(0.0, stamp + WINDOW_S - now)
        return WINDOW_S

    def _book(self, at: float, tokens: int) -> None:
        bisect.insort(self._window, (at, max(0, tokens)))
        self._count += 1

    def record(self, tokens: int) -> None:
        """Count a request that is being sent now."""
        with self._lock:
            self._book(self._clock(), tokens)

    def reserve(self, tokens: int) -> float:
        """Book the next free slot for a request of `tokens` and return the seconds to wait
        before sending it. The booking counts at once, so a parallel caller gets a later slot."""
        with self._lock:
            wait = self.delay_for(tokens)
            self._book(self._clock() + wait, tokens)
            return wait
