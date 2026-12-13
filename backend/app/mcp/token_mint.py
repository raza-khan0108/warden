"""Per-call, minimally scoped GitHub installation tokens for WRITE tools.

The token is requested for one repository with only the tool's permissions, returned to the
caller, used once, and never cached, stored or logged. Callers must keep it in a local variable."""
from __future__ import annotations

import httpx

from app.config import get_settings
from app.services.github_app import (
    GitHubError,
    _headers,
    _raise_for_status,
    _read_private_key,
    make_app_jwt,
)

FAKE_TOKEN = "fake-installation-token"


def mint_installation_token(
    installation_id: int,
    repo_full_name: str,
    permissions: dict[str, str],
    *,
    transport: httpx.BaseTransport | None = None,
) -> str:
    s = get_settings()
    if s.env == "test" and transport is None:
        return FAKE_TOKEN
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
        token = resp.json()["token"]
    except (ValueError, KeyError, TypeError):
        raise GitHubError("POST", path, resp.status_code, "invalid token response") from None
    return token
