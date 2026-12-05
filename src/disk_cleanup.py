"""What the apply runs leave on the PC, deleted so the disk does not fill up (owner, 2026-12-05).

browser-use starts every browser in a new temporary profile (`browser-use-user-data-dir-*`, about
65 MB) and keeps its agent files in `browser_use_agent_*`, both in the system temp folder. Neither is
used again and neither is deleted when the browser closes: on 2026-12-05 the PC held about 1 GB of
them per day. They are deleted at the end of every apply run, once nothing has written to them for
half an hour. Screenshots are kept for a week (they are normally emptied after every run, once
they are packed into the encrypted debug bundle).

    python -m src.disk_cleanup <screenshot folder> ...      # the last step of apply.yml
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

BROWSER_TEMP_PREFIXES = ("browser-use-user-data-dir-", "browser_use_agent_")
# A browser that still runs keeps writing into its profile.
BROWSER_TEMP_IDLE = timedelta(minutes=30)
SCREENSHOT_KEEP_DAYS = 7


@dataclass(frozen=True)
class CleanupReport:
    browser_dirs: int
    screenshots: int
    megabytes: float


def _last_write(path: Path) -> float:
    """The newest modification time of `path` and what is directly inside it (a profile's top
    folder keeps its time while the browser writes into its subfolders)."""
    times = [path.stat().st_mtime]
    if path.is_dir():
        times += [child.stat().st_mtime for child in path.iterdir()]
    return max(times)


def _older_than(paths: Iterable[Path], cutoff: datetime) -> list[Path]:
    old = []
    for path in paths:
        try:
            if _last_write(path) < cutoff.timestamp():
                old.append(path)
        except OSError:  # deleted meanwhile, or not readable: leave it
            continue
    return old


def browser_temp_dirs(temp: Path, now: datetime, idle: timedelta = BROWSER_TEMP_IDLE) -> list[Path]:
    """browser-use's temporary profiles and agent folders in `temp` that nothing writes to anymore."""
    if not temp.is_dir():
        return []
    found = [p for p in temp.iterdir() if p.is_dir() and p.name.startswith(BROWSER_TEMP_PREFIXES)]
    return _older_than(found, now - idle)


def old_entries(folder: Path, now: datetime, days: int = SCREENSHOT_KEEP_DAYS) -> list[Path]:
    """Files and folders directly in `folder` not written to for `days`."""
    if not folder.is_dir():
        return []
    return _older_than(folder.iterdir(), now - timedelta(days=days))


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _remove(paths: list[Path]) -> tuple[int, int]:
    """Delete `paths`; how many went and how many bytes they held. One that cannot be deleted (a
    file still open) is skipped and logged."""
    removed = freed = 0
    for path in paths:
        try:
            size = _size(path)
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as exc:
            logger.warning("Could not delete %s: %s", path.name, exc.__class__.__name__)
            continue
        removed += 1
        freed += size
    return removed, freed


def clean(temp: Path, screenshot_folders: Iterable[Path], now: datetime) -> CleanupReport:
    """Delete the finished browser temp folders in `temp` and screenshots older than a week."""
    browsers, browser_bytes = _remove(browser_temp_dirs(temp, now))
    shots = [entry for folder in screenshot_folders for entry in old_entries(folder, now)]
    screenshots, shot_bytes = _remove(shots)
    return CleanupReport(browsers, screenshots, round((browser_bytes + shot_bytes) / 1_000_000, 1))


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("screenshot_folders", nargs="*", type=Path)
    args = parser.parse_args(argv)
    try:
        report = clean(Path(tempfile.gettempdir()), args.screenshot_folders, datetime.now(timezone.utc))
    except OSError as exc:
        logger.warning("Cleanup stopped: %s", exc.__class__.__name__)
        return 0
    logger.info("Deleted %d browser temp folders and %d old screenshot entries (%.1f MB)",
                report.browser_dirs, report.screenshots, report.megabytes)
    return 0  # cleaning never fails a run


if __name__ == "__main__":
    sys.exit(main())
