"""The jobs database as a workflow artifact, encrypted with PRIVATE_FILES_KEY.

The repository is public, so its artifacts can be downloaded by every signed-in GitHub user, and the
database shows which jobs the owner looked at, how they scored and where they applied. It leaves a
runner only as jobs.db.enc; the runner and the owner's machines open it with the same key.

    python -m src.db_artifact seal jobs.db jobs.db.enc            # before the upload
    python -m src.db_artifact open <download folder> jobs.db      # after the download

`open` also takes a plain jobs.db (an artifact uploaded before encryption), and finding neither is not
an error: a fork's first run has no artifact, and the pipeline then creates an empty database.
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from pathlib import Path

from cryptography.fernet import InvalidToken

from src.private_files import KEY_ENV, PrivateFilesError, _fernet, _key_from_env

logger = logging.getLogger(__name__)

SEALED = "jobs.db.enc"
PLAIN = "jobs.db"


def seal(db: Path, out: Path, key: str) -> None:
    """Write `db` encrypted to `out`."""
    fernet = _fernet(key)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(fernet.encrypt(db.read_bytes()))


def open_artifact(folder: Path, out: Path, key: str) -> str:
    """The database from a downloaded artifact folder into `out`: "encrypted", "plain" (an older
    artifact), or "none" when the folder holds neither."""
    sealed, plain = folder / SEALED, folder / PLAIN
    if sealed.is_file():
        try:
            data = _fernet(key).decrypt(sealed.read_bytes())
        except InvalidToken as exc:
            raise PrivateFilesError(f"{SEALED} does not open with this {KEY_ENV} key") from exc
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return "encrypted"
    if plain.is_file():
        if plain.resolve() != out.resolve():
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(plain, out)
        return "plain"
    return "none"


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("seal", "open"))
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "seal":
            seal(args.source, args.target, _key_from_env())
            logger.info("Sealed %s into %s", args.source, args.target)
        else:
            found = open_artifact(args.source, args.target, _key_from_env())
            logger.info("Artifact database: %s", found)
    except (PrivateFilesError, OSError) as exc:
        logger.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
