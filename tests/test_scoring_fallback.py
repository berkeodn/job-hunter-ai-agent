"""Scoring keeps working when the free model is busy, and leaves jobs unscored when nothing answers."""

import json
from types import SimpleNamespace

import pytest
from google.genai.errors import ClientError, ServerError

from src.matcher import gemini
from src.matcher.profile import Profile

GOOD = json.dumps({"score": 77, "reasons": ["ok"], "missing_skills": [], "eligibility": "turkey"})


def _server_error() -> ServerError:
    return ServerError(503, {"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}})


def _daily_quota() -> ClientError:
    details = {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED",
                         "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}
    return ClientError(429, details)


def _per_minute_quota() -> ClientError:
    message = ("You exceeded your current quota. Quota exceeded for metric: "
               "generate_content_free_tier_input_token_count, limit: 16000. Please retry in 54.708271681s.")
    details = {"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED",
                         "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "54s"}]}}
    return ClientError(429, details)


def _bad_request() -> ClientError:
    return ClientError(400, {"error": {"code": 400, "message": "Invalid argument", "status": "INVALID_ARGUMENT"}})


class FakeClient:
    """Answers per model from a script: an exception to raise or a text to return."""

    def __init__(self, script: dict[str, list]) -> None:
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[str] = []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, model: str, contents: str, config: dict):
        self.calls.append(model)
        outcome = self.script[model].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(text=outcome)


@pytest.fixture
def profile() -> Profile:
    return Profile(summary="Data engineer", skills=["python"], preferred_roles=["data engineer"])


@pytest.fixture
def models(monkeypatch):
    monkeypatch.setattr(gemini.settings, "gemini_model", "gemma-a")
    monkeypatch.setattr(gemini.settings, "gemini_fallback_models", "gemma-b, gemma-a ,")
    roomy = {"rpm": 1000, "tpm": 0, "rpd": 100_000}
    monkeypatch.setattr(gemini.settings, "model_rate_limits", {"gemma-a": roomy, "gemma-b": roomy, "flash-r": roomy})
    monkeypatch.setattr(gemini.settings, "gemini_reserve_models", "")
    monkeypatch.setattr(gemini, "_limiters", {})


@pytest.fixture
def reserve(monkeypatch, models):
    monkeypatch.setattr(gemini.settings, "gemini_reserve_models", "flash-r, gemma-a")


def _score(monkeypatch, client: FakeClient, profile: Profile) -> dict:
    monkeypatch.setattr(gemini, "_get_client", lambda: client)
    sleeps: list[float] = []
    out = gemini.score_job(profile, "Data Engineer", "C", "Istanbul", "desc", sleep=sleeps.append)
    out["_sleeps"] = sleeps
    return out


def test_scoring_models_dedupes_and_orders(models) -> None:
    assert gemini.scoring_models() == ["gemma-a", "gemma-b"]


def test_busy_model_hands_the_job_to_the_other_model_without_waiting(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_server_error()], "gemma-b": [GOOD]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 77
    assert client.calls == ["gemma-a", "gemma-b"]
    assert out["_sleeps"] == []


def test_waits_only_when_every_model_is_busy(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_server_error(), GOOD], "gemma-b": [_server_error()]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 77
    assert client.calls == ["gemma-a", "gemma-b", "gemma-a"]
    assert out["_sleeps"] == [10.0]


def test_daily_quota_stops_the_model_for_the_rest_of_the_run(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_daily_quota()], "gemma-b": [GOOD, GOOD]})
    _score(monkeypatch, client, profile)
    _score(monkeypatch, client, profile)
    assert client.calls == ["gemma-a", "gemma-b", "gemma-b"]          # no second call to gemma-a


def test_per_minute_quota_rests_the_model_for_the_delay_google_asks(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_per_minute_quota()], "gemma-b": [GOOD, GOOD]})
    first = _score(monkeypatch, client, profile)
    second = _score(monkeypatch, client, profile)
    assert client.calls == ["gemma-a", "gemma-b", "gemma-b"]          # gemma-a waits out its minute
    assert first["_sleeps"] == second["_sleeps"] == []
    assert 50 < gemini._limiter("gemma-a").delay_for(0) <= 55


def test_retry_after_reads_googles_delay() -> None:
    assert 54 <= gemini.retry_after(_per_minute_quota()) <= 55
    assert gemini.retry_after(_server_error()) == gemini.DEFAULT_RETRY_AFTER_S


def test_daily_quota_moves_to_fallback_without_waiting(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_daily_quota()], "gemma-b": [GOOD]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 77
    assert client.calls == ["gemma-a", "gemma-b"]
    assert out["_sleeps"] == []


def test_all_models_busy_raises_busy(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_server_error()] * 3, "gemma-b": [_server_error()] * 3})
    with pytest.raises(gemini.ScoringBusy):
        _score(monkeypatch, client, profile)
    assert client.calls == ["gemma-a", "gemma-b"] * 3


def test_bad_request_on_every_model_scores_zero(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_bad_request()], "gemma-b": [_bad_request()]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 0
    assert "400" in out["rejection_reason"]


def test_empty_response_uses_fallback_score(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [None]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 0
    assert out["reasons"] == ["Failed to parse AI response"]


def test_connection_error_moves_to_fallback(monkeypatch, models, profile) -> None:
    import httpx

    client = FakeClient({"gemma-a": [httpx.ConnectError("boom")], "gemma-b": [GOOD]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 77


def test_calls_are_paced_to_the_model_rpm(monkeypatch, models, profile) -> None:
    monkeypatch.setattr(gemini.settings, "gemini_fallback_models", "")
    monkeypatch.setattr(gemini.settings, "model_rate_limits", {"gemma-a": {"rpm": 2, "tpm": 0, "rpd": 1000}})
    monkeypatch.setattr(gemini, "_limiters", {})
    client = FakeClient({"gemma-a": [GOOD, GOOD]})
    monkeypatch.setattr(gemini, "_get_client", lambda: client)
    sleeps: list[float] = []
    gemini.score_job(profile, "Data Engineer", "C", "Istanbul", "desc", sleep=sleeps.append)
    gemini.score_job(profile, "Data Engineer", "C", "Istanbul", "desc", sleep=sleeps.append)
    assert len(sleeps) == 1 and 55 < sleeps[0] <= 60       # rpm 2 * 0.9 -> 1 per minute


def test_daily_share_moves_to_fallback(monkeypatch, models, profile) -> None:
    monkeypatch.setattr(gemini.settings, "model_rate_limits", {
        "gemma-a": {"rpm": 1000, "tpm": 0, "rpd": 2}, "gemma-b": {"rpm": 1000, "tpm": 0, "rpd": 1000}})
    monkeypatch.setattr(gemini, "_limiters", {})
    client = FakeClient({"gemma-a": [GOOD], "gemma-b": [GOOD]})
    monkeypatch.setattr(gemini, "_get_client", lambda: client)
    gemini.score_job(profile, "T", "C", "L", "d", sleep=lambda _: None)   # gemma-a: 1 of its 1-call share
    gemini.score_job(profile, "T", "C", "L", "d", sleep=lambda _: None)   # share used -> gemma-b
    assert client.calls == ["gemma-a", "gemma-b"]


def test_a_model_that_must_wait_hands_the_job_to_a_free_one(monkeypatch, models, profile) -> None:
    # Both Gemma models have their own per-minute quota: parallel scoring uses both.
    monkeypatch.setattr(gemini.settings, "model_rate_limits", {
        "gemma-a": {"rpm": 2, "tpm": 0, "rpd": 1000}, "gemma-b": {"rpm": 1000, "tpm": 0, "rpd": 1000}})
    monkeypatch.setattr(gemini, "_limiters", {})
    client = FakeClient({"gemma-a": [GOOD], "gemma-b": [GOOD]})
    monkeypatch.setattr(gemini, "_get_client", lambda: client)
    sleeps: list[float] = []
    gemini.score_job(profile, "T", "C", "L", "d", sleep=sleeps.append)
    gemini.score_job(profile, "T", "C", "L", "d", sleep=sleeps.append)
    assert client.calls == ["gemma-a", "gemma-b"] and sleeps == []


def test_parallel_jobs_spread_over_both_models(monkeypatch, models, profile) -> None:
    # Both free: the one with fewer tokens booked this minute gets the next job.
    client = FakeClient({"gemma-a": [GOOD], "gemma-b": [GOOD]})
    _score(monkeypatch, client, profile)
    _score(monkeypatch, client, profile)
    assert client.calls == ["gemma-a", "gemma-b"]


def test_every_model_out_of_quota_is_not_busy(monkeypatch, models, profile) -> None:
    client = FakeClient({"gemma-a": [_daily_quota()], "gemma-b": [_daily_quota()]})
    with pytest.raises(gemini.ScoringUnavailable) as caught:
        _score(monkeypatch, client, profile)
    assert not isinstance(caught.value, gemini.ScoringBusy)       # waiting will not help today


def test_reserve_model_is_not_a_scoring_model(reserve) -> None:
    assert gemini.scoring_models() == ["gemma-a", "gemma-b"]
    assert gemini.reserve_models() == ["flash-r"]          # a scoring model is never its own reserve


def test_reserve_model_answers_when_every_scoring_model_is_busy(monkeypatch, reserve, profile) -> None:
    client = FakeClient({"gemma-a": [_server_error()], "gemma-b": [_server_error()], "flash-r": [GOOD]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 77
    assert client.calls == ["gemma-a", "gemma-b", "flash-r"]
    assert out["_sleeps"] == []


def test_reserve_model_is_left_alone_while_a_scoring_model_answers(monkeypatch, reserve, profile) -> None:
    client = FakeClient({"gemma-a": [_server_error(), GOOD], "gemma-b": [GOOD], "flash-r": []})
    _score(monkeypatch, client, profile)
    _score(monkeypatch, client, profile)
    assert "flash-r" not in client.calls


def test_reserve_model_takes_over_when_the_scoring_models_are_out_of_quota(monkeypatch, reserve, profile) -> None:
    client = FakeClient({"gemma-a": [_daily_quota()], "gemma-b": [_daily_quota()], "flash-r": [GOOD]})
    assert _score(monkeypatch, client, profile)["score"] == 77


def test_busy_reserve_still_ends_in_busy(monkeypatch, reserve, profile) -> None:
    busy = [_server_error()] * 3
    client = FakeClient({"gemma-a": list(busy), "gemma-b": list(busy), "flash-r": list(busy)})
    with pytest.raises(gemini.ScoringBusy):
        _score(monkeypatch, client, profile)
    assert client.calls == ["gemma-a", "gemma-b", "flash-r"] * 3


def test_a_posting_every_scoring_model_refuses_skips_the_reserve(monkeypatch, reserve, profile) -> None:
    client = FakeClient({"gemma-a": [_bad_request()], "gemma-b": [_bad_request()], "flash-r": []})
    assert _score(monkeypatch, client, profile)["score"] == 0
    assert "flash-r" not in client.calls


def test_scoring_calls_give_up_after_the_request_timeout(monkeypatch) -> None:
    made: list[dict] = []
    monkeypatch.setattr(gemini.settings, "scoring_request_timeout_s", 90)
    monkeypatch.setattr(gemini, "_client", None)
    monkeypatch.setattr(gemini.genai, "Client", lambda **kwargs: made.append(kwargs) or object())
    gemini._get_client()
    assert made[0]["http_options"].timeout == 90_000          # milliseconds: a hung call ends


def test_a_timed_out_call_hands_the_job_to_the_other_model(monkeypatch, models, profile) -> None:
    import httpx

    client = FakeClient({"gemma-a": [httpx.ReadTimeout("no answer")], "gemma-b": [GOOD]})
    out = _score(monkeypatch, client, profile)
    assert out["score"] == 77 and out["_sleeps"] == []
