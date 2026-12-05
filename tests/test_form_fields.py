from src.applicant.form_fill.fields import (
    MAX_FIELDS,
    MAX_LABEL,
    MAX_OPTIONS,
    FormField,
    parse_fields,
)


def _raw(**over) -> dict:
    return {"key": "f1", "label": "First name", "kind": "text", "required": True, "options": [], **over}


def test_valid_rows_become_fields() -> None:
    fields = parse_fields([_raw(), _raw(key="f2", label="Country", kind="select", options=["Turkey", "Spain"])])
    assert fields == [
        FormField(key="f1", label="First name", kind="text", required=True),
        FormField(key="f2", label="Country", kind="select", required=True, options=("Turkey", "Spain")),
    ]


def test_page_data_is_untrusted() -> None:
    rows = [
        "not a dict",
        _raw(key=""),                          # no key
        _raw(key="f9", kind="password"),       # unknown kind
        _raw(key="bad key"),                   # key we did not set
        _raw(key="f3", label="  Why   us? \n", required="yes"),
    ]
    assert parse_fields(rows) == [FormField(key="f3", label="Why us?", kind="text", required=False)]


def test_long_labels_are_capped_and_blank_options_dropped() -> None:
    row = _raw(label="x" * 5000, kind="select", options=["Yes", None, "", "No"])
    field = parse_fields([row])[0]
    assert len(field.label) == MAX_LABEL
    assert field.options == ("Yes", "No")


def test_choice_with_a_blank_option_is_dropped() -> None:
    # Radios, checkbox groups and buttons are clicked by option index: a dropped blank option
    # would shift every index after it and tick the wrong box.
    for kind in ("radio", "checkbox_group", "buttons"):
        assert parse_fields([_raw(kind=kind, options=["Yes", "", "No"])]) == []


def test_long_option_lists_become_text_to_search() -> None:
    # Countries, universities: the model answers with text the filler searches for.
    field = parse_fields([_raw(kind="select", options=[f"o{i}" for i in range(MAX_OPTIONS + 1)])])[0]
    assert field.long_list and field.options == ()
    assert "too many" in field.as_prompt_row()["options"]
    short = parse_fields([_raw(kind="select", options=[f"o{i}" for i in range(MAX_OPTIONS)])])[0]
    assert not short.long_list and len(short.options) == MAX_OPTIONS


def test_toggle_buttons_are_a_choice() -> None:
    field = parse_fields([_raw(kind="buttons", options=["Yes", "No"])])[0]
    assert field.kind == "buttons" and field.options == ("Yes", "No")


def test_field_count_is_capped() -> None:
    assert len(parse_fields([_raw(key=f"f{i}") for i in range(500)])) == MAX_FIELDS


def test_duplicate_keys_keep_the_first() -> None:
    fields = parse_fields([_raw(), _raw(label="Other")])
    assert [f.label for f in fields] == ["First name"]


def test_input_type_hint_is_kept() -> None:
    field = parse_fields([_raw(kind="text", input_type="email")])[0]
    assert field.input_type == "email"
    assert parse_fields([_raw(kind="text", input_type="<script>")])[0].input_type == "text"


def test_as_prompt_row_leaves_out_empty_parts() -> None:
    row = FormField(key="f1", label="Email", kind="text", required=True, input_type="email").as_prompt_row()
    assert row == {"key": "f1", "label": "Email", "kind": "text", "type": "email", "required": True}
    row = FormField(key="f2", label="Pick", kind="radio", options=("A", "B")).as_prompt_row()
    assert row == {"key": "f2", "label": "Pick", "kind": "radio", "options": ["A", "B"]}
