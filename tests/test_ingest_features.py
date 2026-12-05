"""ingest_features.json: the Desktop ingest tells the runner it understands Send / Cancel presses."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from src.applicant.ingest_features import (
    FEATURES_NAME,
    features_path,
    review_buttons_supported,
    write_features,
)


def test_features_path_follows_the_db() -> None:
    assert features_path("sqlite:///C:/x/jobs.db") == Path("C:/x/ingest_features.json")
    assert features_path("sqlite:////srv/data/jobs.db") == Path("/srv/data/ingest_features.json")
    assert features_path("postgresql://h/db") is None


def test_relative_db_path_is_read_from_the_working_folder(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert features_path("sqlite:///jobs.db") == tmp_path / FEATURES_NAME
    assert features_path("sqlite:///data/jobs.db") == tmp_path / "data" / FEATURES_NAME


@pytest.mark.parametrize("url", ["sqlite://", "sqlite:///", "sqlite:///:memory:", ""])
def test_no_file_means_no_features_path(url: str) -> None:
    assert features_path(url) is None


def test_old_ingest_means_no_review_buttons(tmp_path) -> None:
    assert not review_buttons_supported(tmp_path / "ingest_features.json")


def test_no_path_means_no_review_buttons() -> None:
    assert not review_buttons_supported(None)


def test_written_file_says_review_buttons(tmp_path) -> None:
    path = tmp_path / FEATURES_NAME
    write_features(path, "abc1234")

    assert json.loads(path.read_text(encoding="utf-8")) == {"review_buttons": True, "commit": "abc1234"}
    assert review_buttons_supported(path)


def test_writing_again_replaces_the_file(tmp_path) -> None:
    path = tmp_path / FEATURES_NAME
    write_features(path, "old")
    write_features(path, "")

    assert json.loads(path.read_text(encoding="utf-8"))["commit"] == ""
    assert [p.name for p in tmp_path.iterdir()] == [FEATURES_NAME]


@pytest.mark.parametrize("content", [
    "",
    "not json",
    "[true]",
    '{"review_buttons": false}',
    '{"review_buttons": "true"}',
    '{"commit": "abc"}',
])
def test_unreadable_or_negative_file_means_no_review_buttons(tmp_path, content: str) -> None:
    path = tmp_path / FEATURES_NAME
    path.write_text(content, encoding="utf-8")
    assert not review_buttons_supported(path)


def test_a_byte_order_mark_is_tolerated(tmp_path) -> None:
    # A copy saved by Windows PowerShell 5.1 (Set-Content -Encoding utf8) starts with a BOM.
    path = tmp_path / FEATURES_NAME
    path.write_text('{"review_buttons": true}', encoding="utf-8-sig")
    assert review_buttons_supported(path)


def test_a_folder_in_place_of_the_file_means_no_review_buttons(tmp_path) -> None:
    path = tmp_path / FEATURES_NAME
    path.mkdir()
    assert not review_buttons_supported(path)


def test_a_stale_file_means_the_ingest_is_not_running(tmp_path) -> None:
    path = tmp_path / FEATURES_NAME
    write_features(path, "abc1234")
    written = path.stat().st_mtime
    limit = timedelta(minutes=30)

    assert review_buttons_supported(path, max_age=limit, now=written + 29 * 60)
    assert not review_buttons_supported(path, max_age=limit, now=written + 31 * 60)
    assert review_buttons_supported(path, now=written + 10 * 24 * 3600)  # no limit: age not checked
