import logging
import re
from types import SimpleNamespace

import pytest

from app.services import tracing
from app.services.tracing import LangfuseTracer, NoopTracer, get_tracer


def S(**kw):
    base = dict(langfuse_public_key="", langfuse_secret_key="", langfuse_host="h", env="test")
    base.update(kw)
    return SimpleNamespace(**base)


def test_noop_ids_and_never_raises():
    t = NoopTracer().start_trace("chat", input={"q": "x"}, metadata={"a": 1})
    assert re.fullmatch(r"[0-9a-f]{32}", t.trace_id)
    with t.span("retrieve", input="q") as sp:
        sp.end(output=[1], level="WARNING")
    with t.generation("llm", model="m", input="p") as g:
        g.end()
    t.end(output="done")
    t.flush()
    assert NoopTracer().start_trace("a").trace_id != NoopTracer().start_trace("a").trace_id


def test_noop_span_propagates_user_exceptions():
    t = NoopTracer().start_trace("x")
    with pytest.raises(ValueError):
        with t.span("s"):
            raise ValueError("user error")


def test_factory(monkeypatch):
    monkeypatch.setattr(tracing, "get_settings", lambda: S())
    assert isinstance(get_tracer(), NoopTracer)
    monkeypatch.setattr(
        tracing, "get_settings", lambda: S(langfuse_public_key="pk", langfuse_secret_key="sk")
    )
    assert isinstance(get_tracer(), NoopTracer)  # env=test
    monkeypatch.setattr(
        tracing, "get_settings", lambda: S(langfuse_public_key="pk", env="development")
    )
    assert isinstance(get_tracer(), NoopTracer)  # one key only


def test_factory_langfuse_and_import_failure(monkeypatch, caplog):
    cfg = S(langfuse_public_key="pk", langfuse_secret_key="SECRETSK", env="development")
    monkeypatch.setattr(tracing, "get_settings", lambda: cfg)
    import sys

    made = {}

    class Client:
        def __init__(self, **kw):
            made.update(kw)

    monkeypatch.setitem(sys.modules, "langfuse", SimpleNamespace(Langfuse=Client))
    assert isinstance(get_tracer(), LangfuseTracer) and made["public_key"] == "pk"

    monkeypatch.setitem(sys.modules, "langfuse", None)  # import raises ImportError
    # alembic's fileConfig (migration tests) disables pre-existing loggers; undo for this test.
    monkeypatch.setattr(logging.getLogger(tracing.__name__), "disabled", False)
    with caplog.at_level(logging.WARNING):
        assert isinstance(get_tracer(), NoopTracer)
    assert "SECRETSK" not in caplog.text and "tracing disabled" in caplog.text


class Exploding:
    def __getattr__(self, name):
        def f(*a, **k):
            raise RuntimeError("SECRET-PROMPT sk-lf-key")

        return f


def test_langfuse_swallows_client_errors(caplog):
    with caplog.at_level(logging.DEBUG):
        t = LangfuseTracer(Exploding()).start_trace("chat", input="SECRET-PROMPT")
        assert re.fullmatch(r"[0-9a-f]{32}", t.trace_id)
        with t.span("s", input="SECRET-PROMPT") as sp:
            sp.end(output="o", level="ERROR")
        with t.generation("g", model="m", input="p"):
            pass
        t.end(output="o")
        t.flush()
    assert "SECRET-PROMPT" not in caplog.text and "sk-lf-key" not in caplog.text


def test_langfuse_uses_same_trace_id_and_records_calls():
    calls = []

    class Obj:
        def end(self, **kw):
            calls.append(("end", kw))

    class Client:
        def trace(self, **kw):
            calls.append(("trace", kw))

        def span(self, **kw):
            calls.append(("span", kw))
            return Obj()

        def flush(self):
            calls.append(("flush", {}))

    t = LangfuseTracer(Client()).start_trace("chat", input="q", metadata={"m": 1})
    with t.span("retrieve"):
        pass
    t.end(output="a")
    t.flush()
    assert calls[0][1]["id"] == t.trace_id and calls[1][1]["trace_id"] == t.trace_id
    assert calls[-2][1]["id"] == t.trace_id and calls[-1][0] == "flush"


def test_user_exception_in_langfuse_span_propagates_without_text():
    ended = []

    class Obj:
        def end(self, **kw):
            ended.append(kw)

    class Client:
        def trace(self, **kw): ...
        def span(self, **kw):
            return Obj()

    t = LangfuseTracer(Client()).start_trace("x")
    with pytest.raises(ValueError):
        with t.span("s"):
            raise ValueError("boom SECRET")
    assert ended == [{"level": "ERROR"}]
