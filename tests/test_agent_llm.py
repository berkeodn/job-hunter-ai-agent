"""The apply agent's model chain, on browser-use 0.x's own chat models (ChatGoogle)."""

import asyncio

import pytest
from browser_use.llm.base import BaseChatModel
from browser_use.llm.exceptions import ModelProviderError, ModelRateLimitError
from browser_use.llm.google.chat import ChatGoogle
from browser_use.llm.messages import UserMessage
from browser_use.llm.views import ChatInvokeCompletion, ChatInvokeUsage
from pydantic import BaseModel, ConfigDict

from src.applicant.agent_llm import (
    NVIDIA_URL,
    AgentModelError,
    FallbackChat,
    PacedChat,
    ProviderKeys,
    build_agent_llm,
    gemini_models,
    parse_model_list,
)
from src.rate_limit import ModelLimits, RateLimiter

MESSAGES = [UserMessage(content="hi")]
GEMINI_ONLY = ProviderKeys(gemini="k")
NEMOTRON = "nvidia/nemotron-3.5-super-vl-120b-a12b"
GLM = "z-ai/glm-5.3-flash"
DAILY = ModelRateLimitError(
    "429 RESOURCE_EXHAUSTED quotaId GenerateRequestsPerDayPerProjectPerModel-FreeTier", model="a")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeChat:
    """A browser-use chat model that answers from a script: a text or an exception per call."""

    provider = "google"

    def __init__(self, model: str, outcomes: list, prompt_tokens: int = 1234) -> None:
        self.model, self.outcomes, self.prompt_tokens, self.calls = model, list(outcomes), prompt_tokens, 0

    @property
    def name(self) -> str:
        return self.model

    async def ainvoke(self, messages, output_format=None, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        usage = ChatInvokeUsage(prompt_tokens=self.prompt_tokens, prompt_cached_tokens=None,
                                prompt_cache_creation_tokens=None, prompt_image_tokens=None,
                                completion_tokens=5, total_tokens=self.prompt_tokens + 5)
        return ChatInvokeCompletion(completion=outcome, usage=usage)


def _roomy(_: str) -> RateLimiter:
    return RateLimiter(ModelLimits(rpm=1000))


def _ask(llm) -> str:
    return asyncio.run(llm.ainvoke(MESSAGES)).completion


def test_parse_model_list_keeps_order_and_drops_blanks() -> None:
    assert parse_model_list(" a, b,,a ,c") == ["a", "b", "c"]
    assert parse_model_list("") == []


def test_chain_keeps_order_and_uses_browser_uses_gemini_model() -> None:
    names = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-4-hydrogen"]
    llm = build_agent_llm(names, GEMINI_ONLY, _roomy)
    assert isinstance(llm, FallbackChat) and isinstance(llm, BaseChatModel)
    assert [m.model for m in llm.models] == names
    assert all(isinstance(m, PacedChat) and isinstance(m.chat, ChatGoogle) for m in llm.models)
    # One try per model: a busy model hands the step on instead of backing off for up to a minute.
    assert all(m.chat.max_retries == 1 for m in llm.models)
    assert llm.provider == "google" and llm.model == names[0]


def test_browser_use_agent_accepts_the_chain() -> None:
    from browser_use import Agent

    llm = build_agent_llm(["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"], GEMINI_ONLY, _roomy)
    agent = Agent(task="Open example.com", llm=llm)
    assert agent.llm is llm


@pytest.mark.parametrize("names, keys", [
    ([], GEMINI_ONLY),
    (["gemini-3.5-flash-lite"], ProviderKeys()),
    (["gemini-3.5-flash-lite", NEMOTRON], ProviderKeys(gemini="", nvidia="")),
    ([NEMOTRON], GEMINI_ONLY),                        # only NVIDIA models listed, no NVIDIA key
])
def test_missing_settings_raise(names, keys) -> None:
    with pytest.raises(AgentModelError):
        build_agent_llm(names, keys, _roomy)


def test_nvidia_models_go_through_nvidias_openai_compatible_api() -> None:
    from browser_use.llm.openai.chat import ChatOpenAI

    names = [NEMOTRON, GLM, "gemini-3.5-flash-lite"]
    llm = build_agent_llm(names, ProviderKeys(gemini="g", nvidia="n"), _roomy)
    assert [m.model for m in llm.models] == names
    first, second, third = (m.chat for m in llm.models)
    assert isinstance(first, ChatOpenAI) and isinstance(second, ChatOpenAI) and isinstance(third, ChatGoogle)
    # The OpenAI client counts retries after the first try (ChatGoogle counts tries): 0 = one try. With 1,
    # a slow NVIDIA step took 2 x 25 s and left the next model too little of the agent's 75 s.
    assert str(first.base_url) == NVIDIA_URL and first.api_key == "n" and first.max_retries == 0
    assert first.timeout <= 40                       # a queued NVIDIA step leaves Gemini time within the 75 s
    assert third.api_key == "g"


def test_a_model_whose_key_is_missing_is_left_out_and_the_rest_still_run(caplog) -> None:
    caplog.set_level("WARNING")
    llm = build_agent_llm([NEMOTRON, "gemini-3.5-flash-lite"], GEMINI_ONLY, _roomy)
    assert [m.model for m in llm.models] == ["gemini-3.5-flash-lite"]
    assert "NVIDIA_API_KEY" in caplog.text
    llm = build_agent_llm([NEMOTRON, "gemini-3.5-flash-lite"], ProviderKeys(nvidia="n"), _roomy)
    assert [m.model for m in llm.models] == [NEMOTRON]


def test_the_form_engine_gets_only_the_gemini_models() -> None:
    assert gemini_models([NEMOTRON, "gemini-3.5-flash-lite", GLM, "gemini-3.8-flash"]) == [
        "gemini-3.5-flash-lite", "gemini-3.8-flash"]


def test_the_default_chain_follows_the_agent_step_probe() -> None:
    from config import Settings

    names = parse_model_list(Settings().agent_models)
    assert names[:3] == [NEMOTRON, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert names[3] == "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"      # NVIDIA stand-in when Gemini is busy
    assert GLM not in names                                     # 34-44 s a step: never inside the NVIDIA timeout
    assert "nvidia/nemotron-3-ultra-550b-a55b" not in names      # no image input: the agent sends screenshots
    assert all(name in Settings().model_rate_limits for name in names)


def test_paced_model_waits_for_its_rpm_and_learns_step_size() -> None:
    clock, slept = Clock(), []

    async def fake_sleep(s: float) -> None:
        slept.append(s)
        clock.now += s

    limiter = RateLimiter(ModelLimits(rpm=2, tpm=250_000), clock=clock)     # 1 request/minute after margin
    paced = PacedChat(FakeChat("a", ["ok", "ok"], prompt_tokens=30_000), limiter, sleep=fake_sleep)
    assert _ask(paced) == "ok"
    clock.now += 20
    assert _ask(paced) == "ok"
    assert slept == [40.0]
    assert paced.next_tokens == 30_000


def test_long_wait_hands_the_step_to_the_next_model() -> None:
    limiter = RateLimiter(ModelLimits(rpm=2), clock=Clock())
    paced = PacedChat(FakeChat("a", ["ok", "ok"]), limiter)
    _ask(paced)
    with pytest.raises(ModelProviderError, match="would wait"):
        _ask(paced)                                                          # 60 s > 45 s cap


def test_daily_quota_error_retires_the_model_for_the_run() -> None:
    chat = FakeChat("a", [DAILY, "ok"])
    paced = PacedChat(chat, RateLimiter(ModelLimits(rpm=1000)))
    with pytest.raises(ModelRateLimitError):
        _ask(paced)
    with pytest.raises(ModelProviderError, match="daily free quota"):
        _ask(paced)
    assert chat.calls == 1                                                    # not asked again


def test_fallback_moves_on_when_the_first_model_is_out() -> None:
    first = PacedChat(FakeChat("a", [DAILY]), RateLimiter(ModelLimits(rpm=1000)))
    second = PacedChat(FakeChat("b", ["ok"]), RateLimiter(ModelLimits(rpm=1000)))
    assert _ask(FallbackChat([first, second])) == "ok"


def test_fallback_names_every_model_when_all_fail() -> None:
    busy = ModelProviderError("503 UNAVAILABLE", status_code=503, model="b")
    chain = FallbackChat([PacedChat(FakeChat("a", [DAILY]), RateLimiter(ModelLimits(rpm=1000))),
                          PacedChat(FakeChat("b", [busy]), RateLimiter(ModelLimits(rpm=1000)))])
    with pytest.raises(ModelProviderError, match=r"a: .*PerDay.*b: 503") as info:
        _ask(chain)
    assert info.value.status_code == 503                                      # the last model's status


def test_each_step_logs_its_token_count(caplog) -> None:
    paced = PacedChat(FakeChat("gemini-x", ["ok"], prompt_tokens=18_500), RateLimiter(ModelLimits(rpm=1000)))
    with caplog.at_level("INFO", logger="src.applicant.agent_llm"):
        _ask(paced)
    assert "Agent step on gemini-x: 18500 prompt tokens" in caplog.text and "5 output" in caplog.text


TIMEOUT = ModelProviderError("Request timed out.", status_code=502, model="a")


def _resting_chain(clock: Clock, first: list, second: list, cooldown_s: float = 120) -> tuple[FallbackChat, FakeChat]:
    a = FakeChat("a", first)
    chain = FallbackChat([
        PacedChat(a, RateLimiter(ModelLimits(rpm=1000)), cooldown_s=cooldown_s, clock=clock),
        PacedChat(FakeChat("b", second), RateLimiter(ModelLimits(rpm=1000)), cooldown_s=cooldown_s, clock=clock),
    ])
    return chain, a


def test_a_model_that_timed_out_rests_and_the_next_one_goes_first() -> None:
    # Run 47314337259: nemotron timed out 8 times; each time the step waited 25 s for it before Gemini answered.
    clock = Clock()
    chain, a = _resting_chain(clock, [TIMEOUT, "a again"], ["b1", "b2"])
    assert _ask(chain) == "b1"
    clock.now += 60
    assert _ask(chain) == "b2" and a.calls == 1                               # not waited on while resting
    clock.now += 61
    assert _ask(chain) == "a again"                                           # back in front after 120 s


def test_an_overloaded_model_rests_too_but_a_bad_answer_does_not() -> None:
    clock = Clock()
    busy = ModelProviderError("503 UNAVAILABLE", status_code=503, model="a")
    chain, a = _resting_chain(clock, [busy], ["b1", "b2"])
    _ask(chain)
    assert chain.models[0].resting
    bad = ModelProviderError("1 validation error for AgentOutput", status_code=502, model="a")
    chain2, _ = _resting_chain(clock, [bad], ["b1"])
    _ask(chain2)
    assert not chain2.models[0].resting


def test_a_resting_model_is_still_tried_when_every_other_fails() -> None:
    clock = Clock()
    busy = ModelProviderError("503 UNAVAILABLE", status_code=503, model="b")
    chain, a = _resting_chain(clock, [TIMEOUT, "a late"], ["b1", busy])
    _ask(chain)
    clock.now += 10
    assert _ask(chain) == "a late"


def test_without_a_cooldown_a_model_never_rests() -> None:
    clock = Clock()
    chain, a = _resting_chain(clock, [TIMEOUT, "a"], ["b"], cooldown_s=0)
    _ask(chain)
    assert _ask(chain) == "a"


def test_the_chain_is_built_with_the_configured_cooldown() -> None:
    llm = build_agent_llm(["gemini-a"], GEMINI_ONLY, _roomy, cooldown_s=90)
    assert llm.models[0].cooldown_s == 90


def test_an_answer_that_could_not_be_parsed_does_not_rest_the_model() -> None:
    clock = Clock()
    unparsed = ModelProviderError("Failed to parse structured output", status_code=500, model="a")
    chain, _ = _resting_chain(clock, [unparsed], ["b1"])
    _ask(chain)
    assert not chain.models[0].resting


def test_a_model_cut_off_by_the_steps_time_limit_rests() -> None:
    class Hanging(FakeChat):
        async def ainvoke(self, messages, output_format=None, **kwargs):
            await asyncio.sleep(10)

    clock = Clock()
    paced = PacedChat(Hanging("slow", []), RateLimiter(ModelLimits(rpm=1000)), cooldown_s=120, clock=clock)

    async def go():
        await asyncio.wait_for(paced.ainvoke(MESSAGES), timeout=0.01)

    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        asyncio.run(go())
    assert paced.resting


class _Hanging(FakeChat):
    async def ainvoke(self, messages, output_format=None, **kwargs):
        self.calls += 1
        await asyncio.sleep(10)


def test_a_model_that_does_not_answer_in_its_own_time_hands_the_step_on_and_rests() -> None:
    # Run 47351806707: gemini-3.1-flash-lite neither answered nor failed; it used up the step's 75 s three times.
    clock = Clock()
    slow = PacedChat(_Hanging("slow", []), RateLimiter(ModelLimits(rpm=1000)), cooldown_s=120, clock=clock,
                     answer_timeout_s=0.05)
    chain = FallbackChat([slow, PacedChat(FakeChat("b", ["b1"]), RateLimiter(ModelLimits(rpm=1000)), clock=clock)])
    assert _ask(chain) == "b1"
    assert slow.resting


def test_the_chain_is_built_with_the_configured_answer_time() -> None:
    llm = build_agent_llm(["gemini-a", NEMOTRON], ProviderKeys(gemini="k", nvidia="n"), _roomy,
                          answer_timeout_s=35)
    assert [m.answer_timeout_s for m in llm.models] == [35, 35]


class _Action(BaseModel):
    """One parsed action, like browser-use's ActionModel: an empty one dumps to {}."""

    model_config = ConfigDict(extra="allow")


class _Step(BaseModel):
    """The parsed agent reply: what browser-use's AgentOutput carries for the chain to look at."""

    action: list[_Action]


def test_a_reply_without_actions_goes_to_the_next_model_without_resting() -> None:
    # Run 47351806707: nemotron wrote ~1,900 tokens of thinking and no action twice; the step was lost.
    clock = Clock()
    empty, full = _Step(action=[]), _Step(action=[_Action(click={"index": 3})])
    chain, a = _resting_chain(clock, [empty], [full])
    assert _ask(chain) is full
    assert not chain.models[0].resting


def test_a_reply_whose_actions_are_all_blank_counts_as_none() -> None:
    clock = Clock()
    blank, full = _Step(action=[_Action()]), _Step(action=[_Action(done={"text": "x"})])
    chain, _ = _resting_chain(clock, [blank], [full])
    assert _ask(chain) is full


def test_when_no_model_gives_an_action_the_first_reply_is_returned() -> None:
    # browser-use then asks once more and, failing that, inserts a wait.
    clock = Clock()
    first, second = _Step(action=[]), _Step(action=[])
    chain, _ = _resting_chain(clock, [first], [second])
    assert _ask(chain) is first


def test_a_plain_text_reply_is_returned_as_it_is() -> None:
    clock = Clock()
    chain, _ = _resting_chain(clock, ["just text"], ["b"])
    assert _ask(chain) == "just text"


def test_a_step_has_room_for_a_timed_out_model_and_two_more() -> None:
    from config import Settings

    settings = Settings()
    assert settings.agent_step_timeout_s >= 3 * settings.agent_model_answer_timeout_s
    assert settings.agent_timeout_s >= 1500


def test_the_apply_agent_uses_the_configured_time_limits() -> None:
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src/applicant/adapters/agent_adapter.py").read_text("utf-8")
    assert "llm_timeout=settings.agent_step_timeout_s," in src
    assert "timeout=settings.agent_timeout_s" in src
    assert "answer_timeout_s=settings.agent_model_answer_timeout_s" in src
