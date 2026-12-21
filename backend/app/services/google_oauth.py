"""Google OAuth (user login) clients. Tests use the Fake; Http is never called in tests.

Authorization-code flow with scopes `openid email profile`. The identity key is the stable `sub`
claim. An email is only trusted (stored) when Google reports `email_verified` true.
"""
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx

from app.config import get_settings


@dataclass
class GoogleUser:
    sub: str
    name: str | None = None
    email: str | None = None  # only ever set when email_verified was true
    avatar_url: str | None = None


class GoogleOAuthClient(Protocol):
    def authorize_url(self, state: str) -> str: ...

    def exchange_code(self, code: str) -> GoogleUser: ...


class HttpGoogleOAuthClient:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    def authorize_url(self, state: str) -> str:
        q = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "prompt": "select_account",
            }
        )
        return f"https://accounts.google.com/o/oauth2/v2/auth?{q}"

    def exchange_code(self, code: str) -> GoogleUser:
        with httpx.Client(timeout=10) as http:
            r = http.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.redirect_uri,
                },
            )
            r.raise_for_status()
            token = r.json().get("access_token")
            if not token:
                raise ValueError("Google did not return an access token")
            u = http.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {token}"},
            )
            u.raise_for_status()
            data = u.json()
        sub = data.get("sub")
        if not sub:
            raise ValueError("Google returned no subject")
        return _to_user(data)


def _to_user(data: dict) -> GoogleUser:
    verified = data.get("email_verified") is True or data.get("email_verified") == "true"
    return GoogleUser(
        sub=str(data["sub"]),
        name=data.get("name"),
        email=data.get("email") if verified else None,
        avatar_url=data.get("picture"),
    )


class FakeGoogleOAuthClient:
    """Deterministic stand-in. Code `fake` (or `fake:<sub>:<name>[:unverified]`) yields a user."""

    def authorize_url(self, state: str) -> str:
        return f"/auth/google/callback?{urlencode({'code': 'fake', 'state': state})}"

    def exchange_code(self, code: str) -> GoogleUser:
        parts = code.split(":")
        if parts[0] != "fake":
            raise ValueError("invalid code")
        sub = parts[1] if len(parts) > 1 else "g-1"
        name = parts[2] if len(parts) > 2 else "Fake Google"
        verified = not (len(parts) > 3 and parts[3] == "unverified")
        return _to_user(
            {
                "sub": sub, "name": name, "email": f"{sub}@example.com",
                "email_verified": verified, "picture": None,
            }
        )


def google_configured() -> bool:
    s = get_settings()
    return s.env == "test" or bool(s.google_client_id and s.google_client_secret)


def get_google_client() -> GoogleOAuthClient:
    s = get_settings()
    if s.env == "test":
        return FakeGoogleOAuthClient()
    return HttpGoogleOAuthClient(s.google_client_id, s.google_client_secret, s.google_redirect_uri)
