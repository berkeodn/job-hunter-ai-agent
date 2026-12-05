"""The apply agent's model: free API models tried in order, each paced to its free tier.

Gemini API models (`gemini-...`) and models on NVIDIA's free API (`<maker>/<model>`, the names
of NVIDIA's catalog) can share one chain. Every model is wrapped so its requests stay under its
requests/tokens per minute. When the current model would have to wait too long, is out of daily
quota, overloaded or unknown (any API error), the same step goes to the next model.

Built on browser-use 0.x's own chat models (ChatGoogle, ChatOpenAI): 1.0 takes Pydantic AI models but drops
BrowserProfile and the custom actions the agent adapter uses. browser-use is imported only when
the agent runs, so the form engine (which shares the limiters) does not load it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from src.rate_limit import RateLimiter, limits_for

logger = logging.getLogger(__name__)

# First step's size guess (browser state + task prompt); later steps use the previous step's count.
_FIRST_STEP_TOKENS = 20_000
# Longer than this, hand the step to the next model instead of waiting.
_MAX_WAIT_S = 45.0
ALL_MODELS_FAILED = "every agent model failed"  # in the error the agent sees when no model answered
# NVIDIA's free API (build.nvidia.com), OpenAI-compatible.
NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
# nemotron-3.5-super-vl answered agent steps in 6-10 s in the 2026-12-04 probe and 9 s (median) in a
# real run, where 8 of 56 steps went past 25 s. A slower one hands the step on and rests (cooldown_s).
# The agent gives the whole chain 75 s per step (browser-use's llm_timeout), so Gemini keeps time left.
_NVIDIA_TIMEOUT_S = 35.0


@dataclass(frozen=True)
class ProviderKeys:
    gemini: str = ""
    nvidia: str = ""


def is_nvidia_model(name: str) -> bool:
    """NVIDIA's catalog names models '<maker>/<model>'; Gemini API model names have no slash."""
    return "/" in name


def gemini_models(names: list[str]) -> list[str]:
    """The Gemini API models of a chain (the form engine calls Gemini only)."""
    return [name for name in names if not is_nvidia_model(name)]


class AgentModelError(Exception):
    """The agent model cannot be built from the settings."""


# One limiter per model for the whole process: the runner applies to several jobs back to back.
_LIMITERS: dict[str, RateLimiter] = {}


def shared_limiter(name: str, table: dict[str, dict[str, int]], default: dict[str, int]) -> RateLimiter:
    if name not in _LIMITERS:
        _LIMITERS[name] = RateLimiter(limits_for(name, table, default))
    return _LIMITERS[name]


def parse_model_list(raw: str) -> list[str]:
    """'a, b,,a' -> ['a', 'b']: order kept, blanks and duplicates dropped."""
    names = (name.strip() for name in (raw or "").split(","))
    return list(dict.fromkeys(name for name in names if name))


def is_daily_quota(error: Exception) -> bool:
    return getattr(error, "status_code", None) == 429 and "PerDay" in str(error)


# Statuses of a model that is busy or slow right now. Not 500: browser-use reports an answer it could not
# parse with 500, and one bad answer is no reason to put the first model last.
_BUSY_STATUSES = frozenset({408, 429, 503, 504})


def is_busy(error: Exception) -> bool:
    """A timeout or an overloaded model (not a daily quota, not a bad answer): worth resting it a while."""
    if is_daily_quota(error):
        return False
    text = str(error).lower()
    return getattr(error, "status_code", None) in _BUSY_STATUSES or "timed out" in text or "timeout" in text


def _skip(model: str, reason: str) -> Exception:
    from browser_use.llm.exceptions import ModelProviderError

    logger.info("Agent model %s skipped: %s", model, reason)
    return ModelProviderError(reason, status_code=429, model=model)


class _ChatModelShape:
    """What browser-use's BaseChatModel protocol checks besides model / provider / name / ainvoke."""

    _verified_api_keys = True

    @property
    def model_name(self) -> str:
        return self.model  # type: ignore[attr-defined]

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
        from pydantic_core import core_schema

        return core_schema.any_schema()


class PacedChat(_ChatModelShape):
    """A browser-use chat model that waits before each request so it stays inside its
    per-minute free limits, and stops asking once its daily quota is used up."""

    def __init__(
        self, chat: Any, limiter: RateLimiter, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        cooldown_s: float = 0.0, clock: Callable[[], float] = time.monotonic, answer_timeout_s: float | None = None,
    ) -> None:
        self.chat = chat
        self._limiter = limiter
        self._sleep = sleep
        self.next_tokens = _FIRST_STEP_TOKENS
        # After a timeout or overload the chain asks this model last for cooldown_s (0 = never rests).
        self.cooldown_s = cooldown_s
        self._clock = clock
        self._rest_until = 0.0
        # Longer than this, the step goes to the next model: a busy model may neither answer nor fail.
        self.answer_timeout_s = answer_timeout_s

    @property
    def resting(self) -> bool:
        return self._clock() < self._rest_until

    def _rest(self, why: str) -> None:
        if self.cooldown_s > 0:
            self._rest_until = self._clock() + self.cooldown_s
            logger.info("Agent model %s %s; asked last for %.0fs", self.model, why, self.cooldown_s)

    @property
    def model(self) -> str:
        return self.chat.model

    @property
    def provider(self) -> str:
        return self.chat.provider

    @property
    def name(self) -> str:
        return self.chat.name

    async def _wait_turn(self) -> None:
        if self._limiter.daily_share_used():
            raise _skip(self.model, "daily free quota used up")
        wait = self._limiter.delay_for(self.next_tokens)
        if wait > _MAX_WAIT_S:
            raise _skip(self.model, f"would wait {wait:.0f}s for its per-minute limit")
        if wait > 0:
            logger.info("Agent model %s: waiting %.1fs for its per-minute limit", self.model, wait)
            await self._sleep(wait)
        self._limiter.record(self.next_tokens)

    async def ainvoke(self, messages: list[Any], output_format: Any = None, **kwargs: Any) -> Any:
        from browser_use.llm.exceptions import ModelProviderError

        await self._wait_turn()
        try:
            call = self.chat.ainvoke(messages, output_format, **kwargs)
            result = await (asyncio.wait_for(call, self.answer_timeout_s) if self.answer_timeout_s else call)
        except TimeoutError:
            if not self.answer_timeout_s:
                raise
            self._rest(f"did not answer within {self.answer_timeout_s:.0f}s")
            raise ModelProviderError(f"no answer within {self.answer_timeout_s:.0f}s", status_code=504,
                                     model=self.model) from None
        except asyncio.CancelledError:
            # The agent's own per-step limit (llm_timeout) ran out while this model was answering.
            self._rest("did not answer within the step's time")
            raise
        except ModelProviderError as e:
            if is_daily_quota(e):
                self._limiter.mark_exhausted()
                logger.warning("Agent model %s is out of daily quota", self.model)
            elif is_busy(e):
                self._rest("busy")
            raise
        if result.usage and result.usage.prompt_tokens:
            self.next_tokens = result.usage.prompt_tokens
            # Numbers only: how big a step is (system prompt + task + page + history), to size models.
            logger.info("Agent step on %s: %d prompt tokens (%s cached), %d output", self.model,
                        result.usage.prompt_tokens, result.usage.prompt_cached_tokens or 0,
                        result.usage.completion_tokens)
        return result


def without_action(completion: Any) -> bool:
    """True for a parsed agent reply that has no action, by browser-use's own test for an empty reply."""
    if not hasattr(completion, "action"):
        return False
    actions = completion.action
    return not actions or not isinstance(actions, list) or all(a.model_dump() == {} for a in actions)


class FallbackChat(_ChatModelShape):
    """Models tried in order for each step: one that is skipped or fails hands the step on. A model resting
    after a timeout or overload goes after the others, so a step does not wait on it again."""

    def __init__(self, models: list[PacedChat]) -> None:
        self.models = models

    @property
    def model(self) -> str:
        return self.models[0].model

    @property
    def provider(self) -> str:
        return self.models[0].provider

    @property
    def name(self) -> str:
        return self.models[0].name

    async def ainvoke(self, messages: list[Any], output_format: Any = None, **kwargs: Any) -> Any:
        from browser_use.llm.exceptions import ModelError, ModelProviderError

        failures: list[str] = []
        status = 502
        first_without_action = None
        order = [c for c in self.models if not c.resting] + [c for c in self.models if c.resting]
        for chat in order:
            try:
                result = await chat.ainvoke(messages, output_format, **kwargs)
            except ModelError as e:
                failures.append(f"{chat.model}: {e}")
                status = getattr(e, "status_code", status)
                logger.info("Agent model %s failed, next model: %s", chat.model, str(e)[:200])
                continue
            if not without_action(result.completion):
                return result
            # Run 47351806707: a model wrote its thinking and no action; browser-use would ask it again.
            logger.info("Agent model %s gave no action, next model", chat.model)
            first_without_action = first_without_action or result
        if first_without_action is not None:
            return first_without_action
        raise ModelProviderError(ALL_MODELS_FAILED + ": " + "; ".join(failures), status_code=status,
                                 model=self.model)


def _chat_for(name: str, keys: ProviderKeys) -> Any | None:
    """browser-use's chat model for `name`, or None when its provider's key is not set.
    One try per model: a busy model hands the step to the next instead of backing off."""
    if is_nvidia_model(name):
        if not keys.nvidia:
            return None
        from browser_use.llm.openai.chat import ChatOpenAI

        # The OpenAI client counts retries after the first try (ChatGoogle counts tries): 0 = one try.
        return ChatOpenAI(model=name, api_key=keys.nvidia, base_url=NVIDIA_URL, max_retries=0,
                          timeout=_NVIDIA_TIMEOUT_S)
    if not keys.gemini:
        return None
    from browser_use.llm.google.chat import ChatGoogle

    return ChatGoogle(model=name, api_key=keys.gemini, max_retries=1)


def build_agent_llm(model_names: list[str], keys: ProviderKeys,
                    limiter_for: Callable[[str], RateLimiter], cooldown_s: float = 0.0,
                    answer_timeout_s: float | None = None) -> FallbackChat:
    """The agent's `llm`: paced models tried in order; a model whose API key is not set is left out,
    a busy one or one that takes longer than `answer_timeout_s` is asked last for `cooldown_s`."""
    if not model_names:
        raise AgentModelError("agent_models is empty: set at least one model")
    chain = []
    for name in model_names:
        chat = _chat_for(name, keys)
        if chat is None:
            logger.warning("Agent model %s left out: %s is not set", name,
                           "NVIDIA_API_KEY" if is_nvidia_model(name) else "GEMINI_API_KEY")
            continue
        chain.append(PacedChat(chat, limiter_for(name), cooldown_s=cooldown_s, answer_timeout_s=answer_timeout_s))
    if not chain:
        raise AgentModelError("no agent model has its API key set (GEMINI_API_KEY, NVIDIA_API_KEY)")
    return FallbackChat(chain)
