"""Authentication: GitHub and Google OAuth login, logout, and current-user."""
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
from app.schemas import ProvidersOut, UserOut, WorkspaceOut
from app.services.github_oauth import GitHubOAuthClient, get_oauth_client
from app.services.google_oauth import GoogleOAuthClient, get_google_client, google_configured
from app.services.orgs import OrgError, ensure_personal_workspace
from app.services.sessions import COOKIE_NAME, MAX_AGE_SECONDS, create_session_token

router = APIRouter(tags=["auth"])

STATE_COOKIE = "warden_oauth_state"
STATE_MAX_AGE = 600


def _state_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt="warden-oauth-state")


def _secure() -> bool:
    return get_settings().env not in ("development", "test")


def _login_redirect(authorize_url: str) -> RedirectResponse:
    """Sets a signed, short-lived CSRF state cookie and redirects to the provider."""
    state = secrets.token_urlsafe(32)
    resp = RedirectResponse(authorize_url(state), status_code=status.HTTP_302_FOUND)
    resp.set_cookie(
        STATE_COOKIE,
        _state_serializer().dumps(state),
        max_age=STATE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_secure(),
    )
    return resp


def _check_state(request: Request, state: str | None) -> None:
    """400 unless `state` matches the signed, unexpired state cookie set at login."""
    cookie = request.cookies.get(STATE_COOKIE)
    try:
        expected = _state_serializer().loads(cookie or "", max_age=STATE_MAX_AGE)
    except BadSignature:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid OAuth state") from None
    if not state or not secrets.compare_digest(expected, state):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid OAuth state")


def _finish_login(db: Session, user: User) -> RedirectResponse:
    """Ensures the personal workspace, sets the session cookie, redirects to the home page."""
    try:
        ensure_personal_workspace(db, user)
    except OrgError:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Could not set up workspace"
        ) from None
    resp = RedirectResponse(
        get_settings().frontend_url + "/home", status_code=status.HTTP_302_FOUND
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


@router.get(
    "/auth/providers", response_model=ProvidersOut, summary="Which sign-in providers are enabled"
)
def providers() -> ProvidersOut:
    """True for a provider once its client id and secret are configured (always true in tests)."""
    s = get_settings()
    return ProvidersOut(
        github=s.env == "test" or bool(s.github_client_id and s.github_client_secret),
        google=google_configured(),
    )


@router.get("/auth/github/login", summary="Start GitHub login")
def github_login(client: GitHubOAuthClient = Depends(get_oauth_client)) -> RedirectResponse:
    """Sets a signed, short-lived CSRF state cookie and redirects to GitHub."""
    return _login_redirect(client.authorize_url)


@router.get("/auth/github/callback", summary="GitHub OAuth callback")
def github_callback(
    request: Request,
    code: str,
    state: str,
    db: Session = Depends(get_db),
    client: GitHubOAuthClient = Depends(get_oauth_client),
) -> RedirectResponse:
    """Verifies the CSRF state, upserts the user by GitHub id, ensures their personal workspace,
    sets the session cookie and redirects to the frontend home page."""
    _check_state(request, state)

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
    return _finish_login(db, user)


@router.get("/auth/google/login", summary="Start Google login")
def google_login(client: GoogleOAuthClient = Depends(get_google_client)) -> RedirectResponse:
    """Sets a signed, short-lived CSRF state cookie and redirects to Google (503 if Google
    sign-in is not configured)."""
    if not google_configured():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in is not configured")
    return _login_redirect(client.authorize_url)


@router.get("/auth/google/callback", summary="Google OAuth callback")
def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
    client: GoogleOAuthClient = Depends(get_google_client),
) -> RedirectResponse:
    """Verifies the CSRF state, upserts the user by Google `sub` (email stored only if Google
    verified it), ensures their personal workspace, sets the session cookie and redirects to the
    frontend home page. If Google reports an error (e.g. the user declined), redirects to
    `/login?error=access_denied` instead."""
    if error:
        resp = RedirectResponse(
            get_settings().frontend_url + "/login?error=access_denied",
            status_code=status.HTTP_302_FOUND,
        )
        resp.delete_cookie(STATE_COOKIE)
        return resp
    _check_state(request, state)
    if not code:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Missing authorization code")

    try:
        g = client.exchange_code(code)
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Google code exchange failed") from None

    login = g.name or (g.email or "").split("@")[0] or "google-user"
    user = db.scalar(select(User).where(User.google_sub == g.sub))
    if user is None:
        user = User(google_sub=g.sub, login=login, email=g.email, avatar_url=g.avatar_url)
        db.add(user)
    else:
        user.login = login
        user.email = g.email or user.email
        user.avatar_url = g.avatar_url or user.avatar_url
    db.commit()
    return _finish_login(db, user)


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


@router.get("/me/workspace", response_model=WorkspaceOut, summary="My personal workspace")
def my_workspace(user: User = Depends(current_user), db: Session = Depends(get_db)) -> WorkspaceOut:
    """Returns `{org_id}` of the caller's personal workspace, creating it if it is missing.
    401 if not signed in."""
    try:
        org = ensure_personal_workspace(db, user)
    except OrgError as e:
        raise HTTPException(e.status_code, e.detail) from None
    return WorkspaceOut(org_id=org.id)
