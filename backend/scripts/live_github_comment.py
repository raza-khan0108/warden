"""LIVE one-comment GitHub write test through the real gateway path.

Run inside the backend container (dev stack, real GitHub App, real DB):

    docker compose exec -T -e RUN_LIVE_GITHUB_TEST=1 backend python scripts/live_github_comment.py

Posts exactly ONE comment on PR 2 of raza-khan0108/warden:
  gateway.execute -> pending_approval -> approve via the real HTTP API (in-process session
  cookie, never printed) -> real token mint -> HttpGitHubWriter. Then verifies through the
  GitHub API that exactly one comment with the marker exists, approves again and checks nothing
  was reposted. The comment is NOT deleted (the owner does that). Tokens are never printed.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os  # noqa: E402

REPO = "raza-khan0108/warden"
PR = 2


def main() -> int:
    if os.environ.get("RUN_LIVE_GITHUB_TEST") != "1":
        print("refusing: set RUN_LIVE_GITHUB_TEST=1")
        return 2
    from fastapi.testclient import TestClient
    from sqlalchemy import func, select

    from app.config import get_settings
    from app.db import SessionLocal
    from app.main import app
    from app.mcp import gateway
    from app.mcp.token_mint import mint_read_token
    from app.models import AuditLog, Membership, Repository, Role, ToolCall
    from app.safety import fakes_allowed
    from app.services.sessions import COOKIE_NAME, create_session_token

    if fakes_allowed():
        print("refusing: fake writes are enabled, this would not touch GitHub")
        return 2
    db = SessionLocal()
    repo = db.scalar(select(Repository).where(Repository.full_name == REPO))
    if repo is None or repo.access_status != "active":
        print("repo not connected/active")
        return 1
    owner = db.scalar(select(Membership).where(
        Membership.org_id == repo.org_id, Membership.role == Role.owner))
    org_id = repo.org_id
    marker = f"warden-live-test-{uuid.uuid4().hex[:12]}"
    body = f"Warden live gateway test ({marker}). Safe to delete."

    res = gateway.execute(
        db, org_id, "post_pr_comment", {"repo": REPO, "number": PR, "body": body},
        gateway.RunContext(user_id=owner.user_id, actor=f"user:{owner.user_id}",
                           idempotency_key=f"live-{marker}"),
    )
    print("request ->", res.status, res.tool_call_id)
    if res.status != "pending_approval":
        print("unexpected status; stopping")
        return 1
    tcid = res.tool_call_id
    db.commit()

    client = TestClient(app)
    client.cookies.set(COOKIE_NAME, create_session_token(owner.user_id))
    url = f"/orgs/{org_id}/approvals/{tcid}/approve"
    r1 = client.post(url)
    st1 = r1.json().get("status") if r1.is_success else r1.text[:200]
    print("approve #1 ->", r1.status_code, st1)
    if not r1.is_success or r1.json().get("status") != "executed":
        print("write did not succeed; STOPPING without retry")
        return 1
    r2 = client.post(url)
    st2 = r2.json().get("status") if r2.is_success else r2.text[:200]
    print("approve #2 ->", r2.status_code, st2)

    # Verify through the GitHub API: exactly one comment with the marker.
    import httpx

    from app.services import tenancy

    db.expire_all()
    integ = tenancy.get_integration(db, org_id, "github")
    token = mint_read_token(integ.installation_id, REPO, {"pull_requests": "read"})
    gh = httpx.get(
        f"{get_settings().github_api_url.rstrip('/')}/repos/{REPO}/issues/{PR}/comments",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        params={"per_page": 100}, timeout=30,
    )
    matches = [c for c in gh.json() if marker in (c.get("body") or "")] if gh.is_success else []
    print("GitHub comments with marker:", len(matches), "->",
          matches[0]["html_url"] if matches else "none")
    row = db.get(ToolCall, tcid)
    print("tool_call status:", row.status)
    n_exec = db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.org_id == org_id, AuditLog.action.like("tool.execut%")))
    print("execution audit rows (all calls):", n_exec)
    blob = " ".join(str(x) for x in (row.args, row.result, row.error))
    print("token leaked in row:", bool(token) and token in blob)
    ok = len(matches) == 1 and row.status == "executed"
    print("RESULT:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
