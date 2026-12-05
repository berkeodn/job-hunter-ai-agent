"""The encrypted debug bundle: only the owner's key opens it, and the folder it comes from stays small."""

import io
import os
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from src.debug_bundle import empty, keep_step_screenshots, pack, unpack
from src.private_files import PrivateFilesError

KEY = Fernet.generate_key().decode()


def _write(path: Path, data: bytes = b"x", age_h: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if age_h:
        old = time.time() - age_h * 3600
        os.utime(path, (old, old))
    return path


def test_a_bundle_opens_with_the_key_and_keeps_the_folders(tmp_path: Path) -> None:
    src = tmp_path / "screenshots"
    _write(src / "agent_conversation.json" / "conversation_a_1.txt", b"step one")
    _write(src / "steps" / "run_step_001.png", b"\x89PNG")
    bundle = tmp_path / "debug-bundle.enc"
    assert pack(src, bundle, KEY) == 2
    assert b"step one" not in bundle.read_bytes()                     # encrypted, not just packed
    out = tmp_path / "out"
    names = unpack(bundle, out, KEY)
    assert sorted(names) == ["agent_conversation.json/conversation_a_1.txt", "steps/run_step_001.png"]
    assert (out / "agent_conversation.json" / "conversation_a_1.txt").read_bytes() == b"step one"


def test_old_files_and_session_files_stay_out(tmp_path: Path) -> None:
    src = tmp_path / "screenshots"
    _write(src / "new.png")
    _write(src / "old.png", age_h=30)
    _write(src / "linkedin_session.json")
    bundle = tmp_path / "b.enc"
    assert pack(src, bundle, KEY) == 1
    assert unpack(bundle, tmp_path / "out", KEY) == ["new.png"]


def test_the_newest_files_are_kept_when_the_folder_is_too_big(tmp_path: Path) -> None:
    src = tmp_path / "screenshots"
    _write(src / "older.png", b"a" * 600, age_h=2)
    _write(src / "newer.png", b"b" * 600, age_h=1)
    bundle = tmp_path / "b.enc"
    assert pack(src, bundle, KEY, max_bytes=1000) == 1
    assert unpack(bundle, tmp_path / "out", KEY) == ["newer.png"]


def test_nothing_to_pack_writes_no_bundle_and_drops_a_stale_one(tmp_path: Path) -> None:
    bundle = _write(tmp_path / "b.enc", b"last run's")
    assert pack(tmp_path / "missing", bundle, KEY) == 0
    assert not bundle.exists()


def test_a_wrong_key_is_a_clear_error(tmp_path: Path) -> None:
    src = tmp_path / "s"
    _write(src / "a.txt")
    pack(src, tmp_path / "b.enc", KEY)
    with pytest.raises(PrivateFilesError, match="key"):
        unpack(tmp_path / "b.enc", tmp_path / "out", Fernet.generate_key().decode())


def test_unpack_writes_nothing_outside_its_folder(tmp_path: Path) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        info = tarfile.TarInfo("../evil.txt")
        info.size = 4
        tar.addfile(info, io.BytesIO(b"evil"))
    bundle = tmp_path / "b.enc"
    bundle.write_bytes(Fernet(KEY.encode()).encrypt(raw.getvalue()))
    with pytest.raises(PrivateFilesError):
        unpack(bundle, tmp_path / "out", KEY)
    assert not (tmp_path / "evil.txt").exists()


def test_empty_clears_the_folder_but_keeps_it(tmp_path: Path) -> None:
    src = tmp_path / "screenshots"
    _write(src / "a.png")
    _write(src / "agent_conversation.json" / "c.txt")
    assert empty(src) == 2
    assert src.is_dir() and not any(src.iterdir())
    assert empty(tmp_path / "missing") == 0


def test_step_screenshots_are_copied_from_the_agents_history(tmp_path: Path) -> None:
    shot = _write(tmp_path / "tmp" / "step_3.png", b"\x89PNG")
    history = SimpleNamespace(screenshot_paths=lambda: [None, str(shot), str(tmp_path / "gone.png")])
    agent = SimpleNamespace(history=history)
    assert keep_step_screenshots(agent, tmp_path / "steps", "20261204-1530") == 1
    assert (tmp_path / "steps" / "20261204-1530_step_002.png").read_bytes() == b"\x89PNG"


def test_step_screenshots_never_raise() -> None:
    assert keep_step_screenshots(None, Path("unused"), "x") == 0
    assert keep_step_screenshots(SimpleNamespace(history=None), Path("unused"), "x") == 0


def test_the_apply_workflow_packs_uploads_for_a_week_and_empties_the_folder() -> None:
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/apply.yml").read_text(encoding="utf-8")
    assert "python -m src.debug_bundle pack screenshots debug-bundle.enc" in text
    assert "name: debug-bundle" in text and "retention-days: 7" in text
    assert "python -m src.debug_bundle empty screenshots" in text
    assert text.count("PRIVATE_FILES_KEY: ${{ secrets.PRIVATE_FILES_KEY }}") >= 2


def test_the_agent_keeps_its_step_screenshots_for_the_bundle() -> None:
    src = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text("utf-8")
    assert "keep_step_screenshots(agent, SCREENSHOT_DIR / \"steps\"" in src


def test_the_jobicy_agent_keeps_its_conversation_and_screenshots_for_the_bundle() -> None:
    src = (Path(__file__).resolve().parents[1] / "src/applicant/jobicy_agent.py").read_text("utf-8")
    assert 'save_conversation_path=str(SCREENSHOT_DIR / "jobicy_conversation")' in src
    assert 'keep_step_screenshots(agent, SCREENSHOT_DIR / "steps"' in src
