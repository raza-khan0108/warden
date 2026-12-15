"""Authentication: GitHub OAuth login, logout, and current-user."""
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.config import get_settings
from app.db import get_db
from app.models import User
from app.schemas import UserOut
from app.services.github_oauth import GitHubOAuthClient, get_oauth_client
from app.services.sessions import COOKIE_NAME, MAX_AGE_SECONDS, create_session_token

router = APIRouter(tags=["auth"])

STATE_COOKIE = "warden_oauth_state"
STATE_MAX_AGE = 600


def _state_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt="warden-oauth-state")


def _secure() -> bool:
    return get_settings().env not in ("development", "test")


@router.get("/auth/github/login", summary="Start GitHub login")
def github_login(client: GitHubOAuthClient = Depends(get_oauth_client)) -> RedirectResponse:
    """Sets a signed, short-lived CSRF state cookie and redirects to GitHub."""
    state = secrets.token_urlsafe(32)
    resp = RedirectResponse(client.authorize_url(state), status_code=status.HTTP_302_FOUND)
    resp.set_cookie(
        STATE_COOKIE,
        _state_serializer().dumps(state),
        max_age=STATE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_secure(),
    )
    return resp


@router.get("/auth/github/callback", summary="GitHub OAuth callback")
def github_callback(
    request: Request,
    code: str,
    state: str,
    db: Session = Depends(get_db),
    client: GitHubOAuthClient = Depends(get_oauth_client),
) -> RedirectResponse:
    """Verifies the CSRF state, upserts the user by GitHub id, sets the session cookie."""
    cookie = request.cookies.get(STATE_COOKIE)
    try:
        expected = _state_serializer().loads(cookie or "", max_age=STATE_MAX_AGE)
    except BadSignature:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid OAuth state") from None
    if not secrets.compare_digest(expected, state):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid OAuth state")

    try:
        gh = client.exchange_code(code)
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "GitHub code exchange failed") from None

    # users are global (no org_id column)
    user = db.scalar(select(User).where(User.github_id == gh.id))
    if user is None:
        user = User(github_id=gh.id, login=gh.login, email=gh.email, avatar_url=gh.avatar_url)
        db.add(user)
    else:
        user.login = gh.login
        user.email = gh.email or user.email
        user.avatar_url = gh.avatar_url or user.avatar_url
    db.commit()

    resp = RedirectResponse(
        get_settings().frontend_url + "/orgs", status_code=status.HTTP_302_FOUND
    )
    resp.delete_cookie(STATE_COOKIE)
    resp.set_cookie(
        COOKIE_NAME,
        create_session_token(user.id),
        max_age=MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_secure(),
    )
    return resp


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Log out")
def logout() -> Response:
    """Clears the session cookie."""
    resp = Response(status_code=status.HTTP_204_NO_CONTENT)
    resp.delete_cookie(COOKIE_NAME)
    return resp


@router.get("/me", response_model=UserOut, summary="Current user")
def me(user: User = Depends(current_user)) -> User:
    """Returns the authenticated user, or 401."""
    return user
