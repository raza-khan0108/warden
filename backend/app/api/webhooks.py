"""GitHub webhook receiver (HMAC-verified). `/github/webhook` in api/github.py is an alias."""
import hashlib
import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Integration
from app.schemas import WebhookAck
from app.services import webhook_events as ev

router = APIRouter(tags=["github"])


def verify_signature(secret: str, body: bytes, header: str) -> bool:
    """Constant-time check of `X-Hub-Signature-256`; False if the secret is unset."""
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.encode(), expected.encode())


async def github_webhook(request: Request, db: Session = Depends(get_db)) -> WebhookAck:
    """Verifies `X-Hub-Signature-256` (HMAC-SHA256, constant-time); 401 if the secret is unset
    or the signature is bad. Events: `installation` (deleted removes the integration), `push`
    (default branch only -> incremental index job), `pull_request` / `issues` /
    `issue_comment` (-> issues job), `ping`. Others are ignored. 400 on malformed payloads;
    events for unconnected repos are ignored with 200."""
    secret = get_settings().github_webhook_secret
    if not secret:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Webhook secret not configured")
    body = await request.body()
    if not verify_signature(secret, body, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")

    event = request.headers.get("X-GitHub-Event", "")
    if event == "ping":
        return WebhookAck(status="handled")
    if event not in ("installation", "push", "pull_request", "issues", "issue_comment"):
        return WebhookAck(status="ignored")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ev.MalformedPayload("payload is not an object")
        if event == "installation":
            return _installation(db, payload)
        if event == "push":
            return WebhookAck(status=ev.handle_push(db, payload))
        return WebhookAck(status=ev.handle_issue_event(db, event, payload))
    except (ValueError, KeyError, TypeError, AttributeError):  # incl. MalformedPayload
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed payload") from None


def _installation(db: Session, payload: dict) -> WebhookAck:
    action = payload.get("action")
    inst_id = int(payload["installation"]["id"])
    if action == "deleted":
        # installation_id is globally unique; the HMAC-verified event identifies it.
        db.execute(delete(Integration).where(Integration.installation_id == inst_id))
        db.commit()
        return WebhookAck(status="handled")
    if action == "created":
        # Binding to an org happens in the install callback (needs the signed state).
        return WebhookAck(status="handled")
    return WebhookAck(status="ignored")


router.add_api_route(
    "/webhooks/github", github_webhook, methods=["POST"], response_model=WebhookAck,
    summary="GitHub App webhook",
)
