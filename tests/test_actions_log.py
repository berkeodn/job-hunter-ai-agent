import io
from types import SimpleNamespace

from src import actions_log


def test_mask_lines_escape_workflow_command_characters() -> None:
    lines = actions_log.mask_lines(["100% remote", "a\nb"])
    assert "::add-mask::100%25 remote" in lines
    assert "::add-mask::a%0Ab" in lines


def test_mask_lines_skip_blank_short_and_repeated_values() -> None:
    assert actions_log.mask_lines(["", None, "  ", "AI", "Acme", " Acme "]) == ["::add-mask::Acme"]


def test_mask_lines_add_the_ascii_spelling() -> None:
    lines = actions_log.mask_lines(["Berke Öden", "Işıklı"])
    assert lines == ["::add-mask::Berke Öden", "::add-mask::Berke Oden", "::add-mask::Işıklı", "::add-mask::Isikli"]


def test_emit_masks_writes_only_inside_github_actions(monkeypatch) -> None:
    out = io.StringIO()
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert actions_log.emit_masks(["Northwind"], out) == 0 and out.getvalue() == ""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert actions_log.emit_masks(["Northwind", "Northwind"], out) == 1
    assert out.getvalue() == "::add-mask::Northwind\n"


def test_the_log_shows_which_job_is_being_applied_to() -> None:
    # Owner, 2026-12-05: the title, company and links stay readable in the run's log.
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("src/applicant/runner.py").read_text(encoding="utf-8")
    assert "job_values" not in src and not hasattr(actions_log, "job_values")


def test_name_spellings_add_turkish_letters_for_their_ascii_look_alikes() -> None:
    spellings = set(actions_log.name_spellings("Uzun Ozen"))
    assert {"Uzun Ozen", "Üzün Özen", "Uzun Özen", "UZUN ÖZEN"} <= spellings
    assert set(actions_log.name_spellings("Özen")) >= {"Ozen", "Özen", "OZEN", "ÖZEN"}


def test_name_spellings_do_not_explode_for_long_names() -> None:
    assert set(actions_log.name_spellings("Cocuksusgusi")) == {"Cocuksusgusi", "COCUKSUSGUSI"}
    assert actions_log.name_spellings("  ") == []


def test_owner_values_hide_the_phone_and_the_name_as_sites_show_it() -> None:
    owner = SimpleNamespace(phone="05550001122", first_name="Test", last_name="Ozen", full_name="Test Ozen")
    values = actions_log.owner_values(owner)
    for expected in ("5550001122", "+90 555 000 11 22", "Özen", "Test Özen", "TEST OZEN"):
        assert expected in values, expected


def test_runner_masks_the_owner_before_it_logs_anything_about_the_run() -> None:
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src/applicant/runner.py").read_text(encoding="utf-8")
    assert src.index("emit_masks(owner_values(profile))") < src.index("pending_jobs = prepare_pending_apply_jobs(")
