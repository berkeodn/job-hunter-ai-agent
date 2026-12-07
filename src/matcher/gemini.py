import json
import logging
import re
import threading
import time
from collections.abc import Callable

from google import genai
from google.genai import types
from google.genai.errors import APIError, ServerError

from config import settings
from src.genai_errors import TRANSPORT_ERRORS, is_daily_quota
from src.matcher.eligibility import check_eligibility
from src.matcher.profile import Profile
from src.rate_limit import RateLimiter, limits_for
from src.untrusted_text import DATA_RULE, as_data, strip_injection

logger = logging.getLogger(__name__)

_TRANSPORT_ERRORS = TRANSPORT_ERRORS

_client: genai.Client | None = None
# Scoring runs in parallel threads: one client and one limiter per model for all of them.
_setup_lock = threading.Lock()


def _get_client() -> genai.Client:
    global _client
    with _setup_lock:
        if _client is None:
            # Without a timeout a call to an overloaded model can wait forever (2026-12-03: every
            # scoring thread hung, the run stalled). A timed-out call counts as busy.
            timeout_ms = int(settings.scoring_request_timeout_s * 1000)
            _client = genai.Client(api_key=settings.gemini_api_key, http_options=types.HttpOptions(timeout=timeout_ms))
        return _client


SCORE_PROMPT = """\
You are a job-matching assistant. Compare the candidate profile with the job posting \
and return a JSON object with exactly these keys:
- "score": integer 0-100 (how well the job matches the candidate)
- "reasons": list of 2-4 short strings explaining the score
- "missing_skills": list of skills the job requires that the candidate lacks
- "rejection_reason": a single short string explaining why the score is not higher (what holds it back)
- "eligibility": one of
    "turkey"             - the job is based in Turkey (onsite, hybrid or remote within Turkey)
    "remote_ok"          - fully remote and the employer hires from Turkey, EMEA, Europe or worldwide
    "relocation_visa"    - outside Turkey and the posting text itself offers visa sponsorship or relocation
                           support (the candidate needing a visa is not enough; company-wide boilerplate
                           such as "may provide visa sponsorship for certain positions" is not an offer)
    "relocation_unclear" - outside Turkey (or remote with an unclear region) and sponsorship is not mentioned
    "not_eligible"       - the candidate cannot take it: remote limited to countries other than Turkey,
                           must already be authorized to work there, no sponsorship, citizens only,
                           security clearance, on-site in a place the Candidate Situation rules out,
                           only accepts people already living in a country other than Turkey, or
                           requires fluency in a language other than English or Turkish (a language
                           named as a plus or as an alternative to English does not count)

Be strict: a generic "software engineer" job with no skill overlap should score below 30.
A perfect match (same stack, same seniority, remote if preferred) should score 85-100.
If eligibility is "not_eligible", the score must be 20 or lower.

## Candidate Profile
{profile}

## Candidate Situation
{situation}

## Job Posting
{data_rule}

{posting}
"""

_MAX_DESCRIPTION = 6000
_FALLBACK_SCORE = {"score": 0, "reasons": ["Failed to parse AI response"], "missing_skills": [], "rejection_reason": "AI response parsing failed", "eligibility": ""}

ELIGIBILITY_VALUES = frozenset({"turkey", "remote_ok", "relocation_visa", "relocation_unclear", "not_eligible"})
_NOT_ELIGIBLE_MAX_SCORE = 20
_DEFAULT_SITUATION = (
    "Lives in Turkey (Turkish citizen). Authorized to work in Turkey only; needs visa sponsorship "
    "elsewhere. Open to fully remote roles that hire from Turkey/EMEA/worldwide, and to relocating "
    "with visa sponsorship to Europe, the UK, the US or Canada."
)


def _build_profile_text(profile: Profile) -> str:
    skills = ", ".join(profile.skills)
    roles = ", ".join(profile.preferred_roles)
    return (
        f"{profile.summary.strip()}\n"
        f"Skills: {skills}\n"
        f"Experience: {profile.experience_years} years\n"
        f"Looking for: {roles}"
    )


def _parse_response(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1]
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()

    result = json.loads(text)
    if isinstance(result, list):
        result = result[0] if result else {}
    eligibility = re.sub(r"[\s-]+", "_", str(result.get("eligibility") or "").strip().lower())
    eligibility = eligibility if eligibility in ELIGIBILITY_VALUES else ""
    score = int(result.get("score", 0))
    if eligibility == "not_eligible":
        score = min(score, _NOT_ELIGIBLE_MAX_SCORE)
    return {
        "score": score,
        "reasons": result.get("reasons", []),
        "missing_skills": result.get("missing_skills", []),
        "rejection_reason": result.get("rejection_reason", ""),
        "eligibility": eligibility,
    }


class ScoringUnavailable(Exception):
    """No scoring model can answer: every one is out of its daily quota (or this run's share).
    The job stays unscored and is retried on the next run."""


class ScoringBusy(ScoringUnavailable):
    """Every scoring model is busy right now (503 high demand, per-minute 429, network): worth
    waiting a few minutes, unlike a used-up daily quota."""


class DailyShareUsed(Exception):
    """This process already sent the model its share of the daily free quota."""


# Waits before the 2nd and 3rd round over the models when every one of them was busy.
_RETRY_DELAYS_S = (10.0, 30.0)
_TRANSIENT_CODES = frozenset({408, 429, 500, 502, 503, 504})
# A per-minute 429 that does not say how long to wait: the quota window is one minute.
DEFAULT_RETRY_AFTER_S = 60.0
_MAX_RETRY_AFTER_S = 120.0
_RETRY_IN = re.compile(r"(?i)retry in ([0-9.]+)s|retryDelay\W+([0-9.]+)s")


_is_daily_quota = is_daily_quota


def _should_retry(err: APIError) -> bool:
    busy = isinstance(err, ServerError) or err.code in _TRANSIENT_CODES
    return busy and not _is_daily_quota(err)


def retry_after(err: APIError) -> float:
    """Seconds Google asks us to wait ("Please retry in 54.7s" / RetryInfo), capped."""
    match = _RETRY_IN.search(f"{err.message} {err.details}")
    if not match:
        return DEFAULT_RETRY_AFTER_S
    return min(float(match.group(1) or match.group(2)), _MAX_RETRY_AFTER_S)


_limiters: dict[str, RateLimiter] = {}


def _limiter(model: str) -> RateLimiter:
    with _setup_lock:
        if model not in _limiters:
            limits = limits_for(model, settings.model_rate_limits, settings.default_rate_limit)
            _limiters[model] = RateLimiter(limits)
        return _limiters[model]


def _estimate_tokens(text: str) -> int:
    # ~4 characters per token for English; 3.5 errs on the safe side for Gemma's 16K TPM.
    return int(len(text) / 3.5) + 1


def scoring_models() -> list[str]:
    """Primary model first, then the fallbacks, without duplicates or blanks."""
    names = [settings.gemini_model, *settings.gemini_fallback_models.split(",")]
    return list(dict.fromkeys(n.strip() for n in names if n.strip()))


def reserve_models() -> list[str]:
    """Models asked only when no scoring model can answer; never one of the scoring models."""
    regular = set(scoring_models())
    names = (n.strip() for n in settings.gemini_reserve_models.split(","))
    return [n for n in dict.fromkeys(names) if n and n not in regular]


def _models_by_wait(tokens: int, among: list[str] | None = None) -> list[str]:
    """Scoring models, the one free soonest first; between free ones, the one with fewer tokens
    booked this minute (ties keep the configured order). Each model has its own per-minute
    quota, so parallel scoring spreads over all of them."""
    models = scoring_models() if among is None else among
    return sorted(models, key=lambda m: (_limiter(m).delay_for(tokens), _limiter(m).booked_tokens()))


def _generate(client: genai.Client, model: str, prompt: str, sleep: Callable[[float], None]) -> str:
    """One call to one model, paced to its free-tier limits.

    Raises DailyShareUsed when this run used the model's share, or the API / network error. A
    daily-quota 429 stops the model for the rest of the run; a per-minute 429 rests it for as
    long as Google asks.
    """
    limiter, tokens = _limiter(model), _estimate_tokens(prompt)
    if limiter.daily_share_used():
        raise DailyShareUsed(model)
    wait = limiter.reserve(tokens)
    if wait > 0:
        sleep(wait)
    try:
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
    except APIError as e:
        if _is_daily_quota(e):
            limiter.mark_exhausted()
        elif e.code == 429:
            limiter.pause(retry_after(e))
        raise
    return response.text or ""


def _one_round(
    client: genai.Client, models: list[str], prompt: str, sleep: Callable[[float], None]
) -> tuple[str | None, list[str], Exception | None]:
    """Each model once, the one free soonest first, until one answers.

    Returns (answer or None, models that were only busy, last error).
    """
    busy: list[str] = []
    last_error: Exception | None = None
    for model in _models_by_wait(_estimate_tokens(prompt), models):
        try:
            return _generate(client, model, prompt, sleep), busy, None
        except APIError as e:
            logger.warning("Scoring model %s failed: %s %s", model, e.code, e.status)
            if _should_retry(e):
                busy.append(model)
            last_error = e
        except (DailyShareUsed, *_TRANSPORT_ERRORS) as e:
            logger.warning("Scoring model %s failed: %s", model, type(e).__name__)
            if not isinstance(e, DailyShareUsed):
                busy.append(model)
            last_error = e
    return None, busy, last_error


def _refused(err: Exception | None) -> bool:
    """The request itself was refused (e.g. a 400 for this posting): another model would be too."""
    return isinstance(err, APIError) and not _should_retry(err) and not _is_daily_quota(err)


def _round_with_reserve(
    client: genai.Client, models: list[str], reserve: list[str], prompt: str, sleep: Callable[[float], None]
) -> tuple[str | None, list[str], list[str], Exception | None]:
    """One round over the scoring models, then over the reserve when none of them could answer.

    Returns (answer or None, busy scoring models, busy reserve models, last error).
    """
    text, busy, error = _one_round(client, models, prompt, sleep)
    if text is not None or not reserve or _refused(error):
        return text, busy, [], error
    text, reserve_busy, reserve_error = _one_round(client, reserve, prompt, sleep)
    return text, busy, reserve_busy, reserve_error or error


def _ask_models(client: genai.Client, prompt: str, sleep: Callable[[float], None]) -> str:
    """The first answer from any scoring model. A busy model hands the job to the next one at
    once, and the reserve models answer when no scoring model can; only when every model was
    busy is there a wait (10 s, then 30 s) before another round.

    Raises ScoringBusy when they stay busy, ScoringUnavailable when none has quota left, and
    the APIError itself when every model refused the request (e.g. a 400 for this posting).
    """
    models, reserve = scoring_models(), reserve_models()
    for delay in (*_RETRY_DELAYS_S, None):
        text, busy, reserve_busy, last_error = _round_with_reserve(client, models, reserve, prompt, sleep)
        if text is not None:
            return text
        if not busy and not reserve_busy:
            break
        if delay is None:
            raise ScoringBusy(_describe(last_error))
        logger.warning("Every scoring model is busy, next round in %.0fs", delay)
        sleep(delay)
        models, reserve = busy, reserve_busy
    if isinstance(last_error, APIError) and not _should_retry(last_error) and not _is_daily_quota(last_error):
        raise last_error
    raise ScoringUnavailable(_describe(last_error))


def _describe(err: Exception | None) -> str:
    if isinstance(err, APIError):
        return f"{err.code} {err.status}: {err.message}"[:300]
    return f"{type(err).__name__}: {err}"[:300] if err else "no scoring model configured"


def _api_error_score(err: APIError) -> dict:
    reason = f"API error: {err.code} {err.message}"[:200]
    return {"score": 0, "reasons": [reason], "missing_skills": [], "rejection_reason": reason, "eligibility": ""}


def build_score_prompt(
    profile: Profile, title: str, company: str, location: str, description: str | None,
) -> tuple[str, list[str]]:
    """The scoring prompt, with the posting as tagged data, and the description lines removed from it."""
    kept, removed = strip_injection(description)
    posting = (f"Title: {title}\nCompany: {company}\nLocation: {location}\n"
               f"Description:\n{kept[:_MAX_DESCRIPTION]}")
    prompt = SCORE_PROMPT.format(
        profile=_build_profile_text(profile),
        situation=(profile.situation or _DEFAULT_SITUATION).strip(),
        data_rule=DATA_RULE,
        posting=as_data("job_posting", posting),
    )
    return prompt, removed


def score_job(
    profile: Profile,
    title: str,
    company: str,
    location: str,
    description: str,
    *,
    source: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Score a single job against the profile. Returns parsed JSON.

    Raises ScoringBusy when every scoring model stays busy, ScoringUnavailable when none has
    quota left.
    """
    client = _get_client()
    prompt, removed = build_score_prompt(profile, title, company, location, description)
    if removed:
        logger.info("Scoring: removed %d line(s) aimed at a model from %s @ %s", len(removed), title, company)

    try:
        text = _ask_models(client, prompt, sleep)
    except APIError as e:
        # Refused by every model (e.g. a 400 for blocked content): about this posting, not the service.
        return _api_error_score(e)
    try:
        result = _parse_response(text)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as e:
        logger.error("Failed to parse AI response: %s", e)
        return {**_FALLBACK_SCORE}
    eligibility, score = check_eligibility(result["eligibility"], result["score"], description or "",
                                           max_score=_NOT_ELIGIBLE_MAX_SCORE, title=title, source=source)
    return {**result, "eligibility": eligibility, "score": score}
