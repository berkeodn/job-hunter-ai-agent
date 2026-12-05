"""What a candidate model on an OpenAI-compatible provider (NVIDIA's free API) can do for the agent.

`python -m src.llm_probe [model ...]`, with NVIDIA_API_KEY set; run by the "LLM provider probe"
workflow on GitHub's machines. For each model it checks a plain answer, a tool call, JSON output
(json_schema and json_object), image input, a prompt the size of one agent step (~25K tokens)
with a fact hidden in it, and AGENT_STEP_RUNS synthetic agent steps (llm_probe_step: page, screenshot,
JSON answer) timed one by one. Prompts are synthetic: no personal data and no job is sent. Prints one
line per check with time and tokens, then a line per model; the key is never printed.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import struct
import sys
import time
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from statistics import median
from typing import Any

import httpx

from src.llm_probe_step import agent_step_body, picks_expected

logger = logging.getLogger(__name__)

NVIDIA_URL = "https://integrate.api.nvidia.com/v1"
# NVIDIA's live catalog on 2026-12-04, chat models that may read a screenshot; the list changes every few
# weeks. Left out: nemotron-3-ultra (no image input, the agent sends a screenshot each step), the code
# model starcoder2 and gemma-3-4b-it (too small to follow the task).
CANDIDATES = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "z-ai/glm-5.3-flash",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-3.5-bolt-e4b",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    "minimaxai/minimax-m3.1-flash",
    "moonshotai/kimi-k3.1-pro",
    "mistralai/mistral-large-4-1t-a52b",
    "stepfun-ai/step-5-preview",
    "thinkingmachines/inkling-2-small",
    "google/gemma-3-12b-it",
    "poolside/laguna-xs-2.1",
    "nvidia/cosmos-reason2-8b",
)
AGENT_STEP_RUNS = 3
# Requests start at most this often across all models: NVIDIA allows ~40 a minute per account.
_MIN_GAP_S = 2.0
NEEDLE = "The secret code is 4721."
_TIMEOUT_S = 120.0
_MAX_TOKENS = 2048  # thinking models spend some of it before the answer
_NOTE_CHARS = 160
_TOOL = {
    "type": "function",
    "function": {
        "name": "click_element",
        "description": "Click the page element with this index.",
        "parameters": {"type": "object", "properties": {"index": {"type": "integer"}}, "required": ["index"]},
    },
}
_STEP_SCHEMA = {
    "type": "object",
    "properties": {"action": {"type": "string"}, "index": {"type": "integer"}},
    "required": ["action", "index"],
}


@dataclass(frozen=True)
class CheckResult:
    model: str
    check: str
    ok: bool
    status: int | None
    seconds: float
    prompt_tokens: int | None
    note: str
    output_tokens: int | None = None


def red_png(size: int = 64) -> bytes:
    """A solid red PNG, built without an imaging library."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = b"\x00" + b"\xff\x00\x00" * size
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(row * size))
            + chunk(b"IEND", b""))


def big_prompt(lines: int = 1000) -> str:
    """About as long as one agent step (~25K tokens), with NEEDLE about halfway in."""
    filler = [f"Element [{i}] <div class='field-{i}'> label: Question {i} of the form, value empty </div>"
              for i in range(lines)]
    filler.insert(lines // 2, NEEDLE)
    return "\n".join(filler)


def _bodies(model: str) -> dict[str, tuple[dict, Any]]:
    """Each check's request body and its pass test on the reply message."""
    image = "data:image/png;base64," + base64.b64encode(red_png()).decode()
    user = lambda content: [{"role": "user", "content": content}]  # noqa: E731
    return {
        "chat": ({"messages": user("Reply with exactly: OK")}, lambda m: "OK" in (m.get("content") or "")),
        "tools": ({"messages": user("Click the element with index 7."), "tools": [_TOOL], "tool_choice": "auto"},
                  _clicked_seven),
        "json_schema": ({"messages": user("Click element 7. Answer as JSON with action and index."),
                         "response_format": {"type": "json_schema",
                                             "json_schema": {"name": "step", "schema": _STEP_SCHEMA}}},
                        _json_seven),
        "json_object": ({"messages": user("Click element 7. Answer only with a JSON object with keys action and "
                                          "index."), "response_format": {"type": "json_object"}}, _json_seven),
        "vision": ({"messages": user([{"type": "text", "text": "What single colour fills this image? One word."},
                                      {"type": "image_url", "image_url": {"url": image}}])},
                   lambda m: "red" in (m.get("content") or "").lower()),
        "big_prompt": ({"messages": user(big_prompt() + "\n\nWhat is the secret code? Answer with the number.")},
                       lambda m: "4721" in (m.get("content") or "")),
        **{f"agent_step{n}": (agent_step_body(_screenshot_url()), picks_expected)
           for n in range(1, AGENT_STEP_RUNS + 1)},
    }


@lru_cache(maxsize=1)
def _screenshot_url() -> str:
    """A screenshot-sized image (browser-use sends one with every step)."""
    return "data:image/png;base64," + base64.b64encode(red_png(1024)).decode()


class Pacer:
    """Spaces request starts at least `gap_s` apart, across every model probed at once."""

    def __init__(self, gap_s: float) -> None:
        self._gap_s = gap_s
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        async with self._lock:
            delay = self._next - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next = time.monotonic() + self._gap_s


def _clicked_seven(message: dict) -> bool:
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        try:
            if function.get("name") == "click_element" and json.loads(function.get("arguments") or "{}") \
                    .get("index") == 7:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _json_seven(message: dict) -> bool:
    try:
        return json.loads((message.get("content") or "").strip()).get("index") == 7
    except (AttributeError, TypeError, ValueError):
        return False


# NVIDIA's 404 names the caller's account ("Not found for account 'CjZ5...'"): not for a public log.
_ACCOUNT = re.compile(r"(account\s*')[^']*(')", re.IGNORECASE)


def _short(text: str, key: str) -> str:
    return " ".join(_ACCOUNT.sub(r"\1***\2", text.replace(key, "***")).split())[:_NOTE_CHARS]


async def _check(client: httpx.AsyncClient, url: str, key: str, model: str, name: str, body: dict,
                 passes: Any) -> CheckResult:
    started = time.monotonic()
    try:
        response = await client.post(f"{url}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                     json={"model": model, "max_tokens": _MAX_TOKENS, **body}, timeout=_TIMEOUT_S)
    except httpx.HTTPError as exc:
        return CheckResult(model, name, False, None, time.monotonic() - started, None, type(exc).__name__)
    seconds = time.monotonic() - started
    if response.status_code != 200:
        return CheckResult(model, name, False, response.status_code, seconds, None, _short(response.text, key))
    try:
        data = response.json()
        message = data["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        return CheckResult(model, name, False, 200, seconds, None, _short(response.text, key))
    usage = data.get("usage") or {}
    shown = message.get("content") or json.dumps(message.get("tool_calls") or "")
    return CheckResult(model, name, bool(passes(message)), 200, seconds, usage.get("prompt_tokens"),
                       _short(str(shown), key), usage.get("completion_tokens"))


async def probe_model(client: httpx.AsyncClient, url: str, key: str, model: str,
                      report: Callable[[CheckResult], None] | None = None,
                      pace: Callable[[], Awaitable[None]] | None = None) -> list[CheckResult]:
    """Every check on one model, one after another; `report` sees each result as soon as it is in,
    `pace` is awaited before each request."""
    results = []
    for name, (body, passes) in _bodies(model).items():
        if pace:
            await pace()
        result = await _check(client, url, key, model, name, body, passes)
        if report:
            report(result)
        results.append(result)
    return results


def format_report(results: list[CheckResult]) -> str:
    lines = []
    for r in results:
        tokens = f"{r.prompt_tokens} tok" if r.prompt_tokens else "-"
        out = f"out {r.output_tokens}" if r.output_tokens else "-"
        lines.append(f"{r.model:45} {r.check:12} {'PASS' if r.ok else 'FAIL'} {str(r.status or '-'):>4} "
                     f"{r.seconds:6.1f}s {tokens:>10} {out:>9}  {r.note}")
    return "\n".join(lines)


def summarize(results: list[CheckResult]) -> str:
    """One line per model, best first: agent steps right, their median and slowest time, the basic checks."""
    rows = []
    for model in dict.fromkeys(r.model for r in results):
        mine = [r for r in results if r.model == model]
        steps = [r for r in mine if r.check.startswith("agent_step")]
        basics = [r for r in mine if not r.check.startswith("agent_step")]
        answered = [r for r in steps if r.status == 200]
        secs = [r.seconds for r in answered]
        outs = [r.output_tokens for r in answered if r.output_tokens]
        right = sum(r.ok for r in steps)
        line = (f"{model:45} steps right {right}/{len(steps)}  "
                + (f"median {median(secs):5.1f}s  max {max(secs):5.1f}s  " if secs else "no answer         ")
                + (f"out {round(median(outs)):5} tok  " if outs else "")
                + f"basics {sum(r.ok for r in basics)}/{len(basics)}"
                + ("" if all(r.ok for r in basics) else
                   " (failed: " + ", ".join(r.check for r in basics if not r.ok) + ")"))
        rows.append((-right, median(secs) if secs else float("inf"), line))
    return "\n".join(line for *_, line in sorted(rows))


def _print_line(result: CheckResult) -> None:
    print(format_report([result]), flush=True)


async def catalog_ids(client: httpx.AsyncClient, url: str, key: str) -> list[str]:
    """Every model id in the provider's live catalog, or [] when it cannot be read (catalog is not free list)."""
    try:
        response = await client.get(f"{url}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
        response.raise_for_status()
        return sorted(str(m["id"]) for m in response.json().get("data") or [])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        print(f"Catalog not read: {type(exc).__name__}", flush=True)
        return []


async def _probe_all(key: str, models: list[str]) -> list[CheckResult]:
    """The models side by side, request starts paced under NVIDIA's limit, printing as they answer."""
    pacer = Pacer(_MIN_GAP_S)
    async with httpx.AsyncClient() as client:
        catalog = await catalog_ids(client, NVIDIA_URL, key)
        if catalog:
            print(f"Catalog has {len(catalog)} models; not probed: {', '.join(i for i in catalog if i not in models)}",
                  flush=True)
        per_model = await asyncio.gather(*(probe_model(client, NVIDIA_URL, key, model, _print_line, pacer.wait)
                                           for model in models))
        return [result for results in per_model for result in results]


def main(argv: list[str]) -> int:
    key = os.environ.get("NVIDIA_API_KEY", "").strip()
    if not key:
        print("NVIDIA_API_KEY is not set (GitHub secret NVIDIA_API_KEY)")
        return 2
    models = argv[1:] or list(CANDIDATES)
    print(f"Probing {len(models)} models, {_TIMEOUT_S:.0f} s at most per check", flush=True)
    results = asyncio.run(_probe_all(key, models))
    print("\n=== All checks ===\n" + format_report(results), flush=True)
    print("\n=== Per model (best first) ===\n" + summarize(results), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
