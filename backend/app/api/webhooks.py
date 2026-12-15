"""GitHub webhook receiver (HMAC-verified). `/github/webhook` in api/github.py is an alias."""
import hashlib
import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.schemas import WebhookAck
from app.services import installations as inst_svc
from app.services import webhook_events as ev
from app.services.github_app import GitHubError

router = APIRouter(tags=["github"])


def verify_signature(secret: str, body: bytes, header: str) -> bool:
    """Constant-time check of `X-Hub-Signature-256`; False if the secret is unset."""
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.encode(), expected.encode())


async def github_webhook(request: Request, db: Session = Depends(get_db)) -> WebhookAck:
    """Verifies `X-Hub-Signature-256` (HMAC-SHA256, constant-time); 401 if the secret is unset
    or the signature is bad. Events: `installation` (created/deleted/suspend/unsuspend/
    new_permissions_accepted; deleted revokes the org's repos and removes the integration),
    `installation_repositories` (added/removed -> reconcile repo access), `repository`
    (renamed/transferred/privatized/deleted), `push`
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
    delivery_id = (request.headers.get("X-GitHub-Delivery") or "").strip()[:128] or None
    if event == "ping":
        return WebhookAck(status="handled")
    if event not in ("installation", "installation_repositories", "repository", "push",
                     "pull_request", "issues", "issue_comment"):
        return WebhookAck(status="ignored")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ev.MalformedPayload("payload is not an object")
        if event == "installation":
            return _installation(db, payload)
        if event == "installation_repositories":
            return _installation_repositories(db, payload)
        if event == "repository":
            return _repository(db, payload)
        if event == "push":
            return WebhookAck(status=ev.handle_push(db, payload, delivery_id))
        return WebhookAck(status=ev.handle_issue_event(db, event, payload, delivery_id))
    except (ValueError, KeyError, TypeError, AttributeError):  # incl. MalformedPayload
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed payload") from None


def _installation_id(payload: dict) -> int:
    return int(payload["installation"]["id"])


def _reconcile(db: Session, inst_id: int) -> bool:
    integ = inst_svc.integration_for_installation(db, inst_id)
    if integ is None:
        return False
    try:
        inst_svc.reconcile(db, integ)
    except GitHubError:
        # Fail safe: if GitHub cannot be listed now, do not guess; a later event re-syncs.
        return False
    return True


def _installation(db: Session, payload: dict) -> WebhookAck:
    action = payload.get("action")
    inst_id = _installation_id(payload)
    if action == "deleted":
        inst_svc.deleted(db, inst_id)  # idempotent: unknown installation is a no-op
        return WebhookAck(status="handled")
    if action == "created":
        # Binding to an org happens in the install callback (needs the signed state).
        return WebhookAck(status="handled")
    if action == "suspend":
        inst_svc.suspend(db, inst_id)
        return WebhookAck(status="handled")
    if action == "unsuspend":
        inst_svc.unsuspend(db, inst_id)
        return WebhookAck(status="handled")
    if action == "new_permissions_accepted":
        _reconcile(db, inst_id)
        return WebhookAck(status="handled")
    return WebhookAck(status="ignored")


def _installation_repositories(db: Session, payload: dict) -> WebhookAck:
    if payload.get("action") not in ("added", "removed"):
        return WebhookAck(status="ignored")
    _reconcile(db, _installation_id(payload))
    return WebhookAck(status="handled")


def _repository(db: Session, payload: dict) -> WebhookAck:
    action = payload.get("action")
    if action not in ("renamed", "transferred", "privatized", "publicized", "deleted"):
        return WebhookAck(status="ignored")
    repo = payload["repository"]
    if not isinstance(repo, dict):
        raise ev.MalformedPayload("bad repository")
    inst = payload.get("installation")
    inst_id = int(inst["id"]) if isinstance(inst, dict) and "id" in inst else None
    inst_svc.repository_event(db, inst_id, action, repo)
    if action == "transferred" and inst_id is not None:
        _reconcile(db, inst_id)  # a transfer may take the repo out of the installation
    return WebhookAck(status="handled")


router.add_api_route(
    "/webhooks/github", github_webhook, methods=["POST"], response_model=WebhookAck,
    summary="GitHub App webhook",
)
