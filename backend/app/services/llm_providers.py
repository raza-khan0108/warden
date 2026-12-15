"""OpenAI-compatible chat-completions provider (Ollama, Groq, Gemini) over httpx streaming SSE.

Errors are mapped to LLMError with a fixed message and a coarse `kind`; request text, headers
and API keys never appear in messages or logs. A Retry-After header is captured on 429.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx

from app.config import get_settings
from app.services.llm import (
    Completion,
    LLMError,
    LLMEvent,
    Message,
    ProviderSpec,
    TextDelta,
    Usage,
    _collect,
    estimate_tokens,
    parse_retry_after,
)

log = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


def map_http_status(status: int, retry_after: Any = None) -> LLMError:
    if status in (401, 403):
        return LLMError("LLM authentication failed", "auth")
    if status == 429:
        ra = parse_retry_after(retry_after)
        return LLMError("LLM rate limited", "rate_limit", retryable=True, retry_after=ra)
    if status >= 500 or status == 408:
        return LLMError("LLM provider unavailable", "unavailable", retryable=True)
    if status in (400, 404, 413, 422):
        return LLMError("LLM rejected the request", "bad_request")
    return LLMError("LLM call failed", "error")


class OpenAICompatProvider:
    def __init__(
        self,
        spec: ProviderSpec,
        base_url: str,
        api_key: str = "",
        *,
        requires_key: bool = True,
        client: httpx.Client | None = None,
        timeout: float | None = None,
        stall_timeout: float | None = None,
        extra_body: dict | None = None,
        json_mode_supported: bool = True,
    ):
        self._spec = spec
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._requires_key = requires_key
        self._client = client
        self._timeout = timeout if timeout is not None else get_settings().llm_timeout_seconds
        # Longest wait for any single chunk (httpx read timeout). A hung free tier then fails over
        # in seconds instead of after the full request timeout. It also bounds gaps mid-stream.
        self._stall_timeout = stall_timeout
        self._extra_body = dict(extra_body or {})
        self._json_mode_supported = json_mode_supported

    @property
    def name(self) -> str:
        return self._spec.model

    @property
    def spec(self) -> ProviderSpec:
        return self._spec

    @property
    def configured(self) -> bool:
        return bool(self._api_key) or not self._requires_key

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self._api_key:
            h["Authorization"] = f"Bearer {self._api_key}"
        return h

    def stream(
        self, system: str, messages: list[Message], max_tokens: int = 1024,
        json_mode: bool = False,
    ) -> Iterator[LLMEvent]:
        body = {
            "model": self._spec.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            **self._extra_body,
        }
        json_mode = json_mode and self._json_mode_supported  # per-provider opt-out (see config)
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        prompt_chars = len(system) + sum(len(m["content"]) for m in messages)
        url = f"{self._base_url}/chat/completions"
        client = self._client or httpx.Client(
            timeout=httpx.Timeout(
                self._timeout, connect=10.0,
                read=self._stall_timeout or self._timeout,
            )
        )
        out_chars = 0
        usage_in = usage_out = None
        stop: str | None = None
        try:
            resp_cm = client.stream("POST", url, json=body, headers=self._headers())
            resp = resp_cm.__enter__()
            if resp.status_code == 400 and json_mode:
                # Provider/model may not support response_format: retry once without it.
                resp_cm.__exit__(None, None, None)
                log.warning("llm json_mode rejected provider=%s; retrying without it",
                            self._spec.name)
                body.pop("response_format", None)
                resp_cm = client.stream("POST", url, json=body, headers=self._headers())
                resp = resp_cm.__enter__()
            try:
                if resp.status_code >= 400:
                    raise map_http_status(resp.status_code, resp.headers.get("retry-after"))
                for line in resp.iter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    u = chunk.get("usage")
                    if isinstance(u, dict):
                        usage_in = int(u.get("prompt_tokens") or 0)
                        usage_out = int(u.get("completion_tokens") or 0)
                    for choice in chunk.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            out_chars += len(text)
                            yield TextDelta(text)
                        if choice.get("finish_reason"):
                            stop = choice["finish_reason"]
            finally:
                resp_cm.__exit__(None, None, None)
        except LLMError:
            raise
        except httpx.HTTPError:
            raise LLMError("LLM connection failed", "connection", retryable=True) from None
        except Exception:  # noqa: BLE001 - original message deliberately dropped
            raise LLMError("LLM call failed", "error") from None
        finally:
            if self._client is None:
                client.close()
        yield Usage(
            usage_in if usage_in is not None else estimate_tokens("x" * prompt_chars),
            usage_out if usage_out is not None else max(1, out_chars // 3),
            stop or "end_turn",
        )

    def complete(
        self, system: str, messages: list[Message], max_tokens: int = 1024,
        json_mode: bool = False,
    ) -> Completion:
        return _collect(self.stream(system, messages, max_tokens, json_mode=json_mode))
