"""Personal files kept encrypted in the (public) repo.

`private/profile.private.yaml` (address, date of birth, salary, ...) and `private/cv.pdf`
are gitignored. Only their encrypted copies (`*.enc`) are committed. The key lives in
`.env` locally and in the `PRIVATE_FILES_KEY` GitHub secret for workflows.

    python -m src.private_files encrypt     # after editing the plaintext files
    python -m src.private_files decrypt     # in CI, before applying
    python -m src.private_files new-key     # once, to create a key
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Iterable
from pathlib import Path

import yaml
from cryptography.fernet import Fernet, InvalidToken

from src.actions_log import mask_lines
from src.date_of_birth import date_of_birth_formats

logger = logging.getLogger(__name__)

PRIVATE_DIR = Path(__file__).resolve().parents[1] / "private"
PROFILE_PRIVATE_NAME = "profile.private.yaml"
CV_NAME = "cv.pdf"
PRIVATE_FILES = (PROFILE_PRIVATE_NAME, CV_NAME)
# Decrypted when their .enc is committed, skipped otherwise: the CV as data for tailoring
# (src/applicant/tailoring), which falls back to cv.pdf without it, and an optional sample of the
# owner's own writing that sets the cover letter's tone.
CV_DATA_NAME = "cv.yaml"
VOICE_NAME = "voice.txt"
OPTIONAL_PRIVATE_FILES = (CV_DATA_NAME, VOICE_NAME)
KEY_ENV = "PRIVATE_FILES_KEY"
ENC_SUFFIX = ".enc"

# Values hidden from GitHub Actions logs (src/actions_log.py): the private details, and who the owner
# is (name, employer, city, profile links), so the public logs never tie the owner to a job hunt.
_SENSITIVE_PERSONAL_KEYS = ("address_line", "postal_code", "district", "date_of_birth",
                            # Diversity answers in words (the agent's notes repeat them); Yes/No ones are not
                            # hidden: every Yes and No in the logs would go.
                            "sexual_orientation", "ethnicity", "religion")
_IDENTITY_PERSONAL_KEYS = ("first_name", "last_name", "city", "location", "current_company", "email", "phone",
                           "university", "linkedin_url", "github_url", "portfolio_url", "website")
_SENSITIVE_TOP_LEVEL_KEYS = ("salary_expectation", "salary_expectation_international")
# Mappings whose every value is hidden (salary per region).
_SENSITIVE_MAPPING_KEYS = ("salary_by_region",)


class PrivateFilesError(Exception):
    """Encrypting or decrypting the personal files failed."""


def _fernet(key: str) -> Fernet:
    if not key:
        raise PrivateFilesError(f"{KEY_ENV} is not set; cannot read the personal files")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise PrivateFilesError(f"{KEY_ENV} is not a valid Fernet key") from exc


def encrypt_files(key: str, directory: Path, names: Iterable[str]) -> list[Path]:
    """Write `<name>.enc` next to each plaintext file and return the written paths."""
    fernet = _fernet(key)
    written: list[Path] = []
    for name in names:
        src = directory / name
        if not src.is_file():
            raise PrivateFilesError(f"missing plaintext file: {src}")
        dst = directory / f"{name}{ENC_SUFFIX}"
        dst.write_bytes(fernet.encrypt(src.read_bytes()))
        written.append(dst)
    return written


def decrypt_files(key: str, directory: Path, names: Iterable[str]) -> list[Path]:
    """Recreate each plaintext file from `<name>.enc` and return the written paths."""
    fernet = _fernet(key)
    written: list[Path] = []
    for name in names:
        src = directory / f"{name}{ENC_SUFFIX}"
        if not src.is_file():
            raise PrivateFilesError(f"missing encrypted file: {src}")
        try:
            plain = fernet.decrypt(src.read_bytes())
        except InvalidToken as exc:
            raise PrivateFilesError(f"cannot decrypt {src.name}: wrong key or corrupted file") from exc
        dst = directory / name
        dst.write_bytes(plain)
        written.append(dst)
    return written


def encrypt_optional_files(key: str, directory: Path) -> list[Path]:
    """Encrypt each optional private file that exists in plaintext."""
    present = [name for name in OPTIONAL_PRIVATE_FILES if (directory / name).is_file()]
    return encrypt_files(key, directory, present)


def decrypt_optional_files(key: str, directory: Path) -> list[Path]:
    """Decrypt each optional private file whose .enc exists."""
    present = [name for name in OPTIONAL_PRIVATE_FILES if (directory / f"{name}{ENC_SUFFIX}").is_file()]
    return decrypt_files(key, directory, present)


def actions_mask_lines(profile_private: dict) -> list[str]:
    """GitHub Actions `::add-mask::` commands for the sensitive profile values."""
    personal = profile_private.get("personal") or {}
    values = [personal.get(k) for k in _SENSITIVE_PERSONAL_KEYS]
    full_name = " ".join(str(personal.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
    values += [full_name] + [personal.get(k) for k in _IDENTITY_PERSONAL_KEYS]
    # The browser agent can type the date in other formats; each one is hidden too.
    values += list(date_of_birth_formats(str(personal.get("date_of_birth") or "")).values())
    values += [profile_private.get(k) for k in _SENSITIVE_TOP_LEVEL_KEYS]
    for key in _SENSITIVE_MAPPING_KEYS:
        values += list((profile_private.get(key) or {}).values())
    return mask_lines(values)


def _emit_actions_masks(directory: Path) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    path = directory / PROFILE_PRIVATE_NAME
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for line in actions_mask_lines(data):
        print(line, flush=True)


def _key_from_env() -> str:
    key = os.environ.get(KEY_ENV, "")
    if key:
        return key
    from config import settings  # .env fallback for local runs

    return settings.private_files_key


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("encrypt", "decrypt", "new-key"))
    args = parser.parse_args(argv)

    if args.command == "new-key":
        print(Fernet.generate_key().decode())
        return 0
    try:
        key = _key_from_env()
        if args.command == "encrypt":
            paths = encrypt_files(key, PRIVATE_DIR, PRIVATE_FILES) + encrypt_optional_files(key, PRIVATE_DIR)
        else:
            paths = decrypt_files(key, PRIVATE_DIR, PRIVATE_FILES) + decrypt_optional_files(key, PRIVATE_DIR)
            _emit_actions_masks(PRIVATE_DIR)
    except PrivateFilesError as exc:
        logger.error("%s", exc)
        return 1
    logger.info("%sed: %s", args.command, ", ".join(p.name for p in paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
