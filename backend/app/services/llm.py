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

    def __init__(
        self,
        message: str,
        kind: str = "error",
        retryable: bool = False,
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.retry_after = retry_after  # seconds, from a Retry-After header when present


DATA_POLICIES = ("local", "paid_no_training", "public_only")
PRIVATE_OK_POLICIES = frozenset({"local", "paid_no_training"})


@dataclass(frozen=True)
class ProviderSpec:
    """Static facts about a provider. 0 on a limit means unlimited / not set."""

    name: str  # provider id used in LLM_CHAIN: ollama | groq | gemini | anthropic | fake
    model: str
    data_policy: str = "public_only"  # local | paid_no_training | public_only
    rpm: int = 0
    tpm: int = 0
    rpd: int = 0
    max_request_tokens: int = 0


def estimate_tokens(text: str) -> int:
    """Conservative (over-)estimate without a tokenizer or network: ~3 chars per token."""
    return -(-len(text) // 3)


def parse_retry_after(value: Any) -> float | None:
    """Seconds from a Retry-After header value; HTTP-date form is ignored. Capped at 1 hour."""
    try:
        secs = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return min(max(secs, 0.0), 3600.0)


def _setting(name: str, default: Any) -> Any:
    return getattr(get_settings(), name, default)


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

    @property
    def spec(self) -> ProviderSpec:
        return ProviderSpec(
            "anthropic",
            self._model,
            _setting("anthropic_data_policy", "paid_no_training"),
            _setting("anthropic_rpm", 0),
            _setting("anthropic_tpm", 0),
            _setting("anthropic_rpd", 0),
            _setting("anthropic_max_request_tokens", 0),
        )

    @property
    def configured(self) -> bool:
        return True  # constructed only with a key (or an injected client)

    def stream(
        self, system: str, messages: list[Message], max_tokens: int = 1024,
        json_mode: bool = False,  # no native JSON mode here: callers use the tolerant parser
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
        headers = getattr(getattr(exc, "response", None), "headers", None)
        ra = parse_retry_after(headers.get("retry-after")) if headers is not None else None
        return LLMError("LLM rate limited", "rate_limit", retryable=True, retry_after=ra)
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
    json_modes: list[bool] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.responses = list(self.responses)

    @property
    def name(self) -> str:
        return "fake-llm"

    @property
    def spec(self) -> ProviderSpec:
        return ProviderSpec("fake", "fake-llm", _setting("fake_data_policy", "local"))

    @property
    def configured(self) -> bool:
        return True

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
        self, system: str, messages: list[Message], max_tokens: int = 1024,
        json_mode: bool = False,
    ) -> Iterator[LLMEvent]:
        self.json_modes.append(json_mode)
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
    """ENV=test: fake only (tests inject their own). LLM_CHAIN set: the failover router.
    Otherwise anthropic if a key is set, else fake."""
    s = get_settings()
    if s.env == "test":
        return FakeLLM()
    chain = (getattr(s, "llm_chain", "") or "").strip()
    if chain:
        from app.services.llm_router import build_router

        return build_router(chain)
    if s.anthropic_api_key:
        return AnthropicProvider()
    return FakeLLM()
