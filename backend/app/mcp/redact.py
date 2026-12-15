"""Secret scrubbing. Applied before ANYTHING is written to tool_calls or audit_logs, to exception
messages, to log records (see RedactingFilter) and to traces. Scrubs token-shaped strings, PEM
blocks, the actual configured secret values, runtime secrets registered with `register_secret`
(e.g. minted installation tokens) in raw, base64 (standard/urlsafe, padded/unpadded), URL-encoded
(quote/quote_plus) and hex forms, and the values of secret-looking dict keys, recursively through
str/dict/list/tuple.

Known limit: an encoded form is matched only when the WHOLE secret was encoded on its own; a
secret base64-encoded in the middle of a larger blob (different alignment) is not recognised."""
from __future__ import annotations

import base64
import functools
import logging
import re
import threading
import time
from typing import Any
from urllib.parse import quote, quote_plus

from app.config import get_settings

REDACTED = "[REDACTED]"
_MAX_DEPTH = 25

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*-----.*?(?:-----END [A-Z0-9 ]*-----|\Z)", re.DOTALL),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{16,}"),  # Groq
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),  # Google / Gemini
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
]
_SECRET_KEY = re.compile(
    r"(?i)(token|secret|password|passwd|authorization|api[_-]?key|private[_-]?key|credential)"
)
_MIN_SECRET_LEN = 8


MAX_REGISTERED = 256  # registry size cap; oldest runtime secrets are evicted first


@functools.lru_cache(maxsize=1024)
def _variants(value: str) -> tuple[str, ...]:
    """Every encoded form of `value` we scrub (precomputed once per distinct secret)."""
    raw = value.encode("utf-8")
    forms = {value, quote(value, safe=""), quote_plus(value), raw.hex(), raw.hex().upper()}
    for enc in (base64.b64encode, base64.urlsafe_b64encode):
        b = enc(raw).decode("ascii")
        forms.update({b, b.rstrip("=")})
    return tuple(sorted((f for f in forms if len(f) >= _MIN_SECRET_LEN), key=len, reverse=True))


_lock = threading.Lock()
_runtime: dict[str, float | None] = {}  # secret -> monotonic expiry (None = until unregistered)
_snapshot: tuple[str, ...] | None = None


def _now() -> float:
    return time.monotonic()


def register_secret(value: str | None, ttl: float | None = None) -> None:
    """Scrub `value` (and its encoded forms) everywhere from now on. `ttl` seconds, or until
    `unregister_secret`. Values shorter than 8 characters are ignored."""
    global _snapshot
    if not value or len(value) < _MIN_SECRET_LEN:
        return
    with _lock:
        _runtime.pop(value, None)
        _runtime[value] = None if ttl is None else _now() + ttl
        while len(_runtime) > MAX_REGISTERED:
            _runtime.pop(next(iter(_runtime)))
        _snapshot = None


def unregister_secret(value: str | None) -> None:
    global _snapshot
    with _lock:
        if value in _runtime:
            del _runtime[value]
            _snapshot = None


def clear_registered_secrets() -> None:
    global _snapshot
    with _lock:
        _runtime.clear()
        _snapshot = None


def register_configured_secrets() -> None:
    """Startup hook: register the real configured secret values (also consulted live)."""
    for v in _configured_secrets():
        register_secret(v)


def _configured_secrets() -> list[str]:
    s = get_settings()
    vals = [
        s.secret_key, s.github_webhook_secret, s.github_client_secret, s.anthropic_api_key,
        s.groq_api_key, s.gemini_api_key, s.voyage_api_key, s.langfuse_secret_key,
        s.app_db_password,
    ]
    return [v for v in vals if v and len(v) >= _MIN_SECRET_LEN]


@functools.lru_cache(maxsize=8)
def _expand(secrets: tuple[str, ...]) -> tuple[str, ...]:
    out: set[str] = set()
    for v in secrets:
        out.update(_variants(v))
    return tuple(sorted(out, key=len, reverse=True))


def _all_variants() -> tuple[str, ...]:
    now = _now()
    with _lock:
        for k in [k for k, exp in _runtime.items() if exp is not None and exp <= now]:
            del _runtime[k]
        # Configured secrets are read live (settings can be reloaded); _expand is memoized on
        # the exact secret set, so the steady-state cost is one tuple build and a cache hit.
        return _expand(tuple(sorted(set(_runtime) | set(_configured_secrets()))))


def redact_text(text: str) -> str:
    # Postgres jsonb/text cannot store NUL; a model-emitted \x00 must not crash the gateway.
    text = text.replace("\x00", "")
    for variant in _all_variants():
        if variant in text:
            text = text.replace(variant, REDACTED)
    for pat in _PATTERNS:
        text = pat.sub(REDACTED, text)
    return text


def redact(value: Any, _depth: int = 0) -> Any:
    """Return a scrubbed deep copy of `value` (never mutates the input)."""
    if isinstance(value, str):
        return redact_text(value)
    if _depth >= _MAX_DEPTH:
        return REDACTED
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            ks = redact_text(str(k))
            if _SECRET_KEY.search(str(k)) and isinstance(v, (str, bytes)) and v:
                out[ks] = REDACTED
            else:
                out[ks] = redact(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact(v, _depth + 1) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(str(value))


def redact_exception(exc: BaseException, limit: int = 500) -> str:
    """`ExcType: message` with secrets scrubbed and length capped."""
    return redact_text(f"{type(exc).__name__}: {exc}")[:limit]


# ---------------------------------------------------------------- logging

class RedactingFilter(logging.Filter):
    """Scrubs the message, its %-args and any exception traceback of every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Keep the SHAPE of record.args: some formatters read it positionally (uvicorn's access
        # log unpacks a 5-tuple), so clearing it breaks logging for every request. Scrub the
        # template and each string argument in place instead of pre-formatting the message.
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        else:
            record.msg = redact_text(str(record.msg))
        args = record.args
        if isinstance(args, tuple):
            record.args = tuple(redact_text(a) if isinstance(a, str) else a for a in args)
        elif isinstance(args, dict):
            record.args = {
                k: (redact_text(v) if isinstance(v, str) else v) for k, v in args.items()
            }
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            except Exception:  # noqa: BLE001
                record.exc_text = None
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_text(record.stack_info)
        return True


_FILTER = RedactingFilter()
_factory_installed = False


def install_log_redaction() -> None:
    """Idempotent. A record-factory wrapper makes redaction apply to records from EVERY logger
    and handler (a filter on the root logger alone only sees records logged on the root)."""
    global _factory_installed
    root = logging.getLogger()
    if _FILTER not in root.filters:
        root.addFilter(_FILTER)
    if _factory_installed:
        return
    prev = logging.getLogRecordFactory()

    def factory(*a, **kw):
        rec = prev(*a, **kw)
        _FILTER.filter(rec)
        return rec

    logging.setLogRecordFactory(factory)
    _factory_installed = True
