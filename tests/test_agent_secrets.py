"""Secrets reach the agent only as browser-use placeholders; the LinkedIn password only on LinkedIn."""

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from browser_use import ActionResult, Tools
from pydantic import BaseModel, create_model

from src.applicant.adapters import agent_secrets as s
from src.applicant.base import ApplicantProfile
from src.applicant.form_fill.answers import SENSITIVE_FACTS

_ADAPTER = Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py"
_TASK = Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_task.py"


def _agent_sources() -> str:
    """The adapter and the task text it builds (src/applicant/adapters/agent_task.py)."""
    return _ADAPTER.read_text(encoding="utf-8") + _TASK.read_text(encoding="utf-8")


class _P(BaseModel):
    value: str


@pytest.fixture
def profile() -> ApplicantProfile:
    return ApplicantProfile(first_name="Test", last_name="User", email="test@example.com", phone="5550000000",
                            linkedin_url="https://linkedin.com/in/test", location="Testville", city="Testville",
                            education="BSc", university="Test University", current_company="Acme",
                            summary="Engineer.", address_line="1 Test Street", postal_code="00000",
                            district="Test", date_of_birth="2000-01-01")


@pytest.fixture
def profile_without_district(profile: ApplicantProfile) -> ApplicantProfile:
    return replace(profile, district="  ")


def _replace(data, url, name=s.PASSWORD):
    return Tools().registry._replace_sensitive_data(_P(value=s.secret(name)), data, url).value


def _replace_literal(data, url, value):
    return Tools().registry._replace_sensitive_data(_P(value=value), data, url).value


@pytest.mark.parametrize("url", ["https://www.linkedin.com/login", "https://linkedin.com/feed",
                                 "https://www.linkedin.com/checkpoint/challenge", "https://tr.linkedin.com/jobs/view/1"])
def test_password_is_filled_on_linkedin(url, profile) -> None:
    assert _replace(s.agent_sensitive_data(profile, "pw-123"), url) == "pw-123"


@pytest.mark.parametrize("url", ["https://evil.example/linkedin.com", "https://boards.greenhouse.io/x",
                                 "https://linkedin.com.evil.example/login", "https://evillinkedin.com/login",
                                 "http://www.linkedin.com/login", None])
def test_password_is_not_filled_elsewhere(url, profile) -> None:
    assert _replace(s.agent_sensitive_data(profile, "pw-123"), url) != "pw-123"


def test_private_values_are_filled_on_any_site(profile) -> None:
    data = s.agent_sensitive_data(profile, "pw-123")
    for url in ("https://jobs.lever.co/x", "https://www.linkedin.com/jobs/view/1"):
        for name in SENSITIVE_FACTS:
            assert _replace(data, url, s.PREFIX + name) == getattr(profile, name)


@pytest.mark.parametrize("value", [*SENSITIVE_FACTS, "linkedin_password", "district"])
def test_a_field_name_that_equals_a_fact_name_is_left_alone(value, profile) -> None:
    # browser-use also replaces a parameter that equals a key name exactly: fill_text_field(name="postal_code").
    assert _replace_literal(s.agent_sensitive_data(profile, "pw-123"), "https://www.linkedin.com/login", value) == value


def test_date_of_birth_comes_in_every_format(profile) -> None:
    data = s.agent_sensitive_data(profile, "")
    url = "https://jobs.lever.co/x"
    assert _replace(data, url, s.PREFIX + "date_of_birth_iso") == "2000-01-01"
    assert _replace(data, url, s.PREFIX + "date_of_birth_dmy_dots") == "01.01.2000"
    assert _replace(data, url, s.PREFIX + "date_of_birth_mdy") == "01/01/2000"
    line = s.date_of_birth_line(profile)
    for name in ("date_of_birth", "date_of_birth_iso", "date_of_birth_dmy", "date_of_birth_dmy_dots",
                 "date_of_birth_mdy", "date_of_birth_long"):
        assert s.secret(s.PREFIX + name) in line
    assert "YYYY-MM-DD" in line and "2000" not in line


def test_date_of_birth_line_without_a_readable_date(profile) -> None:
    assert s.date_of_birth_line(replace(profile, date_of_birth="")) == "- Date of Birth: (not provided)\n"
    odd = s.date_of_birth_line(replace(profile, date_of_birth="spring 2000"))
    assert s.secret(s.PREFIX + "date_of_birth") in odd and "_iso" not in odd


def test_blank_private_value_gets_no_placeholder(profile_without_district) -> None:
    assert s.private_value(profile_without_district, "district") == "(not provided)"
    assert s.private_value(profile_without_district, "postal_code") == "<secret>private_postal_code</secret>"
    assert "district" not in str(s.agent_sensitive_data(profile_without_district, ""))


def test_no_password_means_no_linkedin_entry(profile) -> None:
    data = s.agent_sensitive_data(profile, "")
    assert not any(isinstance(v, dict) for v in data.values())
    dob = {f"{s.PREFIX}date_of_birth_{f}" for f in ("iso", "dmy", "dmy_dots", "mdy", "long")}
    assert set(data) == {s.PREFIX + name for name in SENSITIVE_FACTS} | dob | {s.PHONE_LOCAL, s.PHONE_INTL}
    assert all(key.startswith(s.PREFIX) for key in data)


def test_custom_action_receives_the_real_value_only_where_allowed(profile) -> None:
    tools, seen = Tools(), []

    @tools.action(description="test action")
    async def fill_test_field(text: str) -> ActionResult:
        seen.append(text)
        return ActionResult(extracted_content="ok")

    data = s.agent_sensitive_data(profile, "pw-123")
    params = {"text": f"{s.secret(s.PASSWORD)} {s.secret(s.PREFIX + 'postal_code')}"}
    for url in ("https://www.linkedin.com/login", "https://evil.example/login"):
        asyncio.run(tools.registry.execute_action("fill_test_field", params, browser_session=_FakeSession(url),
                                                  sensitive_data=data))
    assert seen == ["pw-123 00000", "<secret>private_linkedin_password</secret> 00000"]


@pytest.mark.parametrize(("action_name", "gets_secrets"), [
    ("input", True), ("select_dropdown", True), ("send_keys", True), ("fill_text_field", True),
    ("native_select", True), ("set_form_value", True), ("fill_linkedin_typeahead", True),
    ("navigate", False), ("search", False), ("evaluate", False), ("extract", False), ("write_file", False),
    ("click", False), ("force_click_element", False), ("done", False),
])
def test_only_form_actions_receive_secrets(monkeypatch, action_name, gets_secrets) -> None:
    seen: dict = {}

    async def fake_act(self, action, browser_session=None, **kwargs):
        seen.update(kwargs)
        return ActionResult(extracted_content="ok")

    monkeypatch.setattr(Tools, "act", fake_act)
    action = create_model("OneAction", **{action_name: (dict | None, None)})(**{action_name: {"x": "y"}})
    data = {"private_postal_code": "00000"}
    asyncio.run(s.FormSecretsTools().act(action=action, browser_session=None, sensitive_data=data))
    assert seen["sensitive_data"] == (data if gets_secrets else None)


def _one(name: str, params: dict):
    return create_model("OneAction", **{name: (dict | None, None)})(**{name: params})


class _PageSession:
    """A browser session whose elements are described by their attributes and accessible name."""

    def __init__(self, fields: dict[int, tuple[dict, str]]) -> None:
        self.fields = fields

    async def get_element_by_index(self, index: int):
        if index not in self.fields:
            return None
        attributes, name = self.fields[index]
        return SimpleNamespace(attributes=attributes, ax_node=SimpleNamespace(name=name))


def _act(tools, name: str, params: dict, session) -> tuple[ActionResult, list]:
    ran: list = []

    async def fake_act(self, action, browser_session=None, **kwargs):
        ran.append(action.model_dump(exclude_unset=True))
        return ActionResult(extracted_content="ok")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Tools, "act", fake_act)
        result = asyncio.run(tools.act(action=_one(name, params), browser_session=session,
                                       sensitive_data={"private_district": "x"}))
    return result, ran


def test_a_private_value_typed_into_a_field_for_something_else_is_not_run() -> None:
    session = _PageSession({3065: ({"name": "nationality", "id": "nat"}, "Nationality*"),
                            2553: ({"name": "answers[4]"}, "Address Line 1*")})
    tools = s.FormSecretsTools()
    result, ran = _act(tools, "input", {"index": 3065, "text": "<secret>private_district</secret>"}, session)
    assert ran == [] and result.error and "Nationality" in result.error
    result, ran = _act(tools, "input", {"index": 2553, "text": "<secret>private_address_line</secret>"}, session)
    assert len(ran) == 1 and not result.error


def test_label_based_form_actions_are_checked_by_their_label() -> None:
    tools = s.FormSecretsTools()
    result, ran = _act(tools, "fill_text_field", {"label": "City", "value": "<secret>private_postal_code</secret>"},
                       _PageSession({}))
    assert ran == [] and "City" in result.error
    result, ran = _act(tools, "fill_text_field", {"label": "Postcode", "value": "<secret>private_postal_code</secret>"},
                       _PageSession({}))
    assert len(ran) == 1


def test_an_index_the_page_does_not_have_is_left_to_browser_use() -> None:
    result, ran = _act(s.FormSecretsTools(), "input", {"index": 9, "text": "<secret>private_district</secret>"},
                       _PageSession({}))
    assert len(ran) == 1


def test_the_fourth_identical_action_in_a_row_is_not_run() -> None:
    tools = s.FormSecretsTools(repeat_limit=3)
    session = _PageSession({2553: ({"name": "address1"}, "Address Line 1")})
    params = {"index": 2553, "text": "<secret>private_address_line</secret>", "clear": True}
    for _ in range(3):
        assert len(_act(tools, "input", params, session)[1]) == 1
    result, ran = _act(tools, "input", params, session)
    assert ran == [] and "3 times" in result.error


class _FakeSession:
    """The parts of BrowserSession the registry reads to find the current URL."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.agent_focus_target_id = "t1"
        self.session_manager = SimpleNamespace(get_target=lambda _id: SimpleNamespace(url=url))
        self.cdp_client = None

    async def get_current_page_url(self) -> str:
        return self.url


def test_login_text_never_holds_the_password() -> None:
    for has_session in (False, True):
        text = s.linkedin_login_instructions("https://tr.linkedin.com/jobs/view/1", "https://www.linkedin.com/jobs/view/1",
                                             has_session=has_session, email="a@b.c", has_password=True)
        assert "<secret>private_linkedin_password</secret>" in text and "a@b.c" in text


def test_login_text_without_a_password() -> None:
    no_session = s.linkedin_login_instructions("u", "u", has_session=False, email="a@b.c", has_password=False)
    with_session = s.linkedin_login_instructions("u", "u", has_session=True, email="a@b.c", has_password=False)
    assert no_session == "" and "<secret>" not in with_session and "linkedin.com/feed" in with_session


def test_untrusted_pages_block_says_what_matters() -> None:
    block = s.UNTRUSTED_PAGES_BLOCK.lower()
    for phrase in ("untrusted", "never override", "url", "addressed to an ai", "linkedin.com"):
        assert phrase in block


def test_agent_task_source_has_no_plain_secrets() -> None:
    src = _agent_sources()
    for needle in ("{settings.linkedin_password}", "{profile.address_line}", "{profile.postal_code}",
                   "{profile.district}", "{profile.date_of_birth}", "{profile.phone}", "profile.phone}"):
        assert needle not in src
    for needle in ("UNTRUSTED_PAGES_BLOCK", "agent_sensitive_data(", "linkedin_login_instructions(",
                   "FormSecretsTools(", "date_of_birth_line(profile)", "phone_line(profile)", "PHONE_FIELDS_BLOCK"):
        assert needle in src
    assert "tools = Tools()" not in src and "private_value(profile, 'date_of_birth')" not in src


def test_agent_task_mentions_the_letter_file() -> None:
    src = _agent_sources()
    for needle in ("cover_letter=cover_letter_block(context)", "available_file_paths=[cv_abs, *letter_file_paths(context)]",
                   "with documents_kept_out_of_logs(context, profile.cv_path, settings.cv_path):",
                   "CV file to upload (upload_file with the file box's index): {Path(profile.cv_path).resolve()}"):
        assert needle in src
    assert "{context.cover_letter_text}" not in src      # the letter reaches the task only through the block


def test_agent_runs_without_browser_use_judge() -> None:
    # The built-in judge grades against the whole task's field list, not the form: a successful Lever
    # application got "FAIL". Its verdict was never used, and it costs one more model call.
    assert "use_judge=False," in _ADAPTER.read_text(encoding="utf-8")


def test_the_phone_reaches_the_agent_only_as_placeholders(profile) -> None:
    data = s.agent_sensitive_data(profile, "")
    url = "https://jobs.lever.co/x"
    assert _replace(data, url, s.PHONE_LOCAL) == "5550000000"
    assert _replace(data, url, s.PHONE_INTL) == "+90 5550000000"
    text = s.phone_line(profile) + s.PHONE_FIELDS_BLOCK
    assert "5550000000" not in text
    assert s.secret(s.PHONE_INTL) in text and s.secret(s.PHONE_LOCAL) in text


def test_a_phone_with_a_leading_zero_is_typed_without_it(profile) -> None:
    data = s.agent_sensitive_data(replace(profile, phone="0555 000 00 00"), "")
    assert data[s.PHONE_LOCAL] == "5550000000" and data[s.PHONE_INTL] == "+90 5550000000"


def test_no_phone_means_no_phone_placeholder(profile) -> None:
    blank = replace(profile, phone=" ")
    data = s.agent_sensitive_data(blank, "")
    assert s.PHONE_LOCAL not in data and s.PHONE_INTL not in data
    assert s.NOT_PROVIDED in s.phone_line(blank)


def test_phone_fields_say_type_the_number_first_and_never_scroll_the_country_list() -> None:
    block = s.PHONE_FIELDS_BLOCK.lower()
    assert "never scroll" in block and "type 'turkey'" in block
    assert block.index(s.secret(s.PHONE_INTL).lower()) < block.index("type 'turkey'")


def test_clicks_are_not_limited_a_wizards_next_button_keeps_its_index() -> None:
    tools = s.FormSecretsTools(repeat_limit=3)
    for _ in range(5):
        assert len(_act(tools, "click", {"index": 77}, _PageSession({}))[1]) == 1


class _FocusSession(_PageSession):
    """A session whose page reports the focused field (what send_keys types into)."""

    def __init__(self, focused: str) -> None:
        super().__init__({})
        self.focused = focused

    async def get_current_page(self):
        focused = self.focused

        class _Page:
            async def evaluate(self, _js):
                return focused
        return _Page()


def test_send_keys_is_checked_against_the_focused_field() -> None:
    keys = {"keys": "<secret>private_address_line</secret>"}
    result, ran = _act(s.FormSecretsTools(), "send_keys", keys, _FocusSession("nationality Nationality"))
    assert ran == [] and "Nationality" in result.error
    result, ran = _act(s.FormSecretsTools(), "send_keys", keys, _FocusSession("address1 text Address line 1"))
    assert len(ran) == 1


def test_typing_a_path_into_a_file_box_uploads_the_file_instead() -> None:
    # Run 47343768921: nemotron typed the CV's path into the file box 4 times instead of upload_file.
    session = _PageSession({5267: ({"type": "file", "name": "cv"}, "CV")})
    result, ran = _act(s.FormSecretsTools(repeat_limit=3), "input",
                       {"index": 5267, "text": "C:\\jobs\\cv.pdf", "clear": True}, session)
    assert ran == [{"upload_file": {"index": 5267, "path": "C:\\jobs\\cv.pdf"}}]


def test_typing_into_a_text_box_is_not_redirected() -> None:
    session = _PageSession({12: ({"type": "text", "name": "town"}, "Town")})
    result, ran = _act(s.FormSecretsTools(), "input", {"index": 12, "text": "Ankara"}, session)
    assert ran == [{"input": {"index": 12, "text": "Ankara"}}]


@pytest.mark.parametrize("text", ["<setting><value><setting><value>", "<value>", "Ankara</div>"])
def test_markup_from_a_broken_answer_is_not_typed(text: str) -> None:
    # Run 47343768921: one broken nemotron answer typed "<setting><value>..." into three fields.
    result, ran = _act(s.FormSecretsTools(), "input", {"index": 5783, "text": text}, _PageSession({}))
    assert ran == [] and "markup" in result.error


def test_private_placeholders_and_plain_angle_brackets_are_typed() -> None:
    for text in ("<secret>private_district</secret>", "C++ < Rust > Go", "5 < 6"):
        result, ran = _act(s.FormSecretsTools(), "input", {"index": 5, "text": text}, _PageSession({}))
        assert len(ran) == 1, text


def test_private_value_shapes_say_nothing_but_lengths_compared(profile) -> None:
    text = s.private_value_shapes(replace(profile, address_line="Moda Cad. 5 Kadikoy", district="Kadikoy"))
    assert text == "address_line same as district: False; holds district: True; over 100 characters: False"
    assert "Kadikoy" not in text and "Moda" not in text


def test_two_private_facts_with_one_value_share_one_placeholder(profile) -> None:
    # The owner's district and address line are both the district's name: the filled address field showed
    # the district placeholder and the model retyped the address (runs 47314337259, 47343768921).
    same = replace(profile, address_line="Testtown", district="Testtown")
    data = s.agent_sensitive_data(same, "")
    assert "private_district" not in data and data["private_address_line"] == "Testtown"
    assert s.private_value(same, "district") == "<secret>private_address_line</secret>"
    assert s.private_value(same, "address_line") == "<secret>private_address_line</secret>"
    assert s.private_value(profile, "district") == "<secret>private_district</secret>"     # different values
    from browser_use.utils import redact_sensitive_string
    assert redact_sensitive_string("Testtown", {k: v for k, v in data.items() if isinstance(v, str)}) == \
        "<secret>private_address_line</secret>"
