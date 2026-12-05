"""Encrypted debug bundle: an apply run's screenshots and agent conversation, readable by the owner only.

The repository is public, so its run logs and artifacts are open to every signed-in GitHub user. These
files show forms with the applicant's details and the cover letter, so they leave the runner only
encrypted with PRIVATE_FILES_KEY. After a run that applied, the workflow packs the last day's files in
`screenshots/` into debug-bundle.enc (an artifact kept 7 days) and empties the folder: the checkout keeps
untracked files (clean: false), so the folder used to grow run after run.

    python -m src.debug_bundle pack screenshots debug-bundle.enc     # workflow
    python -m src.debug_bundle empty screenshots                      # workflow, after the upload
    python -m src.debug_bundle unpack debug-bundle.enc <folder>       # owner, key from .env
"""

from __future__ import annotations

import argparse
import io
import logging
import shutil
import sys
import tarfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from cryptography.fernet import InvalidToken

from src.private_files import KEY_ENV, PrivateFilesError, _fernet, _key_from_env

logger = logging.getLogger(__name__)

MAX_AGE_H = 24
MAX_BYTES = 200 * 1024 * 1024
# Never packed, even encrypted: a saved login is worth more than any debugging.
_LEFT_OUT = ("*session*.json", "*.enc")


def _files(folder: Path, max_age_h: float, max_bytes: int) -> list[Path]:
    """Files under `folder` changed in the last `max_age_h` hours, newest first, up to `max_bytes` in all."""
    if not folder.is_dir():
        return []
    since = time.time() - max_age_h * 3600
    candidates = [p for p in folder.rglob("*") if p.is_file() and p.stat().st_mtime >= since
                  and not any(p.match(pattern) for pattern in _LEFT_OUT)]
    kept, total = [], 0
    for path in sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True):
        size = path.stat().st_size
        if total + size <= max_bytes:
            kept.append(path)
            total += size
    return kept


def pack(folder: Path, bundle: Path, key: str, max_age_h: float = MAX_AGE_H, max_bytes: int = MAX_BYTES) -> int:
    """Write the encrypted bundle of `folder`'s recent files; how many went in (0: no bundle written)."""
    fernet = _fernet(key)
    bundle.unlink(missing_ok=True)          # a bundle left from an earlier run must not be uploaded again
    files = _files(folder, max_age_h, max_bytes)
    if not files:
        return 0
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for path in files:
            tar.add(path, arcname=path.relative_to(folder).as_posix(), recursive=False)
    bundle.write_bytes(fernet.encrypt(raw.getvalue()))
    return len(files)


def _safe_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = tar.getmembers()
    for member in members:
        parts = PurePosixPath(member.name).parts
        if not member.isfile() or member.name.startswith("/") or ".." in parts:
            raise PrivateFilesError(f"bundle entry {member.name!r} would land outside the folder")
    return members


def unpack(bundle: Path, out: Path, key: str) -> list[str]:
    """Decrypt and extract `bundle` into `out`; the names extracted."""
    try:
        raw = _fernet(key).decrypt(bundle.read_bytes())
    except InvalidToken as exc:
        raise PrivateFilesError(f"{bundle.name} does not open with this {KEY_ENV} key") from exc
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        members = _safe_members(tar)
        out.mkdir(parents=True, exist_ok=True)
        tar.extractall(out, members=members, filter="data")
    return [m.name for m in members]


def empty(folder: Path) -> int:
    """Remove everything inside `folder`; how many entries were removed."""
    if not folder.is_dir():
        return 0
    entries = list(folder.iterdir())
    for entry in entries:
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
    return len(entries)


def keep_step_screenshots(agent: Any, folder: Path, stamp: str) -> int:
    """Copy the agent's step screenshots (kept in a temp folder) into `folder`; never raises."""
    try:
        history = getattr(agent, "history", None)
        paths = history.screenshot_paths() if history is not None else []
        copied = 0
        for step, path in enumerate(paths, start=1):
            if path and Path(path).is_file():
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, folder / f"{stamp}_step_{step:03d}.png")
                copied += 1
        return copied
    except Exception as exc:  # debugging aid only: a failure here must not touch the application's result
        logger.warning("Step screenshots not kept: %s", exc)
        return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("pack", "unpack", "empty"))
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "empty":
            logger.info("Removed %d entries from %s", empty(args.paths[0]), args.paths[0])
        elif args.command == "pack":
            logger.info("Packed %d files into %s", pack(args.paths[0], args.paths[1], _key_from_env()), args.paths[1])
        else:
            names = unpack(args.paths[0], args.paths[1], _key_from_env())
            logger.info("Extracted %d files into %s", len(names), args.paths[1])
    except (PrivateFilesError, OSError, IndexError) as exc:
        logger.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
