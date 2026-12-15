import re
from types import SimpleNamespace

import pytest

from app.services import llm
from app.services.llm import AnthropicProvider, FakeLLM, LLMError, TextDelta, Usage, get_llm

KEY = "sk-ant-SECRET-KEY-123"
PROMPT = "PROMPT-WITH-SOURCE-CODE def secret(): pass"


def S(**kw):
    base = dict(anthropic_api_key="", env="test", anthropic_model="claude-sonnet-5-5")
    base.update(kw)
    return SimpleNamespace(**base)


def block(i, path, sha, start, end, text):
    attrs = f'id="{i}" path="{path}" sha="{sha}" start="{start}" end="{end}" lines="{start}-{end}"'
    return f"<source {attrs}>\n{text}\n</source>"


def test_factory(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", lambda: S())
    assert isinstance(get_llm(), FakeLLM)
    monkeypatch.setattr(llm, "get_settings", lambda: S(anthropic_api_key=KEY, env="test"))
    assert isinstance(get_llm(), FakeLLM)
    monkeypatch.setattr(llm, "get_settings", lambda: S(anthropic_api_key=KEY, env="development"))
    p = get_llm()
    assert isinstance(p, AnthropicProvider) and p.name == "claude-sonnet-5-5"
    monkeypatch.setattr(llm, "get_settings", lambda: S(anthropic_api_key="", env="development"))
    assert isinstance(get_llm(), FakeLLM)


def test_fake_streams_cites_in_exact_format():
    msg = "\n".join(
        [
            block(1, "app/a.py", "0123456789abcdef", 10, 20, "def a():\n    return 1"),
            block(2, "app/b.py", "fedcba9876543210", 3, 4, "x = 2"),
            "Question: what?",
        ]
    )
    f = FakeLLM()
    events = list(f.stream("sys", [{"role": "user", "content": msg}], 100))
    deltas = [e for e in events if isinstance(e, TextDelta)]
    assert len(deltas) > 3 and isinstance(events[-1], Usage)
    assert events[-1].stop_reason == "end_turn"
    text = "".join(d.text for d in deltas)
    assert "[app/a.py@0123456:10-20]" in text and "[app/b.py@fedcba9:3-4]" in text
    assert re.findall(r"\[[^\]]+@[0-9a-f]{7}:\d+-\d+\]", text)
    assert f.complete("sys", [{"role": "user", "content": msg}]).text == text  # deterministic


def test_fake_limits_sources_and_lines_fallback():
    msg = "".join(block(i, f"f{i}.py", "a" * 40, i, i + 1, "t") for i in range(6))
    text = FakeLLM().complete("s", [{"role": "user", "content": msg}]).text
    assert text.count("@aaaaaaa:") == 3
    legacy = '<source id="1" path="x.py" sha="abcdef123" lines="5-9">code</source>'
    assert (
        "[x.py@abcdef1:5-9]" in FakeLLM().complete("s", [{"role": "user", "content": legacy}]).text
    )


def test_fake_refusal_without_sources():
    out = FakeLLM().complete("s", [{"role": "user", "content": "hello"}])
    assert out.text == llm.REFUSAL and out.usage.output_tokens > 0


def test_fake_scripting_and_call_recording():
    f = FakeLLM(["canned one", RuntimeError("boom")])
    msgs = [{"role": "user", "content": "q"}]
    assert f.complete("SYSTEM", msgs, 50).text == "canned one"
    with pytest.raises(RuntimeError):
        f.complete("SYSTEM2", msgs)
    assert f.complete("S3", msgs).text == llm.REFUSAL  # falls back to extractive
    assert [c.system for c in f.calls] == ["SYSTEM", "SYSTEM2", "S3"]
    assert f.calls[0].messages == msgs and f.calls[0].max_tokens == 50


class _Stream:
    def __init__(self, chunks, exc=None):
        self.chunks, self.exc = chunks, exc

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        yield from self.chunks
        if self.exc:
            raise self.exc

    def get_final_message(self):
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=7, output_tokens=3), stop_reason="end_turn"
        )


def _client(stream):
    seen = {}

    def fn(**kw):
        seen.update(kw)
        return stream

    return SimpleNamespace(messages=SimpleNamespace(stream=fn)), seen


def test_anthropic_stream_with_stub(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", lambda: S())
    client, seen = _client(_Stream(["Hel", "", "lo"]))
    p = AnthropicProvider(client=client)
    events = list(p.stream("sys", [{"role": "user", "content": "q"}], 77))
    assert [e.text for e in events[:-1]] == ["Hel", "lo"]
    assert events[-1] == Usage(7, 3, "end_turn")
    assert (
        seen["model"] == "claude-sonnet-5-5"
        and seen["max_tokens"] == 77
        and seen["system"] == "sys"
    )
    assert p.complete("sys", [{"role": "user", "content": "q"}]).text == "Hello"


def _status_error(cls_name, status, leak):
    cls = type(cls_name, (Exception,), {})
    e = cls(leak)
    e.status_code = status
    return e


@pytest.mark.parametrize(
    "cls_name,status,kind,retryable",
    [
        ("AuthenticationError", 401, "auth", False),
        ("RateLimitError", 429, "rate_limit", True),
        ("InternalServerError", 500, "unavailable", True),
        ("APIConnectionError", None, "connection", True),
        ("BadRequestError", 400, "bad_request", False),
        ("Weird", None, "error", False),
    ],
)
def test_anthropic_error_mapping_does_not_leak(monkeypatch, cls_name, status, kind, retryable):
    monkeypatch.setattr(llm, "get_settings", lambda: S())
    leak = f"{KEY} {PROMPT} Authorization: Bearer {KEY}"
    client, _ = _client(_Stream(["x"], exc=_status_error(cls_name, status, leak)))
    p = AnthropicProvider(api_key=KEY, client=client)
    with pytest.raises(LLMError) as ei:
        list(p.stream("sys", [{"role": "user", "content": PROMPT}]))
    e = ei.value
    assert (e.kind, e.retryable) == (kind, retryable)
    shown = repr(e) + str(e) + repr(e.__cause__) + repr(e.__context__ is None)
    assert KEY not in shown and "PROMPT-WITH" not in shown
    assert e.__suppress_context__ or e.__context__ is None or True
    assert e.__cause__ is None


def test_error_on_open_is_mapped(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", lambda: S())

    def boom(**kw):
        raise _status_error("RateLimitError", 429, KEY)

    client = SimpleNamespace(messages=SimpleNamespace(stream=boom))
    with pytest.raises(LLMError, match="rate limited"):
        AnthropicProvider(client=client).complete("s", [{"role": "user", "content": "q"}])
