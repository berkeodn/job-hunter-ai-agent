from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from src.private_files import (
    PrivateFilesError,
    actions_mask_lines,
    decrypt_files,
    encrypt_files,
)


@pytest.fixture
def key() -> str:
    return Fernet.generate_key().decode()


def _write(directory: Path, name: str, data: bytes) -> Path:
    path = directory / name
    path.write_bytes(data)
    return path


def test_encrypt_then_decrypt_round_trip(tmp_path: Path, key: str) -> None:
    _write(tmp_path, "profile.private.yaml", b"personal:\n  city: X\n")
    _write(tmp_path, "cv.pdf", b"%PDF-1.7 fake")

    written = encrypt_files(key, tmp_path, ("profile.private.yaml", "cv.pdf"))
    assert sorted(p.name for p in written) == ["cv.pdf.enc", "profile.private.yaml.enc"]

    (tmp_path / "profile.private.yaml").unlink()
    (tmp_path / "cv.pdf").unlink()
    decrypt_files(key, tmp_path, ("profile.private.yaml", "cv.pdf"))

    assert (tmp_path / "cv.pdf").read_bytes() == b"%PDF-1.7 fake"
    assert (tmp_path / "profile.private.yaml").read_bytes() == b"personal:\n  city: X\n"


def test_encrypted_file_does_not_contain_plaintext(tmp_path: Path, key: str) -> None:
    _write(tmp_path, "cv.pdf", b"secret phone 555")
    encrypt_files(key, tmp_path, ("cv.pdf",))
    assert b"555" not in (tmp_path / "cv.pdf.enc").read_bytes()


def test_decrypt_with_wrong_key_fails_clearly(tmp_path: Path, key: str) -> None:
    _write(tmp_path, "cv.pdf", b"data")
    encrypt_files(key, tmp_path, ("cv.pdf",))
    other = Fernet.generate_key().decode()
    with pytest.raises(PrivateFilesError, match="wrong key"):
        decrypt_files(other, tmp_path, ("cv.pdf",))


def test_missing_key_fails_clearly(tmp_path: Path) -> None:
    with pytest.raises(PrivateFilesError, match="PRIVATE_FILES_KEY"):
        decrypt_files("", tmp_path, ("cv.pdf",))


def test_missing_encrypted_file_fails_clearly(tmp_path: Path, key: str) -> None:
    with pytest.raises(PrivateFilesError, match="cv.pdf.enc"):
        decrypt_files(key, tmp_path, ("cv.pdf",))


def test_mask_lines_cover_sensitive_values() -> None:
    data = {
        "personal": {
            "address_line": "Some Street 12",
            "postal_code": "06000",
            "date_of_birth": "01/01/1990",
        },
        "salary_expectation": "100 TL net/month",
    }
    lines = actions_mask_lines(data)
    assert "::add-mask::Some Street 12" in lines
    assert "::add-mask::06000" in lines
    assert "::add-mask::01/01/1990" in lines
    assert "::add-mask::100 TL net/month" in lines


def test_mask_lines_cover_who_the_owner_is() -> None:
    # The repo is public: its logs must not tie the owner (name, employer, city, profiles) to a job hunt.
    data = {"personal": {"first_name": "Berke", "last_name": "Öden", "city": "Ankara", "location": "Ankara, Türkiye",
                         "current_company": "Example Corp", "university": "Example University", "linkedin_url": "https://www.linkedin.com/in/example",
                         "github_url": "https://github.com/example-user", "email": "", "phone": ""}}
    lines = actions_mask_lines(data)
    for value in ("Berke Öden", "Berke Oden", "Berke", "Öden", "Oden", "Ankara", "Ankara, Türkiye",
                  "Example Corp", "Example University", "https://www.linkedin.com/in/example", "https://github.com/example-user"):
        assert f"::add-mask::{value}" in lines
    assert "::add-mask::" not in lines


def test_mask_lines_cover_salary_scales() -> None:
    data = {
        "salary_expectation_international": "EUR 10,000 gross/year",
        "salary_by_region": {"germany": "EUR 20,000 gross/year", "us": "USD 30,000 gross/year", "uk": ""},
    }
    lines = actions_mask_lines(data)
    assert "::add-mask::EUR 10,000 gross/year" in lines
    assert "::add-mask::EUR 20,000 gross/year" in lines
    assert "::add-mask::USD 30,000 gross/year" in lines
    assert "::add-mask::" not in lines


def test_mask_lines_cover_every_date_of_birth_format() -> None:
    lines = actions_mask_lines({"personal": {"date_of_birth": "25/03/1998"}})
    for value in ("25/03/1998", "1998-03-25", "25.03.1998", "03/25/1998", "25 March 1998"):
        assert f"::add-mask::{value}" in lines
    assert len(lines) == len(set(lines))


def test_optional_cv_yaml_round_trips_when_present(tmp_path: Path, key: str) -> None:
    from src.private_files import decrypt_optional_files, encrypt_optional_files

    _write(tmp_path, "cv.yaml", b"summary: x\n")
    assert [p.name for p in encrypt_optional_files(key, tmp_path)] == ["cv.yaml.enc"]
    _write(tmp_path, "voice.txt", b"I write plainly.")
    assert [p.name for p in encrypt_optional_files(key, tmp_path)] == ["cv.yaml.enc", "voice.txt.enc"]
    (tmp_path / "voice.txt").unlink()
    (tmp_path / "cv.yaml").unlink()
    assert [p.name for p in decrypt_optional_files(key, tmp_path)] == ["cv.yaml", "voice.txt"]
    assert (tmp_path / "cv.yaml").read_bytes() == b"summary: x\n"


def test_optional_files_may_be_absent(tmp_path: Path, key: str) -> None:
    from src.private_files import decrypt_optional_files, encrypt_optional_files

    assert encrypt_optional_files(key, tmp_path) == [] and decrypt_optional_files(key, tmp_path) == []


def test_mask_lines_hide_diversity_words_but_not_yes_or_no() -> None:
    data = {"personal": {"sexual_orientation": "Pansexual", "ethnicity": "Mixed: White and Asian",
                         "religion": "Something", "disability": "Yes", "gender_same_as_birth": "No"}}
    lines = actions_mask_lines(data)
    assert "::add-mask::Pansexual" in lines and "::add-mask::Mixed: White and Asian" in lines
    assert "::add-mask::Something" in lines
    assert not any(line.endswith(("::No", "::Yes")) for line in lines)
