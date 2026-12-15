"""Scoped GitHub installation tokens minted by the gateway.

WRITE tokens: requested per call for one repository with only the tool's permissions, used once,
NEVER cached, stored or logged. Callers keep them in a local variable and call `release_token`.

READ tokens: same scoping (one repository + the tool's read permissions) but cached for a short
TTL (READ_TOKEN_TTL_SECONDS, default 60 s) in memory, keyed by (installation, repo name, sorted
permissions) so one permission set or repo never receives another's token. Write tokens never
enter this cache.

Every minted token is registered with the redactor (so it is scrubbed from logs, DB rows,
traces) until its TTL ends or it is released."""
from __future__ import annotations

import threading
import time
from typing import Callable

import httpx

from app.config import get_settings
from app.mcp.redact import register_secret, unregister_secret
from app.safety import fakes_allowed
from app.services.github_app import (
    GitHubError,
    _headers,
    _raise_for_status,
    _read_private_key,
    make_app_jwt,
)

FAKE_TOKEN = "fake-installation-token"
_WRITE_REGISTER_TTL = 3600.0  # GitHub installation tokens live one hour
_READ_REGISTER_MARGIN = 120.0  # keep scrubbing a read token a bit past its cache lifetime

_read_cache: dict[tuple[int, str, tuple[tuple[str, str], ...]], tuple[str, float]] = {}
_read_lock = threading.Lock()


def clear_read_token_cache() -> None:
    with _read_lock:
        _read_cache.clear()


def release_token(token: str | None) -> None:
    """Stop scrubbing a one-shot token once it is spent (it is expired/unused by then)."""
    unregister_secret(token)


def _mint(
    installation_id: int,
    repo_full_name: str,
    permissions: dict[str, str],
    transport: httpx.BaseTransport | None,
) -> str:
    s = get_settings()
    repo_name = repo_full_name.split("/", 1)[1]
    path = f"/app/installations/{int(installation_id)}/access_tokens"
    app_jwt = make_app_jwt(s.github_app_id, _read_private_key())
    body = {"repositories": [repo_name], "permissions": dict(permissions)}
    try:
        with httpx.Client(
            base_url=s.github_api_url.rstrip("/"), timeout=30, transport=transport
        ) as c:
            resp = c.post(path, json=body, headers=_headers(app_jwt, bearer=True))
    except httpx.HTTPError as e:
        raise GitHubError("POST", path, None, type(e).__name__) from None
    _raise_for_status(resp, "POST", path)
    try:
        return resp.json()["token"]
    except (ValueError, KeyError, TypeError):
        raise GitHubError("POST", path, resp.status_code, "invalid token response") from None


def mint_installation_token(
    installation_id: int,
    repo_full_name: str,
    permissions: dict[str, str],
    *,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """WRITE token: fresh every call, never cached."""
    if transport is None and fakes_allowed():
        return FAKE_TOKEN
    token = _mint(installation_id, repo_full_name, permissions, transport)
    register_secret(token, _WRITE_REGISTER_TTL)
    return token


def mint_read_token(
    installation_id: int,
    repo_full_name: str,
    permissions: dict[str, str],
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """READ token scoped to one repo + exactly these permissions, cached for a short TTL."""
    if transport is None and fakes_allowed():
        return FAKE_TOKEN
    ttl = max(0, get_settings().read_token_ttl_seconds)
    key = (int(installation_id), repo_full_name.split("/", 1)[1],
           tuple(sorted(dict(permissions).items())))
    now = clock()
    with _read_lock:
        hit = _read_cache.get(key)
        if hit is not None and hit[1] > now:
            return hit[0]
    token = _mint(installation_id, repo_full_name, permissions, transport)
    register_secret(token, ttl + _READ_REGISTER_MARGIN)
    if ttl:
        with _read_lock:
            _read_cache[key] = (token, now + ttl)
            if len(_read_cache) > 512:  # bound memory: drop expired, then oldest
                for k in [k for k, v in _read_cache.items() if v[1] <= now]:
                    del _read_cache[k]
                while len(_read_cache) > 512:
                    _read_cache.pop(next(iter(_read_cache)))
    return token
