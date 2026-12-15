"""LLM router: ordered provider chain with privacy gating, limits, cooldowns and failover.

Selection per request: take the chain in order; drop providers whose data policy is not allowed
for the request (private => only `local` / `paid_no_training`), then skip unconfigured
(missing key), cooled-down, breaker-open or over-limit providers. The first remaining provider
is called. If it fails with a retryable/provider error BEFORE its first text delta, the next one
is tried; after the first delta a failure ends the stream with that LLMError (tokens already
shown cannot be unsaid). If nothing is left, LLMError(kind="no_provider") is raised.

Context budgeting: callers may pass `builder(budget_tokens) -> (messages, hits_used)`; it is
re-run for every provider attempt so each gets a request that fits its own limits. The attempt's
`Routed` event reports the provider and what was actually sent.

Errors and logs carry provider names and categories only, never request text or keys.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings
from app.services.llm import (
    PRIVATE_OK_POLICIES,
    Completion,
    LLMError,
    Message,
    ProviderSpec,
    TextDelta,
    Usage,
    estimate_tokens,
)
from app.services.llm_limits import LimitManager, get_limit_manager
from app.services.llm_providers import GEMINI_BASE_URL, GROQ_BASE_URL, OpenAICompatProvider

log = logging.getLogger(__name__)

Builder = Callable[[int], "tuple[list[Message], Any]"]
UNBOUNDED_BUDGET = 1_000_000

NO_LOCAL_MESSAGE = (
    "No LLM provider is allowed for this private repository. Run Ollama locally "
    "(docker compose --profile llm up, then set LLM_CHAIN=ollama,...) or configure a paid "
    "no-training provider (e.g. ANTHROPIC_API_KEY with LLM_CHAIN=anthropic); free public-only "
    "providers (groq, gemini) are never used for private code."
)
NO_AVAILABLE_MESSAGE = (
    "No LLM provider is available right now (not configured, rate limited or cooling down). "
    "Retry shortly or check LLM_CHAIN and provider keys."
)


@dataclass(frozen=True)
class Routed:
    """Emitted at the start of each provider attempt: who is answering and what was sent."""

    provider: str
    model: str
    hits_used: Any = None
    input_tokens_est: int = 0


def spec_of(p: Any) -> ProviderSpec:
    spec = getattr(p, "spec", None)
    if isinstance(spec, ProviderSpec):
        return spec
    name = str(getattr(p, "name", "custom"))
    return ProviderSpec(name, name, "local")  # bare test doubles / injected local providers


def is_configured(p: Any) -> bool:
    return bool(getattr(p, "configured", True))


@dataclass
class LLMRouter:
    providers: list[Any]
    limits: LimitManager = field(default_factory=get_limit_manager)
    output_reserve: int | None = None
    last_provider: str | None = None  # provider id (spec.name) that answered last
    last_model: str | None = None

    # -- LLMProvider interface ------------------------------------------------------------
    @property
    def name(self) -> str:
        if self.last_model:
            return self.last_model
        return spec_of(self.providers[0]).model if self.providers else "none"

    def eligible(self, private: bool) -> list[Any]:
        out = []
        for p in self.providers:
            if private and spec_of(p).data_policy not in PRIVATE_OK_POLICIES:
                continue
            if is_configured(p):
                out.append(p)
        return out

    def chain_identity(self, private: bool) -> str:
        """Stable id of the providers/models a request could be served by (cache key part)."""
        return ",".join(f"{spec_of(p).name}:{spec_of(p).model}" for p in self.eligible(private))

    def budget_for(self, spec: ProviderSpec, system: str, max_tokens: int) -> int:
        caps = [c for c in (spec.max_request_tokens, spec.tpm) if c and c > 0]
        if not caps:
            return UNBOUNDED_BUDGET
        reserve = self.output_reserve if self.output_reserve is not None else max_tokens
        return max(min(caps) - max(reserve, max_tokens) - estimate_tokens(system), 0)

    def stream(
        self,
        system: str,
        messages: list[Message] | None = None,
        max_tokens: int = 1024,
        *,
        private: bool = False,
        builder: Builder | None = None,
        json_mode: bool = False,
    ) -> Iterator[Any]:
        eligible = self.eligible(private)
        if not eligible:
            if private and any(is_configured(p) for p in self.providers):
                raise LLMError(NO_LOCAL_MESSAGE, "no_provider")
            raise LLMError(
                NO_LOCAL_MESSAGE if private else NO_AVAILABLE_MESSAGE, "no_provider"
            )
        last_error: LLMError | None = None
        attempted = False
        for p in eligible:
            spec = spec_of(p)
            if builder is not None:
                msgs, used = builder(self.budget_for(spec, system, max_tokens))
            else:
                msgs, used = list(messages or []), None
            est = estimate_tokens(system) + sum(estimate_tokens(m["content"]) for m in msgs)
            reason = self.limits.try_acquire(spec, est + max_tokens)
            if reason is not None:
                log.info("llm skip provider=%s reason=%s", spec.name, reason)
                continue
            attempted = True
            started = False
            try:
                self.last_provider, self.last_model = spec.name, spec.model
                yield Routed(spec.name, spec.model, used, est)
                # only pass the flag when asked, so providers/doubles without it keep working
                kw = {"json_mode": True} if json_mode else {}
                for ev in p.stream(system, msgs, max_tokens, **kw):
                    if isinstance(ev, TextDelta):
                        started = True
                    yield ev
                self.limits.record_success(spec.name)
                return
            except LLMError as e:
                self._record(spec, e)
                log.warning(
                    "llm provider failed provider=%s kind=%s started=%s",
                    spec.name, e.kind, started,
                )
                if started:
                    raise
                last_error = e
            except GeneratorExit:
                self.limits.release_probe(spec.name)
                raise
            except Exception:
                self.limits.record_failure(spec.name)
                raise
        if last_error is not None and attempted:
            raise last_error
        raise LLMError(NO_AVAILABLE_MESSAGE, "no_provider", retryable=True)

    def _record(self, spec: ProviderSpec, e: LLMError) -> None:
        if e.kind == "rate_limit":
            self.limits.cool_down(spec.name, e.retry_after)
            self.limits.release_probe(spec.name)
        elif e.kind == "bad_request":
            self.limits.release_probe(spec.name)
        else:
            self.limits.record_failure(spec.name)

    def complete(
        self,
        system: str,
        messages: list[Message],
        max_tokens: int = 1024,
        *,
        private: bool = False,
        json_mode: bool = False,
    ) -> Completion:
        parts: list[str] = []
        usage = Usage()
        for ev in self.stream(system, messages, max_tokens, private=private, json_mode=json_mode):
            if isinstance(ev, TextDelta):
                parts.append(ev.text)
            elif isinstance(ev, Usage):
                usage = ev
        return Completion("".join(parts), usage)


# -- construction ------------------------------------------------------------------------------


def build_provider(name: str) -> Any | None:
    s = get_settings()
    name = name.strip().lower()
    if name == "fake":
        from app.services.llm import FakeLLM

        return FakeLLM()
    if name == "anthropic":
        if not s.anthropic_api_key:
            spec = ProviderSpec("anthropic", s.anthropic_model, s.anthropic_data_policy)
            return _Unconfigured(spec)
        from app.services.llm import AnthropicProvider

        return AnthropicProvider()
    if name in ("ollama", "groq", "gemini"):
        spec = ProviderSpec(
            name,
            getattr(s, f"{name}_model"),
            getattr(s, f"{name}_data_policy"),
            getattr(s, f"{name}_rpm"),
            getattr(s, f"{name}_tpm"),
            getattr(s, f"{name}_rpd"),
            getattr(s, f"{name}_max_request_tokens"),
        )
        if name == "ollama":
            return OpenAICompatProvider(
                spec, s.ollama_base_url.rstrip("/") + "/v1", requires_key=False
            )
        base = GROQ_BASE_URL if name == "groq" else GEMINI_BASE_URL
        extra: dict = {}
        effort = getattr(s, f"{name}_reasoning_effort", "")
        if effort:
            extra["reasoning_effort"] = effort
        return OpenAICompatProvider(
            spec, base, getattr(s, f"{name}_api_key"),
            stall_timeout=getattr(s, f"{name}_stall_timeout", 0) or None,
            extra_body=extra,
            json_mode_supported=getattr(s, f"{name}_json_mode", True),
        )
    log.warning("llm chain: unknown provider %r ignored", name)
    return None


class _Unconfigured:
    """Placeholder for a chain entry whose key is missing; the router skips it."""

    configured = False

    def __init__(self, spec: ProviderSpec):
        self.spec = spec

    @property
    def name(self) -> str:
        return self.spec.model

    def stream(self, *a: Any, **k: Any):  # pragma: no cover - never called
        raise LLMError("LLM provider not configured", "auth")

    complete = stream


def build_router(chain: str | None = None, limits: LimitManager | None = None) -> LLMRouter:
    chain = get_settings().llm_chain if chain is None else chain
    providers = [p for p in (build_provider(n) for n in chain.split(",") if n.strip()) if p]
    return LLMRouter(providers, limits or get_limit_manager())
