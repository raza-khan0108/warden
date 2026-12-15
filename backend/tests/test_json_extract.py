"""Tolerant JSON extraction + OpenAI-compat json_mode request handling. No network."""
import json
import time

import httpx
import pytest

from app.agents.gateway_agent import parse_action
from app.agents.json_extract import MAX_INPUT_CHARS, extract_json_object
from app.services.llm import LLMError, ProviderSpec
from app.services.llm_providers import OpenAICompatProvider

OBJ = {"final": "hi"}


@pytest.mark.parametrize("text", [
    '{"final": "hi"}',
    '```json\n{"final": "hi"}\n```',
    '```\n{"final": "hi"}\n```',
    'Here you go:\n{"final": "hi"}\nHope that helps!',
    '  \n {"final": "hi"} \n\n',
    '{"final": "hi"} trailing garbage } ] [',
    'note {not json} then {"final": "hi"}'.replace("{not json} then ", ""),
])
def test_accepts(text):
    obj, err = extract_json_object(text)
    assert err is None and obj == OBJ


def test_braces_and_quotes_inside_strings():
    o = {"final": 'a } { "quoted" \\ b', "n": {"x": {"y": "}}"}}}
    obj, err = extract_json_object("pre " + json.dumps(o) + " post")
    assert err is None and obj == o
    raw = '{"final": "esc \\" } still string"}'
    assert extract_json_object(raw) == ({"final": 'esc " } still string'}, None)


@pytest.mark.parametrize("text,frag", [
    ("", "empty"), ("   \n", "empty"), (None, "empty"),
    ("no json here", "no JSON"),
    ('[{"final": "hi"}]', "array"),
    ('[1, 2]', "array"),
    ('{"final": "hi"', "truncated"),
    ('{"final": "hi', "truncated"),
    ('{"a": {"b": 1}', "truncated"),
    ('{"final": "a"} {"final": "b"}', "more than one"),
    ('{"final": "a"}\n```json\n{"tool": "x", "args": {}}\n```', "more than one"),
    ('{"final": }', "not valid"),
    ("{'final': 'x'}", "not valid"),
])
def test_rejects(text, frag):
    obj, err = extract_json_object(text)
    assert obj is None and frag in err


def test_huge_input_capped():
    obj, err = extract_json_object("{" * (MAX_INPUT_CHARS + 1))
    assert obj is None and "too long" in err


def test_pathological_inputs_are_fast():
    t = time.perf_counter()
    for text in ("{" * 150_000, '{"a":' * 30_000, '"' * 150_000 + "{", "{}" * 50_000,
                 "{" + '\\"' * 90_000, "{" * 5000 + "}" * 5000):
        obj, err = extract_json_object(text)
        assert obj is not None or err
    assert time.perf_counter() - t < 5


def test_deep_nesting_does_not_recurse_forever():
    deep = "{" + '"a":{' * 50_000 + "}" * 50_001
    obj, err = extract_json_object(deep)
    assert obj is None and err  # RecursionError in json.loads is mapped, not raised


def test_parse_action_validation_still_strict():
    assert parse_action('```json\n{"final": "x"}\n```') == ({"final": "x"}, None)
    act, _ = parse_action('ok {"tool": "get_issue", "args": {"n": 1}} done')
    assert act == {"tool": "get_issue", "args": {"n": 1}}
    for bad in ('{"final": "x", "tool": "t"}', '{"tool": "t"}', '{"final": ""}',
                '{"tool": "t", "args": {}, "x": 1}', '{"tool": "t", "args": []}'):
        a, why = parse_action(bad)
        assert a is None and why
    a, why = parse_action('{"tool": "t", "args": {}}', allow_tool=False)
    assert a is None and "not allowed" in why
    a, why = parse_action("oops")
    assert a is None and why.startswith("invalid_json")


# --------------------------------------------------------------------- json_mode transport


def _sse(text):
    chunk = {"choices": [{"delta": {"content": text}, "finish_reason": None}]}
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"


def _provider(handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAICompatProvider(ProviderSpec("groq", "m", "public_only"), "http://x/v1", "k",
                                client=client, extra_body={"reasoning_effort": "low"})


def test_json_mode_sets_response_format():
    bodies = []

    def h(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, text=_sse('{"final":"a"}'))

    p = _provider(h)
    assert p.complete("s", [{"role": "user", "content": "q"}], 50, json_mode=True).text
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert bodies[0]["reasoning_effort"] == "low"
    p.complete("s", [{"role": "user", "content": "q"}], 50)
    assert "response_format" not in bodies[1]


def test_json_mode_400_retries_once_without_it(caplog):
    bodies = []

    def h(req):
        b = json.loads(req.content)
        bodies.append(b)
        if "response_format" in b:
            return httpx.Response(400, json={"error": "secret-prompt-text unsupported"})
        return httpx.Response(200, text=_sse('{"final":"ok"}'))

    with caplog.at_level("WARNING"):
        c = _provider(h).complete("SYS", [{"role": "user", "content": "SECRET-Q"}], 50,
                                  json_mode=True)
    assert c.text == '{"final":"ok"}'
    assert len(bodies) == 2 and "response_format" not in bodies[1]
    assert "SECRET-Q" not in caplog.text and "secret-prompt-text" not in caplog.text


def test_json_mode_400_twice_is_bad_request_and_no_retry_without_json_mode():
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        return httpx.Response(400, json={})

    with pytest.raises(LLMError) as e:
        _provider(h).complete("s", [{"role": "user", "content": "q"}], 50, json_mode=True)
    assert e.value.kind == "bad_request" and n["c"] == 2
    n["c"] = 0
    with pytest.raises(LLMError):
        _provider(h).complete("s", [{"role": "user", "content": "q"}], 50)
    assert n["c"] == 1


def test_provider_can_opt_out_of_json_mode():
    """Groq is configured with json_mode off (empty replies in JSON mode on long prompts)."""
    import httpx

    from app.services.llm import ProviderSpec
    from app.services.llm_providers import OpenAICompatProvider

    seen: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        import json as _j
        seen.append(_j.loads(req.content))
        chunk = '{"choices":[{"delta":{"content":"{}"},"finish_reason":"stop"}]}'
        sse = f"data: {chunk}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    spec = ProviderSpec("groq", "m", "public_only")
    for supported in (False, True):
        seen.clear()
        p = OpenAICompatProvider(
            spec, "http://x", "k", client=client, json_mode_supported=supported
        )
        p.complete("s", [{"role": "user", "content": "u"}], 16, json_mode=True)
        assert ("response_format" in seen[0]) is supported
