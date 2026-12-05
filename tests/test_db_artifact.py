"""The jobs database leaves a runner only encrypted: the repository is public, so its artifacts are
open to every signed-in GitHub user, and the database shows which jobs the owner applied to."""

from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from src.db_artifact import open_artifact, seal
from src.private_files import PrivateFilesError

KEY = Fernet.generate_key().decode()
ROOT = Path(__file__).resolve().parents[1]


def test_a_sealed_database_opens_with_the_key(tmp_path: Path) -> None:
    db = tmp_path / "jobs.db"
    db.write_bytes(b"SQLite format 3\x00 applied to Northwind")
    seal(db, tmp_path / "out" / "jobs.db.enc", KEY)
    sealed = (tmp_path / "out" / "jobs.db.enc").read_bytes()
    assert b"Northwind" not in sealed and b"SQLite" not in sealed
    assert open_artifact(tmp_path / "out", tmp_path / "restored.db", KEY) == "encrypted"
    assert (tmp_path / "restored.db").read_bytes() == db.read_bytes()


def test_an_older_plain_artifact_is_still_taken(tmp_path: Path) -> None:
    # The first run after the switch downloads the last artifact uploaded before it.
    (tmp_path / "dl").mkdir()
    (tmp_path / "dl" / "jobs.db").write_bytes(b"SQLite format 3\x00 old")
    assert open_artifact(tmp_path / "dl", tmp_path / "jobs.db.scrape-artifact", KEY) == "plain"
    assert (tmp_path / "jobs.db.scrape-artifact").read_bytes() == b"SQLite format 3\x00 old"


def test_a_plain_artifact_already_in_place_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "jobs.db").write_bytes(b"SQLite format 3\x00 here")
    assert open_artifact(tmp_path, tmp_path / "jobs.db", KEY) == "plain"
    assert (tmp_path / "jobs.db").read_bytes() == b"SQLite format 3\x00 here"


def test_no_artifact_means_a_fresh_database(tmp_path: Path) -> None:
    # A fork's first run: nothing to download, the pipeline creates an empty database.
    assert open_artifact(tmp_path / "missing", tmp_path / "jobs.db", KEY) == "none"
    assert not (tmp_path / "jobs.db").exists()


def test_the_wrong_key_is_a_clear_error(tmp_path: Path) -> None:
    db = tmp_path / "jobs.db"
    db.write_bytes(b"x")
    seal(db, tmp_path / "jobs.db.enc", KEY)
    with pytest.raises(PrivateFilesError, match="key"):
        open_artifact(tmp_path, tmp_path / "restored.db", Fernet.generate_key().decode())


def test_the_apply_workflow_uploads_only_the_sealed_database() -> None:
    text = (ROOT / ".github/workflows/apply.yml").read_text(encoding="utf-8")
    assert "python -m src.db_artifact seal" in text
    upload = text[text.index("name: Upload DB artifact"):]
    assert "path: jobs.db.enc" in upload and "jobs.db\n" not in upload.split("retention-days")[0]


def test_the_windows_download_opens_sealed_and_plain_artifacts() -> None:
    text = (ROOT / "scripts/download_scrape_artifact_jobs_db.ps1").read_text(encoding="utf-8")
    assert "-m src.db_artifact open" in text


def test_a_failed_download_still_runs_the_telegram_ingest() -> None:
    # Presses on Telegram are handled even while no scrape DB can be downloaded (GitHub down, a
    # repository with no scrape run yet): the merge is skipped, the ingest still runs.
    text = (ROOT / "scripts/sync_local_jobs_db_from_scrape_artifact.ps1").read_text(encoding="utf-8")
    assert 'throw "download_scrape_artifact_jobs_db.ps1 exit' not in text
    download = text.index("download_scrape_artifact_jobs_db.ps1")
    assert text.index("$downloadFailed", download) < text.index("if ($RunTelegramIngest)")


def test_the_scrape_workflow_opens_and_uploads_only_the_sealed_database() -> None:
    text = (ROOT / ".github/workflows/scrape.yml").read_text(encoding="utf-8")
    assert "python -m src.db_artifact open . jobs.db" in text
    assert "python -m src.db_artifact seal jobs.db jobs.db.enc" in text
    upload = text[text.index("name: Upload DB artifact"):]
    assert "path: jobs.db.enc" in upload and "path: jobs.db\n" not in upload
    assert text.count("PRIVATE_FILES_KEY: ${{ secrets.PRIVATE_FILES_KEY }}") >= 2


def test_a_scrape_run_can_start_from_another_runs_database() -> None:
    # A new repository has no scrape artifact yet: its first run takes the database an apply run sealed.
    text = (ROOT / ".github/workflows/scrape.yml").read_text(encoding="utf-8")
    assert "db_run_id:" in text and "run_id: ${{ github.event.inputs.db_run_id }}" in text


def test_the_apply_fallback_download_opens_a_sealed_database() -> None:
    text = (ROOT / ".github/workflows/apply.yml").read_text(encoding="utf-8")
    sync = text[text.index("name: Sync downloaded artifact"):text.index("name: Restore apply statuses")]
    assert "python -m src.db_artifact open ." in sync and "PRIVATE_FILES_KEY" in sync
