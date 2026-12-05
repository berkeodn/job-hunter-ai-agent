"""Spacing between requests to one site, shared by worker threads.

LinkedIn limits by IP: every thread that reads job pages books its slot here, so together
they keep the 2-5 s gap a single reader would, and a 429 pushes everyone back.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable


class Pacer:
    def __init__(
        self,
        min_gap_s: float,
        max_gap_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._gap = (min_gap_s, max_gap_s)
        self._clock = clock
        self._sleep = sleep
        self._rand = rand
        self._next_at = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        """Block until this caller's slot; the next caller's slot is one random gap later."""
        with self._lock:
            now = self._clock()
            at = max(now, self._next_at)
            self._next_at = at + self._rand(*self._gap)
        if at > now:
            self._sleep(at - now)

    def hold(self, seconds: float) -> None:
        """Nobody sends for `seconds` from now (the site said 429); never brings a slot forward."""
        with self._lock:
            self._next_at = max(self._next_at, self._clock() + seconds)
