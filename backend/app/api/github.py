"""GitHub App install flow and webhook (stubbed: no GitHub network calls)."""
import hashlib
import hmac
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import OrgContext, current_user, require_owner
from app.config import get_settings
from app.db import get_db
from app.models import Integration, User
from app.schemas import WebhookAck
from app.services import tenancy
from app.services.github_app import build_install_url

router = APIRouter(tags=["github"])

STATE_MAX_AGE = 600


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt="warden-github-install")


@router.get("/orgs/{org_id}/github/install", summary="Start GitHub App installation")
def install(ctx: OrgContext = Depends(require_owner)) -> RedirectResponse:
    """Owner only. 302 to the GitHub App install page with a signed, 10-minute state
    binding this org and the current user."""
    state = _serializer().dumps({"org": str(ctx.org_id), "user": str(ctx.user.id)})
    url = build_install_url(state)
    if url is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "GitHub App is not configured")
    return RedirectResponse(url, status_code=status.HTTP_302_FOUND)


@router.get("/github/install/callback", summary="GitHub App installation callback")
def install_callback(
    installation_id: int,
    state: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Verifies state, requires the session user to still own the org, and binds the
    installation to that org. 409 if the installation belongs to another org."""
    try:
        data = _serializer().loads(state, max_age=STATE_MAX_AGE)
        org_id = uuid.UUID(data["org"])
        state_user = uuid.UUID(data["user"])
    except (BadSignature, KeyError, ValueError, TypeError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired state") from None
    if state_user != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "State does not belong to this user")
    if not tenancy.is_owner(db, user.id, org_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Owner role required")

    # Global lookup by design: installation_id is globally unique, and we must detect
    # a binding to a different org.
    existing = db.scalar(select(Integration).where(Integration.installation_id == installation_id))
    if existing is not None and existing.org_id != org_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "Installation already bound to another org")

    integ = tenancy.get_integration(db, org_id, "github")  # org-scoped
    if integ is None:
        db.add(Integration(org_id=org_id, type="github", installation_id=installation_id))
    else:
        integ.installation_id = installation_id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Installation already bound to another org"
        ) from None
    return RedirectResponse(get_settings().frontend_url + "/orgs", status_code=302)


@router.post("/github/webhook", response_model=WebhookAck, summary="GitHub App webhook")
async def webhook(request: Request, db: Session = Depends(get_db)) -> WebhookAck:
    """Verifies `X-Hub-Signature-256` (HMAC-SHA256, constant-time). 401 if the secret is
    unset or the signature is bad. Handles `installation` `deleted`; all else is ignored."""
    secret = get_settings().github_webhook_secret
    if not secret:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Webhook secret not configured")
    body = await request.body()
    sig = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")

    if request.headers.get("X-GitHub-Event") != "installation":
        return WebhookAck(status="ignored")
    try:
        payload = json.loads(body)
        action = payload.get("action")
        inst_id = int(payload["installation"]["id"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed payload") from None

    if action == "deleted":
        # installation_id is globally unique; the HMAC-verified event identifies it.
        db.execute(delete(Integration).where(Integration.installation_id == inst_id))
        db.commit()
        return WebhookAck(status="handled")
    if action == "created":
        # Binding to an org happens in the install callback (needs the signed state).
        return WebhookAck(status="handled")
    return WebhookAck(status="ignored")
