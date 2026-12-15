"""Installation lifecycle: repository access_status stays in step with GitHub (fake client)."""
import hashlib
import hmac
import json

import pytest
from sqlalchemy import select

from app.models import Integration, Repository
from app.services import installations as svc
from app.services.github_app import FakeGitHubClient, set_fake_github_data
from app.services.ingest import IngestError, ingest_repo

SECRET = "whsec-test"


def _post(client, payload, event, secret=SECRET, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/github", content=body, headers={
        "X-GitHub-Event": event, "X-Hub-Signature-256": sig, "Content-Type": "application/json"})


def _gh(*repos):
    return {"repos": [
        {"id": rid, "full_name": name, "default_branch": "main", "private": priv}
        for rid, name, priv in repos
    ]}


@pytest.fixture
def world(db, make_user, make_org, make_repo):
    org_a, org_b = make_org(make_user()), make_org(make_user())
    r1 = make_repo(org_a, "acme/one")
    r2 = make_repo(org_a, "acme/two")
    rb = make_repo(org_b, "other/x")
    integ_a = db.scalar(select(Integration).where(Integration.org_id == org_a.id))
    integ_b = db.scalar(select(Integration).where(Integration.org_id == org_b.id))
    return org_a, org_b, r1, r2, rb, integ_a, integ_b


def _status(db, repo):
    db.expire_all()
    return db.scalar(select(Repository.access_status).where(
        Repository.id == repo.id, Repository.org_id == repo.org_id))


def test_default_access_status_active(world):
    assert world[2].access_status == "active"


def test_reconcile_removes_then_readds_idempotent(db, world):
    _, _, r1, r2, rb, integ_a, _ = world
    client = FakeGitHubClient(data=_gh((r1.github_repo_id, "acme/one", False)))
    out = svc.reconcile(db, integ_a, client)
    assert out == {"removed": 1, "reactivated": 0}
    assert _status(db, r1) == "active" and _status(db, r2) == "removed"
    assert svc.reconcile(db, integ_a, client) == {"removed": 0, "reactivated": 0}  # idempotent
    assert _status(db, rb) == "active"  # other org untouched
    both = FakeGitHubClient(data=_gh(
        (r1.github_repo_id, "acme/one", False), (r2.github_repo_id, "acme/two", False)))
    assert svc.reconcile(db, integ_a, both) == {"removed": 0, "reactivated": 1}
    assert _status(db, r2) == "active"


def test_reconcile_updates_name_and_privacy(db, world):
    _, _, r1, _, _, integ_a, _ = world
    svc.reconcile(db, integ_a, FakeGitHubClient(data=_gh(
        (r1.github_repo_id, "moved/one", True), (world[3].github_repo_id, "acme/two", False))))
    db.expire_all()
    got = db.get(Repository, r1.id)
    assert got.full_name == "moved/one" and got.github_private and got.is_private


def test_suspend_unsuspend(db, world):
    _, _, r1, r2, rb, integ_a, _ = world
    assert svc.suspend(db, integ_a.installation_id)
    assert svc.suspend(db, integ_a.installation_id)  # idempotent
    assert _status(db, r1) == _status(db, r2) == "suspended" and _status(db, rb) == "active"
    db.expire_all()
    assert db.get(Integration, integ_a.id).suspended_at is not None
    set_fake_github_data(_gh((r1.github_repo_id, "acme/one", False)))
    assert svc.unsuspend(db, integ_a.installation_id)
    assert _status(db, r1) == "active"
    assert _status(db, r2) == "removed"  # coverage re-checked on unsuspend
    assert db.get(Integration, integ_a.id).suspended_at is None


def test_suspend_unknown_installation(db):
    assert svc.suspend(db, 123456789) is False
    assert svc.deleted(db, 123456789) is False


def test_deleted_revokes_and_keeps_rows(db, world):
    _, _, r1, r2, rb, integ_a, _ = world
    assert svc.deleted(db, integ_a.installation_id)
    assert svc.deleted(db, integ_a.installation_id) is False  # idempotent
    assert _status(db, r1) == _status(db, r2) == "revoked" and _status(db, rb) == "active"
    assert db.scalar(select(Integration).where(Integration.id == integ_a.id)) is None


def test_ingest_refuses_non_active(db, world):
    _, _, r1, _, _, integ_a, _ = world
    svc.suspend(db, integ_a.installation_id)
    with pytest.raises(IngestError, match="suspended"):
        ingest_repo(db, r1.org_id, r1.id, mark_failed=False)


def test_api_reindex_refused_and_exposes_status(db, world, client_for, delays):
    org_a, _, r1, _, _, integ_a, _ = world
    from app.models import Membership
    owner_id = db.scalar(select(Membership.user_id).where(Membership.org_id == org_a.id))
    from app.models import User
    c = client_for(db.get(User, owner_id))
    svc.reconcile(db, integ_a, FakeGitHubClient(data=_gh()))  # nothing covered
    rows = c.get(f"/orgs/{org_a.id}/repos").json()
    assert {r["access_status"] for r in rows} == {"removed"}
    r = c.post(f"/orgs/{org_a.id}/repos/{r1.id}/ingest", json={"kind": "full"})
    assert r.status_code == 409 and "removed" in r.json()["detail"]
    assert delays == []


# ---- webhook path ----

def test_webhook_suspend_unsuspend_delete(db, client, world):
    _, _, r1, _, rb, integ_a, _ = world
    iid = integ_a.installation_id
    assert _post(client, {"action": "suspend", "installation": {"id": iid}},
                 "installation").json() == {"status": "handled"}
    assert _status(db, r1) == "suspended" and _status(db, rb) == "active"
    set_fake_github_data(_gh((r1.github_repo_id, "acme/one", False),
                             (world[3].github_repo_id, "acme/two", False)))
    _post(client, {"action": "unsuspend", "installation": {"id": iid}}, "installation")
    assert _status(db, r1) == "active"
    _post(client, {"action": "deleted", "installation": {"id": iid}}, "installation")
    assert _status(db, r1) == "revoked" and _status(db, rb) == "active"


def test_webhook_installation_repositories_removed(db, client, world):
    _, _, r1, r2, _, integ_a, _ = world
    set_fake_github_data(_gh((r1.github_repo_id, "acme/one", False)))
    r = _post(client, {"action": "removed", "installation": {"id": integ_a.installation_id}},
              "installation_repositories")
    assert r.json() == {"status": "handled"}
    assert _status(db, r2) == "removed" and _status(db, r1) == "active"
    set_fake_github_data(_gh((r1.github_repo_id, "acme/one", False),
                             (r2.github_repo_id, "acme/two", False)))
    _post(client, {"action": "added", "installation": {"id": integ_a.installation_id}},
          "installation_repositories")
    assert _status(db, r2) == "active"


def test_webhook_new_permissions_and_unknown_actions(db, client, world):
    _, _, r1, r2, _, integ_a, _ = world
    set_fake_github_data(_gh((r1.github_repo_id, "acme/one", False)))
    iid = {"id": integ_a.installation_id}
    _post(client, {"action": "new_permissions_accepted", "installation": iid}, "installation")
    assert _status(db, r2) == "removed"
    assert _post(client, {"action": "weird", "installation": iid},
                 "installation").json() == {"status": "ignored"}
    assert _post(client, {"action": "edited", "installation": iid},
                 "installation_repositories").json() == {"status": "ignored"}


def test_webhook_repository_rename_privatize_delete(db, client, world):
    _, _, r1, _, rb, integ_a, _ = world
    iid = {"id": integ_a.installation_id}
    _post(client, {"action": "renamed", "installation": iid,
                   "repository": {"id": r1.github_repo_id, "full_name": "acme/renamed",
                                  "private": True}}, "repository")
    db.expire_all()
    got = db.get(Repository, r1.id)
    assert got.full_name == "acme/renamed" and got.github_private and got.is_private
    _post(client, {"action": "deleted", "installation": iid,
                   "repository": {"id": r1.github_repo_id}}, "repository")
    assert _status(db, r1) == "removed"
    # same github_repo_id in another org is not touched by an event for org A's installation
    assert rb.github_repo_id != r1.github_repo_id or _status(db, rb) == "active"
    assert _post(client, {"action": "created", "repository": {"id": 1}},
                 "repository").json() == {"status": "ignored"}


def test_webhook_security_and_malformed(client, world):
    assert _post(client, {"action": "suspend", "installation": {"id": 1}}, "installation",
                 secret="wrong").status_code == 401
    assert _post(client, {"action": "suspend"}, "installation").status_code == 400
    assert _post(client, {"action": "removed", "installation": {"id": "x"}},
                 "installation_repositories").status_code == 400
    assert _post(client, {"action": "renamed", "repository": "nope"},
                 "repository").status_code == 400
    assert _post(client, None, "installation", raw=b"[]").status_code == 400
    assert _post(client, {}, "star").json() == {"status": "ignored"}
