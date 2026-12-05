import copy

from src.applicant.base import merge_profile_data


def test_private_personal_fields_fill_public_profile() -> None:
    public = {"summary": "S", "skills": ["python"], "personal": {"first_name": "Public"}}
    private = {
        "personal": {"first_name": "Berke", "address_line": "Street 1"},
        "salary_expectation": "X TL",
    }

    merged = merge_profile_data(public, private)

    assert merged["summary"] == "S"
    assert merged["skills"] == ["python"]
    assert merged["personal"] == {"first_name": "Berke", "address_line": "Street 1"}
    assert merged["salary_expectation"] == "X TL"


def test_merge_does_not_mutate_inputs() -> None:
    public = {"personal": {"first_name": "A"}, "skills": ["sql"]}
    private = {"personal": {"last_name": "B"}}
    public_before, private_before = copy.deepcopy(public), copy.deepcopy(private)

    merge_profile_data(public, private)

    assert public == public_before
    assert private == private_before


def test_merge_without_private_file_keeps_public() -> None:
    public = {"summary": "S"}
    assert merge_profile_data(public, None) == {"summary": "S"}
