"""Shared helpers for the PR review trigger/API/acceptance tests."""
import hashlib
import hmac
import json

from sqlalchemy import select

from app.models import PrReview

SECRET = "whsec-test"
SHA1, SHA2 = "a" * 40, "b" * 40


def post_event(client, payload, event="pull_request", delivery="d-1"):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/github", content=body, headers={
        "X-GitHub-Event": event, "X-Hub-Signature-256": sig, "X-GitHub-Delivery": delivery,
        "Content-Type": "application/json"})


def pr_payload(repo, number=5, action="opened", sha=SHA1, draft=False, state="open"):
    return {"action": action, "number": number,
            "pull_request": {"number": number, "draft": draft, "state": state,
                             "head": {"sha": sha}},
            "repository": {"id": repo.github_repo_id, "full_name": repo.full_name}}


def reviews(db, org=None):
    db.expire_all()
    q = select(PrReview).order_by(PrReview.created_at, PrReview.id)
    if org is not None:
        q = q.where(PrReview.org_id == org.id)
    return list(db.scalars(q))
