"""One apply run per machine at a time.

The scheduled task (every few minutes) and a run started by hand share one jobs.db, and the
runner marks a job only after its application is over: two runs at once would apply to the
same job twice. An OS file lock goes away with the process, even one that crashed, so no stale
lock is ever left behind.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parents[2] / "logs" / "apply-runner.lock"


def _try_lock(fd: int) -> bool:
    """Lock the file without waiting; False when another open file holds it."""
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


@contextmanager
def single_run(path: Path = LOCK_PATH) -> Iterator[bool]:
    """Yield True while this run holds the lock, False if another run holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        yield _try_lock(fd)
    finally:
        os.close(fd)  # closing the file releases the lock
