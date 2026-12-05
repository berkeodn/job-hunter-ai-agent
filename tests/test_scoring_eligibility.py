import json

from src.matcher.gemini import _parse_response


def test_eligibility_is_parsed() -> None:
    out = _parse_response(json.dumps({"score": 80, "reasons": ["a"], "missing_skills": [], "eligibility": "remote_ok"}))
    assert out["eligibility"] == "remote_ok"
    assert out["score"] == 80


def test_not_eligible_caps_score() -> None:
    out = _parse_response(json.dumps({"score": 90, "reasons": [], "missing_skills": [], "eligibility": "not_eligible"}))
    assert out["score"] == 20


def test_unknown_eligibility_becomes_empty() -> None:
    out = _parse_response(json.dumps({"score": 50, "eligibility": "maybe"}))
    assert out["eligibility"] == ""


def test_loose_eligibility_label_is_normalized() -> None:
    assert _parse_response(json.dumps({"score": 50, "eligibility": "Remote-OK"}))["eligibility"] == "remote_ok"
    assert _parse_response(json.dumps({"score": 50, "eligibility": "relocation visa"}))["eligibility"] == "relocation_visa"
