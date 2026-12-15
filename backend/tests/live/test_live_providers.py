"""LIVE LLM provider smoke tests. Skipped unless explicitly enabled; never run in CI.

    WARDEN_LIVE_LLM=1 pytest tests/live/test_live_providers.py -q -s

Each provider is called once with a tiny, non-sensitive prompt (no repo content). A provider
whose key is missing (or whose Ollama server is down) is skipped, not failed. These calls use
your real free-tier quota, so run them deliberately. They confirm the things the offline suite
cannot: the default model id exists, streaming works, usage is reported, and json_mode is honoured.
"""
from __future__ import annotations

import json
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("WARDEN_LIVE_LLM") != "1",
    reason="live LLM smoke tests: set WARDEN_LIVE_LLM=1",
)

PROVIDERS = ["ollama", "groq", "gemini", "anthropic"]
SYSTEM = "You are a terse assistant."


def _provider(name: str):
    from app.services.llm_router import build_provider

    p = build_provider(name)
    if p is None or not getattr(p, "configured", False):
        pytest.skip(f"{name}: not configured (missing key)")
    return p


def _call(p, fn):
    from app.services.llm import LLMError

    try:
        return fn()
    except LLMError as e:
        if getattr(e, "kind", "") in ("connection", "unavailable") and p.spec.name == "ollama":
            pytest.skip("ollama: server not reachable")
        raise


@pytest.mark.parametrize("name", PROVIDERS)
def test_plain_completion(name):
    p = _provider(name)
    out = _call(p, lambda: p.complete(
        SYSTEM, [{"role": "user", "content": "Reply with the single word: pong"}], max_tokens=64))
    assert "pong" in out.text.lower(), f"{name} ({p.name}) answered {out.text!r}"
    assert out.usage.output_tokens > 0, f"{name} reported no output usage"


@pytest.mark.parametrize("name", PROVIDERS)
def test_streams_deltas(name):
    p = _provider(name)
    from app.services.llm import TextDelta

    events = _call(p, lambda: list(p.stream(
        SYSTEM, [{"role": "user", "content": "Count from 1 to 5 separated by spaces."}],
        max_tokens=64)))
    assert any(isinstance(e, TextDelta) for e in events), f"{name}: no streamed deltas"


@pytest.mark.parametrize("name", PROVIDERS)
def test_json_mode_returns_parseable_json(name):
    """The agent loop needs one strict JSON object per step (no code fences)."""
    p = _provider(name)
    out = _call(p, lambda: p.complete(
        'Return only a JSON object, no prose: {"final": "<short answer>"}',
        [{"role": "user", "content": "Say hello."}], max_tokens=128, json_mode=True))
    text = out.text.strip()
    assert not text.startswith("```"), f"{name} wrapped JSON in a code fence: {text[:80]!r}"
    assert "final" in json.loads(text)
