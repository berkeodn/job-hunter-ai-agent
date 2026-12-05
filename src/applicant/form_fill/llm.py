"""One JSON answer from the free Gemini models, tried in order, each paced to its free tier.

It shares the per-model limiters with the browser agent (agent_llm.shared_limiter), so the form
engine and an agent fallback in the same run never add up to more than a model's limits.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from google.genai.errors import APIError

from src.genai_errors import TRANSPORT_ERRORS, is_daily_quota
from src.rate_limit import RateLimiter

logger = logging.getLogger(__name__)

# Longer than this, the next model gets the request instead.
_MAX_WAIT_S = 45.0
_DEFAULT_TEMPERATURE = 0.2


class FormModelError(Exception):
    """No model could answer the form."""


class FormModelBusy(FormModelError):
    """No model answered this time, but one still has daily quota: worth asking again shortly."""


def _estimate_tokens(prompt: str) -> int:
    return int(len(prompt) / 3.5) + 1


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except (TypeError, ValueError):
        return False


async def _try_model(client: Any, model: str, prompt: str, limiter: RateLimiter,
                     sleep: Callable[[float], Awaitable[Any]], temperature: float,
                     answer_timeout_s: float | None = None) -> str | None:
    if limiter.daily_share_used():
        logger.info("Form model %s skipped: daily free quota used up", model)
        return None
    tokens = _estimate_tokens(prompt)
    wait = limiter.delay_for(tokens)
    if wait > _MAX_WAIT_S:
        logger.info("Form model %s skipped: would wait %.0fs", model, wait)
        return None
    if wait > 0:
        await sleep(wait)
    limiter.record(tokens)
    try:
        config = {"response_mime_type": "application/json", "temperature": temperature}
        call = client.aio.models.generate_content(model=model, contents=prompt, config=config)
        response = await (asyncio.wait_for(call, answer_timeout_s) if answer_timeout_s else call)
    except TimeoutError:
        logger.warning("Form model %s gave no answer in %.0f s", model, answer_timeout_s)
        return None
    except APIError as e:
        if is_daily_quota(e):
            limiter.mark_exhausted()
        logger.warning("Form model %s failed: %s %s", model, e.code, (e.message or "")[:200])
        return None
    except TRANSPORT_ERRORS as e:
        logger.warning("Form model %s unreachable: %s", model, e)
        return None
    text = (response.text or "").strip()
    if not _is_json_object(text):
        logger.warning("Form model %s returned no JSON object", model)
        return None
    return text


async def ask_json(
    prompt: str,
    models: list[str],
    *,
    client: Any,
    limiter_for: Callable[[str], RateLimiter],
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    temperature: float = _DEFAULT_TEMPERATURE,
    answer_timeout_s: float | None = None,
) -> str:
    """The first JSON object any model returns for `prompt`; FormModelError if none does. A model that
    has not answered in `answer_timeout_s` hands over to the next one (one hung for 300 s, 2026-12-04)."""
    for model in models:
        text = await _try_model(client, model, prompt, limiter_for(model), sleep, temperature, answer_timeout_s)
        if text is not None:
            logger.info("Form answered by %s", model)
            return text
    if not models or all(limiter_for(model).daily_share_used() for model in models):
        raise FormModelError(f"every form model is out of its daily quota (tried: {', '.join(models) or 'none'})")
    raise FormModelBusy(f"no model answered (tried: {', '.join(models)})")
