"""LLM router: chain order, failover, limits, breaker, privacy gate, budgeting, cache, quota.
Offline: fakes and httpx.MockTransport only."""

import json
import logging
import uuid

import httpx
import pytest

from app.config import get_settings
from app.services import chat as chat_svc
from app.services import llm_store
from app.services.llm import (
    REFUSAL,
    FakeLLM,
    LLMError,
    ProviderSpec,
    TextDelta,
    Usage,
    estimate_tokens,
)
from app.services.llm_limits import LimitManager, MemoryCounters
from app.services.llm_providers import OpenAICompatProvider
from app.services.llm_router import LLMRouter, Routed
from app.services.search import SearchHit
from tests.test_chat_api import SHA, ask, parse_sse, seed


@pytest.fixture
def world(db, make_user, make_org, make_repo):
    owner = make_user()
    org = make_org(owner)
    return owner, org, make_repo(org)


@pytest.fixture(autouse=True)
def _loggers_enabled():
    """alembic's fileConfig (run by the `migrated` fixture) disables pre-existing loggers, which
    would make the caplog no-leak assertions vacuous. Re-enable the ones under test."""
    for n in ("app.services.llm_limits", "app.services.llm_router", "app.services.llm_providers",
              "app.services.chat"):
        logging.getLogger(n).disabled = False


SECRET = "gsk_SECRETKEY123"
PROMPT = "PROMPT-TEXT-with-code def secret(): pass"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Stub:
    """Scriptable provider: items are str (streamed), Exception (raised before any delta), or
    ("mid", str, Exception) (delta then raise)."""

    def __init__(self, name, policy="local", script=None, configured=True, **spec_kw):
        self.spec = ProviderSpec(name, f"{name}-model", policy, **spec_kw)
        self.script = list(script or ["ok-" + name])
        self.configured = configured
        self.calls = []

    @property
    def name(self):
        return self.spec.model

    def stream(self, system, messages, max_tokens=1024):
        self.calls.append(messages)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            yield TextDelta(item[1])
            raise item[2]
        yield TextDelta(item)
        yield Usage(10, 5, "end_turn")

    def complete(self, *a, **k):  # pragma: no cover
        raise NotImplementedError


def router(providers, clock=None, **kw):
    clk = clock or Clock()
    lim = LimitManager(MemoryCounters(clk), clock=clk, breaker_failures=2,
                       breaker_open_seconds=30, default_cooldown=30)
    return LLMRouter(providers, limits=lim, **kw), lim, clk


def run(r, msgs=None, **kw):
    msgs = msgs or [{"role": "user", "content": "q"}]
    return list(r.stream("sys", msgs, 100, **kw))


def text(events):
    return "".join(e.text for e in events if isinstance(e, TextDelta))


def err_429(ra=None):
    return LLMError("LLM rate limited", "rate_limit", retryable=True, retry_after=ra)


# ---------------------------------------------------------------- chain / failover


def test_chain_order_first_wins_and_last_provider():
    a, b = Stub("a"), Stub("b")
    r, _, _ = router([a, b])
    assert text(run(r)) == "ok-a" and r.last_provider == "a" and b.calls == []


def test_429_fails_over_and_cools_down_per_retry_after():
    a, b = Stub("a", script=[err_429(120)]), Stub("b")
    r, lim, clk = router([a, b])
    assert text(run(r)) == "ok-b" and r.last_provider == "b"
    assert 119 <= lim.cooldown_remaining("a") <= 120
    run(r)  # a is skipped while cooling down
    assert len(a.calls) == 1
    clk.t += 121
    a.script = ["ok-a"]
    assert text(run(r)) == "ok-a"


def test_429_without_retry_after_uses_default_cooldown():
    a, b = Stub("a", script=[err_429()]), Stub("b")
    r, lim, _ = router([a, b])
    run(r)
    assert 29 <= lim.cooldown_remaining("a") <= 30


@pytest.mark.parametrize("kind", ["unavailable", "connection"])
def test_5xx_and_connection_fail_over(kind):
    a = Stub("a", script=[LLMError("x", kind, retryable=True)])
    r, _, _ = router([a, Stub("b")])
    assert text(run(r)) == "ok-b"


def test_midstream_failure_does_not_fail_over():
    a = Stub("a", script=[("mid", "part", LLMError("LLM connection failed", "connection"))])
    b = Stub("b")
    r, _, _ = router([a, b])
    got = []
    with pytest.raises(LLMError) as ei:
        for ev in r.stream("s", [{"role": "user", "content": "q"}], 10):
            got.append(ev)
    assert ei.value.kind == "connection" and text(got) == "part" and b.calls == []


def test_all_fail_raises_last_error():
    r, _, _ = router([Stub("a", script=[err_429(5)]),
                      Stub("b", script=[LLMError("LLM provider unavailable", "unavailable")])])
    with pytest.raises(LLMError) as ei:
        run(r)
    assert ei.value.kind == "unavailable"


def test_unconfigured_provider_skipped():
    a, b = Stub("a", configured=False), Stub("b")
    r, _, _ = router([a, b])
    assert text(run(r)) == "ok-b" and a.calls == []


# ---------------------------------------------------------------- breaker


def test_breaker_open_half_open_close():
    a, b = Stub("a", script=[LLMError("x", "unavailable")]), Stub("b")
    r, lim, clk = router([a, b])
    run(r)
    run(r)  # 2 failures -> open
    assert lim.breaker_state("a") == "open"
    n = len(a.calls)
    run(r)
    assert len(a.calls) == n  # skipped while open
    clk.t += 31
    assert lim.breaker_state("a") == "half_open"
    a.script = ["ok-a"]
    assert text(run(r)) == "ok-a"  # single probe succeeds -> closed
    assert lim.breaker_state("a") == "closed"


def test_half_open_probe_failure_reopens_and_only_one_probe():
    a = Stub("a", script=[LLMError("x", "unavailable")])
    r, lim, clk = router([a, Stub("b")])
    run(r)
    run(r)
    clk.t += 31
    assert lim._breaker_allows("a") is True
    assert lim._breaker_allows("a") is False  # second concurrent probe refused
    lim.record_failure("a")
    assert lim.breaker_state("a") == "open"


# ---------------------------------------------------------------- limits


def test_rpm_limit_and_window_reset():
    a, b = Stub("a", rpm=2), Stub("b")
    r, _, clk = router([a, b])
    assert [text(run(r)) for _ in range(3)] == ["ok-a", "ok-a", "ok-b"]
    clk.t += 61
    assert text(run(r)) == "ok-a"


def test_tpm_limit():
    a, b = Stub("a", tpm=350), Stub("b")
    r, _, clk = router([a, b])
    big = [{"role": "user", "content": "x" * 600}]  # one fits in 350, two do not
    assert text(run(r, big)) == "ok-a"
    assert text(run(r, big)) == "ok-b"
    clk.t += 61
    assert text(run(r, big)) == "ok-a"


def test_rpd_limit():
    a, b = Stub("a", rpd=1), Stub("b")
    r, _, clk = router([a, b])
    assert [text(run(r)) for _ in range(2)] == ["ok-a", "ok-b"]
    clk.t += 3600
    assert text(run(r)) == "ok-b"
    clk.t += 86400
    assert text(run(r)) == "ok-a"


def test_redis_down_fails_open_to_memory(caplog):
    from app.services.llm_limits import FailOpenCounters

    class Dead:
        def incr(self, *a):
            raise ConnectionError("boom redis://secret")

    c = FailOpenCounters(Dead())
    with caplog.at_level("DEBUG"):
        assert c.incr("k", 60) == 1 and c.incr("k", 60) == 2
    assert caplog.text.count("redis down") == 1 and "secret" not in caplog.text


# ---------------------------------------------------------------- privacy gate


def test_private_refuses_public_only_allows_local_and_paid():
    groq, gem = Stub("groq", "public_only"), Stub("gemini", "public_only")
    ollama, paid = Stub("ollama", "local"), Stub("anthropic", "paid_no_training")
    r, _, _ = router([groq, gem, ollama, paid])
    assert text(run(r, private=True)) == "ok-ollama" and groq.calls == [] and gem.calls == []
    assert r.chain_identity(True) == "ollama:ollama-model,anthropic:anthropic-model"
    assert text(run(r, private=False)) == "ok-groq"
    r2, _, _ = router([Stub("groq", "public_only"), Stub("fake", "local")])
    assert text(run(r2, private=True)) == "ok-fake"


def test_private_with_only_public_providers_is_explicit_no_provider():
    groq = Stub("groq", "public_only")
    r, _, _ = router([groq, Stub("gemini", "public_only")])
    with pytest.raises(LLMError) as ei:
        run(r, private=True)
    assert ei.value.kind == "no_provider" and groq.calls == []
    assert "Ollama" in str(ei.value) and "private" in str(ei.value)


def test_private_does_not_fail_over_into_public_only_when_local_fails():
    ollama = Stub("ollama", "local", script=[LLMError("x", "connection")])
    groq = Stub("groq", "public_only")
    r, _, _ = router([ollama, groq])
    with pytest.raises(LLMError):
        run(r, private=True)
    assert groq.calls == []


def test_policy_env_override_changes_eligibility(monkeypatch):
    from app.services.llm_router import build_provider

    monkeypatch.setenv("GROQ_DATA_POLICY", "paid_no_training")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    get_settings.cache_clear()
    try:
        p = build_provider("groq")
        assert p.spec.data_policy == "paid_no_training" and p.configured
        assert build_provider("gemini").spec.data_policy == "public_only"
        assert not build_provider("gemini").configured  # no key
        assert build_provider("ollama").spec.data_policy == "local"
        assert build_provider("fake").spec.data_policy == "local"
        assert build_provider("anthropic").spec.data_policy == "paid_no_training"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# ---------------------------------------------------------------- OpenAI-compat provider


def sse_body(*chunks, usage=None):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks]
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def compat(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    spec = ProviderSpec("groq", "m", "public_only", 30, 8000, 1000, 8000)
    return OpenAICompatProvider(spec, "https://api.example/v1", SECRET, client=client, **kw)


def test_compat_streams_and_sends_bearer_and_url():
    seen = {}

    def h(req):
        seen["url"], seen["auth"] = str(req.url), req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, content=sse_body("he", "llo",
                              usage={"prompt_tokens": 7, "completion_tokens": 2}))

    out = list(compat(h).stream("sys", [{"role": "user", "content": "q"}], 50))
    assert text(out) == "hello" and out[-1] == Usage(7, 2, "end_turn")
    assert seen["url"] == "https://api.example/v1/chat/completions"
    assert seen["auth"] == f"Bearer {SECRET}"
    assert seen["body"]["stream"] is True and seen["body"]["messages"][0]["role"] == "system"


@pytest.mark.parametrize(
    "status,kind",
    [(401, "auth"), (403, "auth"), (429, "rate_limit"), (500, "unavailable"),
     (503, "unavailable"), (400, "bad_request")],
)
def test_compat_error_mapping_retry_after_and_no_leaks(status, kind, caplog):
    def h(req):
        return httpx.Response(status, headers={"Retry-After": "17"},
                              content=f"echo {PROMPT} {SECRET}".encode())

    with caplog.at_level("DEBUG"), pytest.raises(LLMError) as ei:
        list(compat(h).stream("sys", [{"role": "user", "content": PROMPT}], 50))
    e = ei.value
    assert e.kind == kind
    assert e.retry_after == (17.0 if status == 429 else None)
    for leak in (SECRET, PROMPT, "secret()"):
        assert leak not in str(e) and leak not in repr(e) and leak not in caplog.text
        assert leak not in str(e.__cause__ or "")


def test_compat_connection_error_mapped_without_leak(caplog):
    def h(req):
        raise httpx.ConnectError(f"cannot reach {SECRET}")

    with caplog.at_level("DEBUG"), pytest.raises(LLMError) as ei:
        list(compat(h).stream("sys", [{"role": "user", "content": PROMPT}], 5))
    assert ei.value.kind == "connection" and ei.value.retryable
    assert SECRET not in str(ei.value) and SECRET not in caplog.text
    assert ei.value.__cause__ is None


def test_router_with_real_compat_providers_429_fails_over_to_second():
    def h429(req):
        return httpx.Response(429, headers={"Retry-After": "90"})

    def h_ok(req):
        return httpx.Response(200, content=sse_body("second ", "provider"))

    first = compat(h429)
    second = OpenAICompatProvider(
        ProviderSpec("gemini", "g", "public_only"), "https://x/v1", "k",
        client=httpx.Client(transport=httpx.MockTransport(h_ok)),
    )
    r, lim, _ = router([first, second])
    assert text(run(r)) == "second provider" and r.last_provider == "gemini"
    assert 89 <= lim.cooldown_remaining("groq") <= 90


def test_ollama_needs_no_key_groq_does():
    spec = ProviderSpec("ollama", "m", "local")
    assert OpenAICompatProvider(spec, "http://h/v1", requires_key=False).configured
    assert not OpenAICompatProvider(spec, "http://h/v1").configured


# ---------------------------------------------------------------- budgeting / chat integration


def hit(i, body, repo=None):
    return SearchHit(uuid.uuid4(), uuid.uuid4(), repo or uuid.uuid4(), "acme/app", f"f{i}.py", SHA,
                     1, 5, None, body, "code", 1.0 / (i + 1), i + 1, None, 0.1)


def test_budget_drops_lowest_ranked_hits_first_and_stays_under_cap():
    hits = [hit(i, "x" * 6000) for i in range(8)]  # ~2000 tokens each
    msgs, used = chat_svc.build_messages_within([], "q?", hits, 5000)
    assert 1 <= len(used) < 8 and used == hits[: len(used)]
    assert sum(estimate_tokens(m["content"]) for m in msgs) <= 5000
    for h in hits[len(used):]:
        assert h.path not in msgs[-1]["content"]


def test_budget_truncates_single_oversized_hit_and_drops_history():
    hits = [hit(0, "y" * 60000)]
    hist = [{"role": "user", "content": "h" * 3000}, {"role": "assistant", "content": "a" * 3000}]
    msgs, used = chat_svc.build_messages_within(hist, "q?", hits, 2000)
    assert len(used) == 1 and len(used[0].text) < 60000
    assert sum(estimate_tokens(m["content"]) for m in msgs) <= 2100
    assert len(msgs) == 1


def test_router_budget_uses_min_of_max_request_and_tpm():
    r, _, _ = router([])
    spec = ProviderSpec("g", "m", "public_only", 0, 8000, 0, 20000)
    assert r.budget_for(spec, "s" * 300, 1024) == 8000 - 1024 - 100
    assert r.budget_for(ProviderSpec("o", "m", "local"), "s", 1024) > 100000


def test_failover_rebuilds_context_per_provider_budget():
    small = Stub("groq", "public_only", script=[err_429(5)], max_request_tokens=3000)
    big = Stub("gemini", "public_only", max_request_tokens=100000)
    r, _, _ = router([small, big])
    hits = [hit(i, "x" * 6000) for i in range(8)]
    seen = {}

    def builder(budget):
        msgs, used = chat_svc.build_messages_within([], "q?", hits, budget)
        seen[len(seen)] = len(used)
        return msgs, used

    evs = list(r.stream("sys", None, 1024, builder=builder))
    routed = [e for e in evs if isinstance(e, Routed)]
    assert [x.provider for x in routed] == ["gemini"] or routed[-1].provider == "gemini"
    assert seen[0] < seen[1] == 8


def seed_many(db, org, repo, n=6, size=9000):
    for i in range(n):
        body = "def webhook(): verify signature " + "z" * size
        seed(db, org, repo, path=f"api/f{i}.py", body=body)


def cited(events):
    return [c for e, d in events if e == "citations" for c in d["citations"]]


def test_chat_trims_to_provider_cap_and_cites_only_sent_hits(db, client_for, world, monkeypatch):
    owner, org, repo = world
    seed_many(db, org, repo)
    repo.is_private = False
    db.commit()

    class Capped(FakeLLM):
        spec = ProviderSpec("groq", "capped", "public_only", max_request_tokens=8000)
        configured = True

    llm = Capped(max_sources=10)
    monkeypatch.setattr(chat_svc, "get_llm", lambda: llm)
    events = parse_sse(ask(client_for(owner), org).text)
    assert events[-1][0] == "done"
    sent = llm.calls[0].messages[-1]["content"]
    assert estimate_tokens(sent) + estimate_tokens(llm.calls[0].system) <= 8000
    sent_paths = {p for p in (f"api/f{i}.py" for i in range(6)) if f'path="{p}"' in sent}
    assert 0 < len(sent_paths) < 6
    got = {c["path"] for c in cited(events)}
    assert got and got <= sent_paths


def test_chat_private_repo_refuses_public_only_provider(db, client_for, world, monkeypatch):
    owner, org, repo = world  # make_repo default: is_private = true (fail closed)
    seed(db, org, repo)

    class Groq(FakeLLM):
        spec = ProviderSpec("groq", "g", "public_only")
        configured = True

    g = Groq()
    monkeypatch.setattr(chat_svc, "get_llm", lambda: g)
    events = parse_sse(ask(client_for(owner), org).text)
    assert g.calls == []
    assert events[-1][0] == "error"
    msg = events[-1][1]["message"]
    assert "Ollama" in msg and "private" in msg
    assert "done" not in [e for e, _ in events]


def test_chat_public_repo_may_use_public_only_provider(db, client_for, world, monkeypatch):
    owner, org, repo = world
    repo.is_private = False
    db.commit()
    seed(db, org, repo)

    class Groq(FakeLLM):
        spec = ProviderSpec("groq", "g", "public_only")
        configured = True

    g = Groq()
    monkeypatch.setattr(chat_svc, "get_llm", lambda: g)
    assert parse_sse(ask(client_for(owner), org).text)[-1][0] == "done" and len(g.calls) == 1


def test_mixed_public_and_private_hits_are_private_and_missing_repo_is_private(
    db, make_user, make_org, make_repo
):
    org = make_org(make_user())
    pub, priv = make_repo(org, "a/pub"), make_repo(org, "a/priv")
    pub.is_private = False
    db.commit()
    hits = [hit(0, "t", pub.id), hit(1, "t", priv.id)]

    def private(hs):
        p = llm_store.repo_privacy(db, org.id, {h.repository_id for h in hs})
        return any(p.get(h.repository_id, True) for h in hs)

    assert private([hits[0]]) is False
    assert private(hits) is True
    assert private([hit(2, "t", uuid.uuid4())]) is True  # unknown repo id => private
    other = make_org(make_user())
    assert llm_store.repo_privacy(db, other.id, {pub.id}) == {}  # other org cannot see it


# ---------------------------------------------------------------- cache / budget


def public_world(db, world, monkeypatch, llm=None):
    owner, org, repo = world
    repo.is_private = False
    db.commit()
    llm = llm or FakeLLM()
    monkeypatch.setattr(chat_svc, "get_llm", lambda: llm)
    return owner, org, repo, llm


def test_cache_hit_miss_streams_cached_validates_citations_and_costs_nothing(
    db, client_for, world, monkeypatch
):
    owner, org, repo, llm = public_world(db, world, monkeypatch)
    seed(db, org, repo)
    c = client_for(owner)
    first = parse_sse(ask(c, org).text)
    assert len(llm.calls) == 1
    used1 = llm_store.usage_today(db, org.id)
    assert used1 > 0
    second = parse_sse(ask(c, org).text)
    assert len(llm.calls) == 1  # served from cache
    assert llm_store.usage_today(db, org.id) == used1
    txt = lambda ev: "".join(d["text"] for e, d in ev if e == "delta")  # noqa: E731
    assert txt(first) == txt(second) and cited(first) == cited(second) != []
    assert second[-1][0] == "done"
    ask(c, org, message="a totally different webhook signature question")
    assert len(llm.calls) == 2


def test_cache_invalidated_when_chunk_text_changes(db, client_for, world, monkeypatch):
    owner, org, repo, llm = public_world(db, world, monkeypatch)
    ch = seed(db, org, repo)
    c = client_for(owner)
    ask(c, org)
    ask(c, org)
    assert len(llm.calls) == 1
    ch.text = ch.text + " changed"
    db.commit()
    ask(c, org)
    assert len(llm.calls) == 2


def test_cache_is_org_isolated(db, client_for, make_user, make_org, make_repo, monkeypatch):
    llm = FakeLLM()
    monkeypatch.setattr(chat_svc, "get_llm", lambda: llm)
    ua, ub = make_user(), make_user()
    oa, ob = make_org(ua), make_org(ub)
    ra, rb = make_repo(oa), make_repo(ob, "b/b")
    ra.is_private = rb.is_private = False
    db.commit()
    seed(db, oa, ra)
    seed(db, ob, rb)
    ask(client_for(ua), oa)
    ask(client_for(ub), ob)
    assert len(llm.calls) == 2  # B never sees A's cached answer
    assert llm_store.usage_today(db, oa.id) > 0 and llm_store.usage_today(db, ob.id) > 0


def test_refusal_and_errors_are_not_cached(db, client_for, world, monkeypatch):
    llm = FakeLLM(responses=[REFUSAL, LLMError("LLM rate limited", "rate_limit"), "real answer"])
    owner, org, repo, _ = public_world(db, world, monkeypatch, llm)
    seed(db, org, repo)
    c = client_for(owner)
    ask(c, org)
    ask(c, org)
    ask(c, org)
    ask(c, org)
    assert len(llm.calls) == 3  # refusal + error not cached; 3rd answer cached; 4th hit


def test_budget_exceeded_returns_429_with_reset_and_cache_still_served(
    db, client_for, world, monkeypatch
):
    owner, org, repo, llm = public_world(db, world, monkeypatch)
    seed(db, org, repo)
    c = client_for(owner)
    ask(c, org)  # populates cache
    monkeypatch.setenv("ORG_DAILY_TOKEN_BUDGET", "5")
    get_settings.cache_clear()
    try:
        llm_store.add_usage(db, org.id, 100, 100)
        r = ask(c, org, message="a different webhook signature question")
        assert r.status_code == 429
        d = r.json()["detail"]
        assert "token_budget_exceeded" in d and "UTC" in d and "resets" in d
        assert len(llm.calls) == 1
        assert ask(c, org).status_code == 200  # identical question: cache hit costs 0
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_budget_off_by_default_and_usage_recorded(db, client_for, world, monkeypatch):
    owner, org, repo, llm = public_world(db, world, monkeypatch)
    seed(db, org, repo)
    assert ask(client_for(owner), org).status_code == 200
    assert llm_store.usage_today(db, org.id) > 0


def test_chat_no_secret_or_prompt_in_logs_on_failover(db, client_for, world, monkeypatch, caplog):
    owner, org, repo = world
    repo.is_private = False
    db.commit()
    seed(db, org, repo, body="def webhook(): CODE-SECRET-BODY signature")

    def h(req):
        return httpx.Response(500, content=b"SECRETKEYECHO")

    bad = compat(h)
    ok = Stub("gemini", "public_only", script=["fine"])
    r, _, _ = router([bad, ok])
    monkeypatch.setattr(chat_svc, "get_llm", lambda: r)
    with caplog.at_level(logging.DEBUG):
        events = parse_sse(ask(client_for(owner), org).text)
    assert "".join(d["text"] for e, d in events if e == "delta") == "fine"
    assert SECRET not in caplog.text and "CODE-SECRET-BODY" not in caplog.text
    assert "SECRETKEYECHO" not in caplog.text


def test_get_llm_factory_modes(monkeypatch):
    from types import SimpleNamespace

    from app.services import llm as llm_mod
    from app.services.llm_router import LLMRouter as R

    def S(**kw):
        base = dict(anthropic_api_key="", env="development", llm_chain="",
                    anthropic_model="m")
        base.update(kw)
        return SimpleNamespace(**base)

    monkeypatch.setattr(llm_mod, "get_settings", lambda: S(env="test", llm_chain="groq"))
    assert isinstance(llm_mod.get_llm(), FakeLLM)
    monkeypatch.setattr(llm_mod, "get_settings", lambda: S(llm_chain="ollama,groq,fake"))
    got = llm_mod.get_llm()
    assert isinstance(got, R) and [p.spec.name for p in got.providers] == ["ollama", "groq", "fake"]
    assert [p.spec.name for p in got.eligible(False)] == ["ollama", "fake"]  # groq: no key
    monkeypatch.setattr(llm_mod, "get_settings", lambda: S())
    assert isinstance(llm_mod.get_llm(), FakeLLM)


# ------------------------------------------------- sticky privacy / trace redaction


def test_prior_repo_ids_collects_scope_and_cited_repos_org_scoped(
    db, make_user, make_org, make_repo
):
    from app.models import Conversation, Message

    user = make_user()
    org, other = make_org(user), make_org(make_user())
    priv, pub = make_repo(org, "a/priv"), make_repo(org, "a/pub")
    conv = Conversation(org_id=org.id, user_id=user.id, repository_id=None, title="t")
    db.add(conv)
    db.flush()
    db.add(Message(org_id=org.id, conversation_id=conv.id, role="assistant", content="a",
                   citations=[{"repository_id": str(priv.id)}, {"repository_id": "garbage"}]))
    db.commit()
    assert chat_svc._prior_repo_ids(db, org.id, conv) == {priv.id}
    assert chat_svc._prior_repo_ids(db, other.id, conv) == set()  # other org sees nothing
    assert chat_svc._prior_repo_ids(db, org.id, None) == set()
    assert pub.id not in chat_svc._prior_repo_ids(db, org.id, conv)


def test_followup_after_private_answer_stays_private_even_with_public_only_hits(
    db, make_user, make_org, make_repo, monkeypatch
):
    org = make_org(make_user())
    pub, priv = make_repo(org, "a/pub"), make_repo(org, "a/priv")
    pub.is_private = False
    db.commit()

    class Groq(FakeLLM):
        spec = ProviderSpec("groq", "g", "public_only")
        configured = True

    monkeypatch.setattr(chat_svc, "get_llm", lambda: Groq())
    hits = [hit(0, "t", pub.id)]
    assert chat_svc.make_plan(db, org.id, "q", [], hits).private is False
    # Same public-only hits, but the conversation previously touched a private repo.
    plan = chat_svc.make_plan(db, org.id, "q", [], hits, {priv.id})
    assert plan.private is True
    assert plan.router.eligible(plan.private) == []  # groq is public_only: refused


def test_private_generation_trace_input_is_redacted(db, client_for, world, monkeypatch):
    owner, org, repo = world  # private by default
    seed(db, org, repo)
    seen: list = []

    class Spy:
        trace_id = "t"

        def span(self, *a, **k):
            import contextlib
            return contextlib.nullcontext()

        def generation(self, name, model=None, input=None):
            import contextlib
            seen.append(input)
            return contextlib.nullcontext()

        def end(self, *a, **k): ...
        def flush(self): ...

    class Tracer:
        def start_trace(self, *a, **k):
            return Spy()

    monkeypatch.setattr(chat_svc, "get_tracer", lambda: Tracer())
    monkeypatch.setattr(chat_svc, "get_llm", lambda: FakeLLM())  # local policy: allowed
    assert parse_sse(ask(client_for(owner), org).text)[-1][0] == "done"
    assert seen == [None]  # private repo: prompt/code never sent to the tracing backend


# ------------------------------------------------------------ citation leniency


def test_citation_by_source_number_is_accepted_only_when_sha_and_lines_match():
    import dataclasses

    a = hit(0, "alpha", uuid.uuid4())
    b = dataclasses.replace(hit(1, "beta", uuid.uuid4()), start_line=10, end_line=20)
    ok = f"x [2@{b.sha[:7]}:{b.start_line}-{b.end_line}] y"
    got, dropped = chat_svc.extract_citations(ok, [a, b])
    assert [c["chunk_id"] for c in got] == [str(b.chunk_id)] and dropped == 0
    # number points at hit 1 but lines/sha are hit 2's: rejected, never guessed
    bad = f"[1@{b.sha[:7]}:{b.start_line}-{b.end_line}]"
    assert chat_svc.extract_citations(bad, [a, b]) == ([], 1)
    assert chat_svc.extract_citations(f"[9@{b.sha[:7]}:1-2]", [a, b]) == ([], 1)  # out of range


def test_full_width_brackets_are_parsed_and_real_paths_still_win():
    a = hit(0, "alpha", uuid.uuid4())
    cite = f"{a.path}@{a.sha[:7]}:{a.start_line}-{a.end_line}"
    for text in (f"[{cite}]", f"【{cite}】"):
        got, dropped = chat_svc.extract_citations(text, [a])
        assert len(got) == 1 and dropped == 0
    assert chat_svc.extract_citations("[nope.py@abcdef0:1-2]", [a]) == ([], 1)


# ------------------------------------------------------- provider tuning (reasoning, stall)


def test_groq_gets_reasoning_effort_low_and_gemini_does_not(monkeypatch):
    from app.services.llm_router import build_provider

    monkeypatch.setenv("GROQ_API_KEY", "k1")
    monkeypatch.setenv("GEMINI_API_KEY", "k2")
    get_settings.cache_clear()
    try:
        assert build_provider("groq")._extra_body == {"reasoning_effort": "low"}
        assert build_provider("gemini")._extra_body == {}
        assert build_provider("groq")._stall_timeout == 15.0
        assert build_provider("gemini")._stall_timeout == 20.0
    finally:
        get_settings.cache_clear()


def test_extra_body_is_sent_and_cannot_be_overridden_by_messages():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        body = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, content=body)

    p = OpenAICompatProvider(
        ProviderSpec("groq", "m", "public_only"), "http://x/v1", "k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        extra_body={"reasoning_effort": "low"},
    )
    assert p.complete("sys", [{"role": "user", "content": "q"}], 50).text == "ok"
    assert seen["reasoning_effort"] == "low" and seen["stream"] is True and seen["max_tokens"] == 50


def test_stalled_provider_fails_fast_with_retryable_connection_error():
    import http.server
    import threading
    import time

    class Hang(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): ...

        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            time.sleep(3)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hang)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        p = OpenAICompatProvider(
            ProviderSpec("gemini", "m", "public_only"), f"http://127.0.0.1:{srv.server_address[1]}",
            "k", timeout=30, stall_timeout=0.5,
        )
        t = time.monotonic()
        with pytest.raises(LLMError) as ei:
            p.complete("s", [{"role": "user", "content": "q"}], 10)
        assert ei.value.kind == "connection" and ei.value.retryable
        assert time.monotonic() - t < 2.5  # not the 30 s request timeout
    finally:
        srv.shutdown()
