from types import SimpleNamespace

import pytest

from src.applicant.adapters.secret_field_guard import (
    mismatch,
    node_text,
    params_target_text,
    placeholders_in,
    secret_kind,
)


def _ph(name: str) -> list[str]:
    return [f"private_{name}"]


@pytest.mark.parametrize("name,kind", [
    ("private_address_line", "address_line"), ("private_district", "district"),
    ("private_postal_code", "postal_code"), ("private_date_of_birth", "date_of_birth"),
    ("private_date_of_birth_iso", "date_of_birth"), ("private_phone_intl", "phone"),
    ("private_phone_local", "phone"), ("private_linkedin_password", "linkedin_password"),
    ("private_something_new", None),
])
def test_each_placeholder_has_a_kind(name: str, kind: str | None) -> None:
    assert secret_kind(name) == kind


def test_placeholders_are_read_from_any_parameter() -> None:
    params = {"index": 3, "text": "<secret>private_district</secret> <secret>private_postal_code</secret>"}
    assert placeholders_in(params) == ["private_district", "private_postal_code"]
    assert placeholders_in({"index": 3, "text": "Kadıköy"}) == []


@pytest.mark.parametrize("field", [
    "nationality select Nationality*", "Country of residence", "First name", "Email address",
    "Desired salary", "Why do you want to join us?",
])
def test_an_address_is_refused_in_a_field_meant_for_something_else(field: str) -> None:
    reason = mismatch(_ph("address_line"), field)
    assert reason and "address line" in reason and field[:20] in reason


@pytest.mark.parametrize("name,field", [
    ("address_line", "Address Line 1*"), ("address_line", "street-address"), ("address_line", "Adres"),
    ("district", "Address line 2"), ("district", "İlçe"), ("district", "County / Region"),
    ("postal_code", "Postcode"), ("postal_code", "ZIP code"), ("postal_code", "Posta kodu"),
    ("date_of_birth", "Date of birth"), ("date_of_birth", "Doğum tarihi"), ("date_of_birth", "bday"),
    ("phone_intl", "tel Phone number"), ("phone_intl", "Phone (with country code)"), ("phone_local", "Cep telefonu"),
    ("address_line", "Full address (street, city, country)"), ("address_line", "Açık adres (mahalle, sokak, ilçe, şehir)"),
])
def test_a_private_value_goes_into_its_own_field(name: str, field: str) -> None:
    assert mismatch(_ph(name), field) is None


@pytest.mark.parametrize("field", ["", "answers 3 value", "q_1234", "text"])
def test_a_field_that_says_nothing_about_itself_is_let_through(field: str) -> None:
    assert mismatch(_ph("address_line"), field) is None


def test_the_somerset_mix_ups_are_refused() -> None:
    for name in ("district", "address_line", "postal_code"):
        assert mismatch(_ph(name), "Nationality") is not None
    assert mismatch(_ph("postal_code"), "tel Phone number") is not None     # another private kind's field
    assert mismatch(_ph("postal_code"), "E-posta") is not None             # "posta" alone is not enough
    assert mismatch(_ph("district"), "City") is not None                   # the city has its own value


def test_short_words_match_whole_words_only() -> None:
    assert mismatch(_ph("address_line"), "Hotel name") is None          # "tel" inside "hotel" is no phone field
    assert mismatch(_ph("phone_intl"), "Hotel preference") is None


def test_node_text_reads_attributes_and_the_accessible_name() -> None:
    node = SimpleNamespace(attributes={"name": "uk_eligible", "id": "q7", "type": "radio", "class": "x"},
                           ax_node=SimpleNamespace(name="Are you eligible?"))
    assert node_text(node) == "uk_eligible q7 radio Are you eligible?"
    assert node_text(None) == ""
    assert node_text(SimpleNamespace(attributes=None, ax_node=None)) == ""


def test_actions_without_an_index_name_their_field_by_label_or_selector() -> None:
    assert params_target_text({"label": "Nationality", "value": "x"}) == "Nationality"
    assert params_target_text({"selector": "#postcode", "value": "x"}) == "#postcode"
    assert params_target_text({"value": "x"}) == ""
