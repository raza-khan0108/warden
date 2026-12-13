"""Secret scrubbing. Applied before ANYTHING is written to tool_calls or audit_logs, and to
exception messages. Scrubs token-shaped strings, PEM blocks, configured secret values, and the
values of secret-looking dict keys, recursively through str/dict/list/tuple."""
from __future__ import annotations

import re
from typing import Any

from app.config import get_settings

REDACTED = "[REDACTED]"
_MAX_DEPTH = 25

_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z0-9 ]*-----.*?(?:-----END [A-Z0-9 ]*-----|\Z)", re.DOTALL),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
]
_SECRET_KEY = re.compile(
    r"(?i)(token|secret|password|passwd|authorization|api[_-]?key|private[_-]?key|credential)"
)
_MIN_SECRET_LEN = 8


def _configured_secrets() -> list[str]:
    s = get_settings()
    vals = [
        s.secret_key, s.github_webhook_secret, s.github_client_secret, s.anthropic_api_key,
        s.groq_api_key, s.gemini_api_key, s.voyage_api_key, s.langfuse_secret_key,
    ]
    return sorted({v for v in vals if v and len(v) >= _MIN_SECRET_LEN}, key=len, reverse=True)


def redact_text(text: str) -> str:
    # Postgres jsonb/text cannot store NUL; a model-emitted \x00 must not crash the gateway.
    text = text.replace("\x00", "")
    for secret in _configured_secrets():
        text = text.replace(secret, REDACTED)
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
