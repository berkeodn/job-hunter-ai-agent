from pathlib import Path

import pytest

from src.applicant.tailoring.cv_data import CvDataError, cv_text, load_cv

FIXTURE = Path(__file__).parent / "fixtures" / "tailoring" / "cv.yaml"


def test_load_cv_reads_every_section() -> None:
    doc = load_cv(FIXTURE)
    assert doc.header.name == "Test Person" and len(doc.header.contacts) == 3
    assert [e.company for e in doc.experience] == ["Acme Analytics", "Beta Bank"]
    assert [r.title for r in doc.experience[1].roles] == ["Data Scientist", "Intern"]
    assert doc.bullet_ids()[:2] == ["acme-etl", "acme-llm"] and len(doc.bullet_ids()) == 7
    assert [p.id for p in doc.projects] == ["proj-bot", "proj-maps", "proj-cve"]
    assert doc.education[0].dates.startswith("September 2015") and doc.certifications and doc.languages


def test_cv_text_holds_every_fact() -> None:
    text = cv_text(load_cv(FIXTURE))
    for fact in ("Acme Analytics", "2M rows", "Apache Airflow", "PostGIS", "Bachelor of Science", "Testish"):
        assert fact in text


def test_cv_model_is_frozen() -> None:
    doc = load_cv(FIXTURE)
    with pytest.raises(Exception):
        doc.summary = "changed"  # type: ignore[misc]


def test_duplicate_bullet_id_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "cv.yaml"
    path.write_text(FIXTURE.read_text(encoding="utf-8").replace("id: acme-dbt", "id: acme-etl"), encoding="utf-8")
    with pytest.raises(CvDataError, match="acme-etl"):
        load_cv(path)


@pytest.mark.parametrize("content", ["", "header: [", "summary: only a summary\n"])
def test_bad_files_are_refused(tmp_path: Path, content: str) -> None:
    path = tmp_path / "cv.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CvDataError):
        load_cv(path)


def test_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CvDataError, match="not found"):
        load_cv(tmp_path / "nope.yaml")


def test_real_cv_loads_when_present() -> None:
    real = Path("private/cv.yaml")
    if not real.is_file():
        pytest.skip("private/cv.yaml is not decrypted here")
    assert len(load_cv(real).bullet_ids()) >= 10
