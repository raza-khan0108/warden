"""GitHub OAuth (user login) clients. Tests use the Fake; Http is never called in tests."""
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx

from app.config import get_settings


@dataclass
class GitHubUser:
    id: int
    login: str
    email: str | None = None
    avatar_url: str | None = None


class GitHubOAuthClient(Protocol):
    def authorize_url(self, state: str) -> str: ...

    def exchange_code(self, code: str) -> GitHubUser: ...


class HttpGitHubOAuthClient:
    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret

    def authorize_url(self, state: str) -> str:
        q = urlencode(
            {"client_id": self.client_id, "state": state, "scope": "read:user user:email"}
        )
        return f"https://github.com/login/oauth/authorize?{q}"

    def exchange_code(self, code: str) -> GitHubUser:
        with httpx.Client(timeout=10) as http:
            r = http.post(
                "https://github.com/login/oauth/access_token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                },
                headers={"Accept": "application/json"},
            )
            r.raise_for_status()
            token = r.json().get("access_token")
            if not token:
                raise ValueError("GitHub did not return an access token")
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            u = http.get("https://api.github.com/user", headers=headers)
            u.raise_for_status()
            data = u.json()
        return GitHubUser(
            id=int(data["id"]),
            login=data["login"],
            email=data.get("email"),
            avatar_url=data.get("avatar_url"),
        )


class FakeGitHubOAuthClient:
    """Deterministic stand-in. Code `fake` (or `fake:<id>:<login>`) yields a user."""

    def authorize_url(self, state: str) -> str:
        return f"/auth/github/callback?{urlencode({'code': 'fake', 'state': state})}"

    def exchange_code(self, code: str) -> GitHubUser:
        parts = code.split(":")
        if parts[0] != "fake":
            raise ValueError("invalid code")
        gid = int(parts[1]) if len(parts) > 1 else 1
        login = parts[2] if len(parts) > 2 else "fake-user"
        return GitHubUser(
            id=gid, login=login, email=f"{login}@example.com", avatar_url=None
        )


def get_oauth_client() -> GitHubOAuthClient:
    s = get_settings()
    if s.env == "test":
        return FakeGitHubOAuthClient()
    return HttpGitHubOAuthClient(s.github_client_id, s.github_client_secret)
