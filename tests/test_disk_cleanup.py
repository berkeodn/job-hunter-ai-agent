"""What the apply runs leave on the PC is deleted, so the disk does not fill up (owner, 2026-12-05).

browser-use starts each browser in a new temporary profile (about 65 MB) and never deletes it:
on 2026-12-05 the PC's temp folder held about 1 GB of them per day."""

import os
import time
from datetime import datetime, timezone
from pathlib import Path

from src.disk_cleanup import browser_temp_dirs, clean, old_entries

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(timezone.utc)


def _make(path: Path, age_h: float, child: str = "Default") -> Path:
    (path / child).mkdir(parents=True)
    (path / child / "data").write_bytes(b"x" * 1000)
    stamp = time.time() - age_h * 3600
    for p in (path / child / "data", path / child, path):
        os.utime(p, (stamp, stamp))
    return path


def test_finished_browser_profiles_go_and_other_folders_stay(tmp_path: Path) -> None:
    done = _make(tmp_path / "browser-use-user-data-dir-abc123", age_h=5)
    agent = _make(tmp_path / "browser_use_agent_0f1e2d", age_h=5, child="browseruse_agent_data")
    running = _make(tmp_path / "browser-use-user-data-dir-new", age_h=0)
    other = _make(tmp_path / "vscode-stable-user-x64", age_h=50)
    assert sorted(browser_temp_dirs(tmp_path, NOW)) == sorted([done, agent])
    assert running.exists() and other.exists()


def test_a_profile_still_written_to_is_kept(tmp_path: Path) -> None:
    profile = _make(tmp_path / "browser-use-user-data-dir-busy", age_h=5)
    os.utime(profile / "Default", None)            # the browser just wrote into it
    assert browser_temp_dirs(tmp_path, NOW) == []


def test_screenshots_older_than_a_week_go(tmp_path: Path) -> None:
    shots = tmp_path / "screenshots"
    old = _make(shots / "agent_conversation.json", age_h=8 * 24, child="run")
    new = _make(shots / "steps", age_h=24, child="run")
    assert old_entries(shots, NOW, days=7) == [old]
    assert new.exists()


def test_clean_deletes_and_counts(tmp_path: Path) -> None:
    temp = tmp_path / "temp"
    _make(temp / "browser-use-user-data-dir-a", age_h=5)
    _make(temp / "browser_use_agent_b", age_h=5)
    shots = tmp_path / "screenshots"
    _make(shots / "old", age_h=10 * 24)
    report = clean(temp, [shots, tmp_path / "missing"], NOW)
    assert report.browser_dirs == 2 and report.screenshots == 1 and report.megabytes >= 0
    assert not any(temp.iterdir()) and not any(shots.iterdir())


def test_nothing_to_clean_is_not_an_error(tmp_path: Path) -> None:
    report = clean(tmp_path / "no-temp", [tmp_path / "no-shots"], NOW)
    assert (report.browser_dirs, report.screenshots) == (0, 0)


def test_every_apply_run_cleans_up_at_the_end() -> None:
    text = (ROOT / ".github/workflows/apply.yml").read_text(encoding="utf-8")
    step = text[text.index("name: Clean up temporary files"):]
    assert "if: always()" in step.split("run:")[0]
    assert "python -m src.disk_cleanup screenshots" in step
