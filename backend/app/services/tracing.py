"""Tracing: Langfuse when configured, otherwise a no-op. Tracing must never break a request.

`trace_id` is always a uuid4 hex (even for Noop) so messages always get one; LangfuseTracer uses the
same id as the Langfuse trace id. Inputs/outputs may contain source code: they are sent only to
Langfuse and are never logged locally (we log only exception class names).
"""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from typing import Any, Protocol

from app.config import get_settings
from app.mcp.redact import redact

log = logging.getLogger(__name__)


class Span(Protocol):
    def end(self, output: Any = None, level: str | None = None) -> None: ...


class Trace(Protocol):
    trace_id: str

    def span(self, name: str, input: Any = None): ...  # context manager yielding a Span
    def generation(self, name: str, model: str | None = None, input: Any = None): ...
    def end(self, output: Any = None) -> None: ...
    def flush(self) -> None: ...


class Tracer(Protocol):
    def start_trace(self, name: str, input: Any = None, metadata: dict | None = None) -> Trace: ...


def new_trace_id() -> str:
    return uuid.uuid4().hex


class _NoopSpan:
    def end(self, output: Any = None, level: str | None = None) -> None:
        return None


class NoopTrace:
    def __init__(self, trace_id: str | None = None):
        self.trace_id = trace_id or new_trace_id()

    @contextmanager
    def span(self, name: str, input: Any = None):
        yield _NoopSpan()

    @contextmanager
    def generation(self, name: str, model: str | None = None, input: Any = None):
        yield _NoopSpan()

    def end(self, output: Any = None) -> None:
        return None

    def flush(self) -> None:
        return None


class NoopTracer:
    def start_trace(self, name: str, input: Any = None, metadata: dict | None = None) -> NoopTrace:
        return NoopTrace()


def _safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as exc:  # noqa: BLE001
        log.warning("tracing call failed: %s", type(exc).__name__)
        return None


class _LangfuseSpan:
    def __init__(self, obj: Any):
        self._obj = obj

    def end(self, output: Any = None, level: str | None = None) -> None:
        kw: dict[str, Any] = {}
        if output is not None:
            kw["output"] = redact(output)
        if level is not None:
            kw["level"] = level
        _safe(lambda: self._obj.end(**kw))


class LangfuseTrace:
    def __init__(self, client: Any, trace_id: str, name: str, input: Any, metadata: dict | None):
        self.trace_id = trace_id
        self._client = client
        _safe(lambda: client.trace(
            id=trace_id, name=name, input=redact(input), metadata=redact(metadata)))

    def _observe(self, kind: str, name: str, **kw: Any):
        @contextmanager
        def cm():
            safe_kw = {k: (redact(v) if k == "input" else v) for k, v in kw.items()}
            obj = _safe(
                lambda: getattr(self._client, kind)(trace_id=self.trace_id, name=name, **safe_kw)
            )
            span = _LangfuseSpan(obj)
            try:
                yield span
            except BaseException:
                span.end(level="ERROR")  # no exception text: it might contain prompts
                raise
            else:
                span.end()

        return cm()

    def span(self, name: str, input: Any = None):
        return self._observe("span", name, input=input)

    def generation(self, name: str, model: str | None = None, input: Any = None):
        return self._observe("generation", name, model=model, input=input)

    def end(self, output: Any = None) -> None:
        _safe(lambda: self._client.trace(id=self.trace_id, output=redact(output)))

    def flush(self) -> None:
        _safe(self._client.flush)


class LangfuseTracer:
    def __init__(self, client: Any):
        self._client = client

    def start_trace(self, name: str, input: Any = None, metadata: dict | None = None):
        return LangfuseTrace(self._client, new_trace_id(), name, input, metadata)


def get_tracer() -> Tracer:
    s = get_settings()
    if s.langfuse_public_key and s.langfuse_secret_key and s.env != "test":
        try:
            import langfuse

            client = langfuse.Langfuse(
                public_key=s.langfuse_public_key,
                secret_key=s.langfuse_secret_key,
                host=s.langfuse_host,
            )
            return LangfuseTracer(client)
        except Exception as exc:  # noqa: BLE001
            log.warning("Langfuse unavailable (%s); tracing disabled", type(exc).__name__)
    return NoopTracer()
