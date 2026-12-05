"""The provider probe: what each candidate model can do for the agent (no real provider called)."""

import asyncio
import json
import struct
import zlib

import httpx

from src import llm_probe as lp
from src.llm_probe_step import EXPECTED_INDEX, agent_step_body, picks_expected

STEPS = {f"agent_step{n}" for n in range(1, lp.AGENT_STEP_RUNS + 1)}

KEY = "nvapi-test-secret"


def _answer(content: str | None = None, tool: tuple[str, str] | None = None, prompt_tokens: int = 10) -> dict:
    message: dict = {"role": "assistant", "content": content}
    if tool:
        message["tool_calls"] = [{"type": "function", "function": {"name": tool[0], "arguments": tool[1]}}]
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 3}}


def _run(model: str, reply) -> list[lp.CheckResult]:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        body = json.loads(request.content)
        seen.append(body)
        return reply(body)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await lp.probe_model(client, lp.NVIDIA_URL, KEY, model)

    return asyncio.run(go())


def _by_name(results: list[lp.CheckResult]) -> dict[str, lp.CheckResult]:
    return {r.check: r for r in results}


def _step_reply(index: int) -> str:
    return json.dumps({"thinking": "t", "evaluation_previous_goal": "e", "memory": "m", "next_goal": "g",
                       "action": [{"name": "click", "index": index}]})


def _is_agent_step(body: dict) -> bool:
    return (body.get("response_format") or {}).get("json_schema", {}).get("name") == "agent_step"


def _good(body: dict) -> httpx.Response:
    """A model that does everything right."""
    if _is_agent_step(body):
        return httpx.Response(200, json=_answer(_step_reply(EXPECTED_INDEX), prompt_tokens=15_000))
    if body.get("tools"):
        return httpx.Response(200, json=_answer(tool=("click_element", '{"index": 7}')))
    if body.get("response_format"):
        return httpx.Response(200, json=_answer('{"action": "click", "index": 7}'))
    text = json.dumps(body["messages"])
    if "image_url" in text:
        return httpx.Response(200, json=_answer("Red."))
    if lp.NEEDLE in text:
        return httpx.Response(200, json=_answer("The code is 4721.", prompt_tokens=25_300))
    return httpx.Response(200, json=_answer("OK"))


def test_a_capable_model_passes_every_check() -> None:
    results = _by_name(_run("nvidia/good", _good))
    assert set(results) == {"chat", "tools", "json_schema", "json_object", "vision", "big_prompt"} | STEPS
    assert all(r.ok for r in results.values()), results
    assert results["big_prompt"].prompt_tokens == 25_300


def test_a_wrong_tool_call_or_bad_json_fails_its_check() -> None:
    def sloppy(body: dict) -> httpx.Response:
        if body.get("tools"):
            return httpx.Response(200, json=_answer("I would click element 7"))       # no tool call
        if body.get("response_format"):
            return httpx.Response(200, json=_answer("Sure! {action: click}"))        # not JSON
        return _good(body)

    results = _by_name(_run("nvidia/sloppy", sloppy))
    assert not results["tools"].ok and not results["json_schema"].ok and not results["json_object"].ok
    assert results["chat"].ok


def test_http_errors_are_reported_without_the_key() -> None:
    def refuses(body: dict) -> httpx.Response:
        if "image_url" in json.dumps(body["messages"]):
            return httpx.Response(400, json={"error": {"message": "model does not support image input"}})
        return httpx.Response(404, json={"detail": f"Function not found for account (key {KEY})"})

    results = _by_name(_run("nvidia/missing", refuses))
    assert not any(r.ok for r in results.values())
    assert results["vision"].status == 400 and "image input" in results["vision"].note
    assert results["chat"].status == 404
    assert all(KEY not in r.note for r in results.values())


def test_the_test_image_is_a_valid_red_png() -> None:
    png = lp.red_png()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (64, 64)
    idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
    first_row = zlib.decompress(idat)[:7]
    assert first_row == b"\x00\xff\x00\x00\xff\x00\x00"       # filter byte, then red pixels


def test_the_big_prompt_is_about_an_agent_steps_size_with_the_needle_inside() -> None:
    text = lp.big_prompt()
    assert lp.NEEDLE in text and 70_000 < len(text) < 110_000            # ~20-27K tokens
    assert text.index(lp.NEEDLE) > len(text) // 3


def test_the_report_has_one_line_per_check_and_never_the_key() -> None:
    results = [lp.CheckResult("nvidia/x", "chat", True, 200, 1.2, 15, "OK"),
               lp.CheckResult("nvidia/x", "tools", False, 404, 0.3, None, "not found")]
    report = lp.format_report(results)
    assert "nvidia/x" in report and "chat" in report and "PASS" in report and "FAIL" in report
    assert KEY not in report


def test_without_a_key_the_probe_stops(monkeypatch, capsys) -> None:
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    assert lp.main(["llm_probe"]) == 2
    assert "NVIDIA_API_KEY" in capsys.readouterr().out


def test_each_result_is_reported_as_soon_as_it_is_in() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return _good(json.loads(request.content))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await lp.probe_model(client, lp.NVIDIA_URL, KEY, "nvidia/good", lambda r: seen.append(r.check))

    results = asyncio.run(go())
    assert seen == [r.check for r in results] and len(seen) == 6 + lp.AGENT_STEP_RUNS


def test_agent_steps_are_screenshot_and_page_sized_and_answered_as_json() -> None:
    body = agent_step_body("data:image/png;base64,AAAA")
    text = json.dumps(body)
    assert 48_000 < len(text) < 80_000  # ~12-20K tokens, like a real step
    assert "image_url" in text and body["response_format"]["type"] == "json_schema"
    assert str(EXPECTED_INDEX) in text


def test_an_agent_step_passes_only_on_a_click_of_the_right_radio() -> None:
    assert picks_expected({"content": _step_reply(EXPECTED_INDEX)})
    assert not picks_expected({"content": _step_reply(EXPECTED_INDEX - 1)})     # "Yes"
    assert not picks_expected({"content": "I would click No"})
    assert not picks_expected({"content": None})


def test_output_tokens_are_recorded() -> None:
    results = _by_name(_run("nvidia/good", _good))
    assert results["agent_step1"].output_tokens == 3 and results["agent_step1"].prompt_tokens == 15_000


def test_the_summary_puts_models_that_click_right_first_with_their_times() -> None:
    def wrong(body: dict) -> httpx.Response:
        if _is_agent_step(body):
            return httpx.Response(200, json=_answer(_step_reply(1)))
        return httpx.Response(503, text="overloaded")

    lines = lp.summarize(_run("nvidia/wrong", wrong) + _run("nvidia/good", _good)).splitlines()
    assert lines[0].startswith("nvidia/good") and f"steps right {lp.AGENT_STEP_RUNS}/{lp.AGENT_STEP_RUNS}" in lines[0]
    assert "median" in lines[0] and "basics 6/6" in lines[0]
    assert lines[1].startswith("nvidia/wrong") and "steps right 0/" in lines[1] and "failed: chat" in lines[1]


def test_the_pacer_spaces_request_starts() -> None:
    import time

    pacer = lp.Pacer(0.05)
    starts: list[float] = []

    async def go():
        async def one():
            await pacer.wait()
            starts.append(time.monotonic())
        await asyncio.gather(*(one() for _ in range(3)))

    asyncio.run(go())
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert all(g >= 0.045 for g in gaps), gaps


def test_the_catalog_is_listed_or_skipped_on_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [{"id": "z/b"}, {"id": "a/c"}]})

    async def go(h):
        async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as client:
            return await lp.catalog_ids(client, lp.NVIDIA_URL, KEY)

    assert asyncio.run(go(handler)) == ["a/c", "z/b"]
    assert asyncio.run(go(lambda r: httpx.Response(500))) == []
