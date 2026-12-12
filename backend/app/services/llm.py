"""LLM provider abstraction: Anthropic (real) and FakeLLM (deterministic, offline).

Source block contract (used by the chat service to build the user message and by FakeLLM to
parse it). Every retrieved chunk is wrapped as::

    <source id="1" path="backend/app/api/github.py" sha="0123456789abcdef" start="40" end="72"
    lines="40-72">...chunk text...</source>

(written on one line in practice). Attributes: ``id`` (opaque, unique per message), ``path``
(repo-relative), ``sha`` (full or abbreviated commit sha; only the first 7 chars appear in
citations), ``start`` / ``end`` (1-based inclusive line numbers). ``lines`` is informational
(``start-end``) and only used when ``start``/``end`` are absent. Attribute values must not contain
double quotes; the chat service must escape them.

Citation format, exactly: ``[path@sha7:start-end]``, e.g. ``[app/api/github.py@0123456:40-72]``.

Errors never carry request text, headers or the API key: only a fixed message and a category.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import get_settings

log = logging.getLogger(__name__)

Message = dict[str, str]  # {"role": "user"|"assistant", "content": str}


class LLMError(RuntimeError):
    """LLM call failed. `kind` is a coarse category; `retryable` hints the caller may retry."""

    def __init__(self, message: str, kind: str = "error", retryable: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Usage:
    """Final event of every stream."""

    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None


LLMEvent = TextDelta | Usage


@dataclass
class Completion:
    text: str
    usage: Usage


class LLMProvider(Protocol):
    @property
    def name(self) -> str: ...
    def stream(
        self, system: str, messages: list[Message], max_tokens: int = 1024
    ) -> Iterator[LLMEvent]: ...
    def complete(
        self, system: str, messages: list[Message], max_tokens: int = 1024
    ) -> Completion: ...


def _collect(events: Iterator[LLMEvent]) -> Completion:
    parts: list[str] = []
    usage = Usage()
    for ev in events:
        if isinstance(ev, TextDelta):
            parts.append(ev.text)
        else:
            usage = ev
    return Completion("".join(parts), usage)


class AnthropicProvider:
    def __init__(self, api_key: str | None = None, model: str | None = None, client: Any = None):
        settings = get_settings()
        self._model = model or settings.anthropic_model
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key or settings.anthropic_api_key)
        self._client = client

    @property
    def name(self) -> str:
        return self._model

    def stream(
        self, system: str, messages: list[Message], max_tokens: int = 1024
    ) -> Iterator[LLMEvent]:
        try:
            with self._client.messages.stream(
                model=self._model, max_tokens=max_tokens, system=system, messages=messages
            ) as s:
                for text in s.text_stream:
                    if text:
                        yield TextDelta(text)
                final = s.get_final_message()
            u = getattr(final, "usage", None)
            yield Usage(
                int(getattr(u, "input_tokens", 0) or 0),
                int(getattr(u, "output_tokens", 0) or 0),
                getattr(final, "stop_reason", None),
            )
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped; original message deliberately dropped
            raise _map_error(exc) from None

    def complete(self, system: str, messages: list[Message], max_tokens: int = 1024) -> Completion:
        return _collect(self.stream(system, messages, max_tokens))


def _map_error(exc: BaseException) -> LLMError:
    """Map SDK errors to LLMError using only the exception class and HTTP status."""
    status = getattr(exc, "status_code", None)
    cls = type(exc).__name__
    if status in (401, 403) or cls in ("AuthenticationError", "PermissionDeniedError"):
        return LLMError("LLM authentication failed", "auth")
    if status == 429 or cls == "RateLimitError":
        return LLMError("LLM rate limited", "rate_limit", retryable=True)
    if cls in ("APITimeoutError", "APIConnectionError"):
        return LLMError("LLM connection failed", "connection", retryable=True)
    if isinstance(status, int) and status >= 500:
        return LLMError("LLM provider unavailable", "unavailable", retryable=True)
    if status == 400 or cls == "BadRequestError":
        return LLMError("LLM rejected the request", "bad_request")
    return LLMError("LLM call failed", "error")


# --- Fake ---------------------------------------------------------------------------------------

_SOURCE_RE = re.compile(r"<source\b([^>]*)>(.*?)</source>", re.DOTALL)
_ATTR_RE = re.compile(r'([A-Za-z_][\w-]*)="([^"]*)"')
REFUSAL = "I couldn't find this in the indexed code."


@dataclass
class ParsedSource:
    id: str
    path: str
    sha: str
    start: int
    end: int
    text: str

    @property
    def citation(self) -> str:
        return f"[{self.path}@{self.sha[:7]}:{self.start}-{self.end}]"


def parse_sources(content: str) -> list[ParsedSource]:
    out: list[ParsedSource] = []
    for m in _SOURCE_RE.finditer(content):
        attrs = dict(_ATTR_RE.findall(m.group(1)))
        try:
            start, end = attrs.get("start"), attrs.get("end")
            if start is None or end is None:
                start, end = attrs["lines"].split("-", 1)
            out.append(
                ParsedSource(
                    attrs.get("id", ""),
                    attrs["path"],
                    attrs.get("sha", ""),
                    int(start),
                    int(end),
                    m.group(2).strip(),
                )
            )
        except (KeyError, ValueError):
            continue  # malformed block: skip
    return out


@dataclass
class FakeCall:
    system: str
    messages: list[Message]
    max_tokens: int


@dataclass
class FakeLLM:
    """Deterministic, offline. `responses` are consumed in order (str streamed as-is, or an
    Exception instance raised); once exhausted it answers extractively from the source blocks."""

    responses: list[str | Exception] = field(default_factory=list)
    max_sources: int = 3
    excerpt_chars: int = 160
    delta_chars: int = 12
    calls: list[FakeCall] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.responses = list(self.responses)

    @property
    def name(self) -> str:
        return "fake-llm"

    def _answer(self, messages: list[Message]) -> str:
        last = messages[-1]["content"] if messages else ""
        sources = parse_sources(last)
        if not sources:
            return REFUSAL
        lines = ["Based on the indexed code:"]
        for s in sources[: self.max_sources]:
            excerpt = " ".join(s.text.split())[: self.excerpt_chars]
            lines.append(f"- {excerpt} {s.citation}")
        return "\n".join(lines)

    def stream(
        self, system: str, messages: list[Message], max_tokens: int = 1024
    ) -> Iterator[LLMEvent]:
        self.calls.append(FakeCall(system, [dict(m) for m in messages], max_tokens))
        if self.responses:
            item = self.responses.pop(0)
            if isinstance(item, Exception):
                raise item
            text = item
        else:
            text = self._answer(messages)
        for i in range(0, len(text), self.delta_chars):
            yield TextDelta(text[i : i + self.delta_chars])
        prompt_chars = len(system) + sum(len(m["content"]) for m in messages)
        yield Usage(max(1, prompt_chars // 4), max(1, len(text) // 4), "end_turn")

    def complete(self, system: str, messages: list[Message], max_tokens: int = 1024) -> Completion:
        return _collect(self.stream(system, messages, max_tokens))


def get_llm() -> LLMProvider:
    s = get_settings()
    if s.anthropic_api_key and s.env != "test":
        return AnthropicProvider()
    return FakeLLM()
