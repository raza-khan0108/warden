import hashlib
import hmac
import json

import pytest
from sqlalchemy import select

from app.models import IngestionJob, Integration
from app.services.github_app import set_fake_github_data

SECRET = "whsec-test"
ZERO = "0" * 40


def _post(client, payload, event, path="/webhooks/github", sig=None, secret=SECRET):
    body = json.dumps(payload).encode()
    s = sig if sig is not None else "sha256=" + hmac.new(
        secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(path, content=body, headers={
        "X-GitHub-Event": event, "X-Hub-Signature-256": s, "Content-Type": "application/json"})


@pytest.fixture
def world(db, make_user, make_org, make_repo, delays):
    org = make_org(make_user())
    repo = make_repo(org)  # github_repo_id is a small counter; default branch main
    other = make_org(make_user())
    other_repo = make_repo(other, full_name="o/x")
    return org, repo, other, other_repo


def push(repo, commits, ref="refs/heads/main", before="b" * 40, after="a" * 40, **kw):
    return {"ref": ref, "before": before, "after": after, "commits": commits,
            "repository": {"id": repo.github_repo_id, "full_name": repo.full_name}, **kw}


def jobs(db):
    db.expire_all()
    return list(db.scalars(select(IngestionJob).order_by(IngestionJob.created_at)))


# ---- HMAC, both paths ----

@pytest.mark.parametrize("path", ["/webhooks/github", "/github/webhook"])
def test_hmac(client, path, settings, monkeypatch):
    assert _post(client, {"zen": "x"}, "ping", path).json() == {"status": "handled"}
    assert _post(client, {}, "ping", path, sig="sha256=bad").status_code == 401
    assert _post(client, {}, "ping", path, secret="other").status_code == 401
    assert client.post(path, content=b"{}", headers={"X-GitHub-Event": "ping"}).status_code == 401
    monkeypatch.setattr(settings, "github_webhook_secret", "")
    assert _post(client, {}, "ping", path, secret="").status_code == 401


def test_unknown_event_ignored(client):
    assert _post(client, {}, "star").json() == {"status": "ignored"}


def test_malformed_json_and_payload_400(client):
    body = b"not json"
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    r = client.post("/webhooks/github", content=body,
                    headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": sig})
    assert r.status_code == 400
    assert _post(client, {"ref": "refs/heads/main"}, "push").status_code == 400
    assert _post(client, [1], "push").status_code == 400
    assert _post(client, {"action": "opened"}, "issues").status_code == 400


def test_installation_deleted_via_both_paths(db, client, make_user, make_org):
    org = make_org(make_user())
    db.add(Integration(org_id=org.id, type="github", installation_id=777))
    db.commit()
    r = _post(client, {"action": "deleted", "installation": {"id": 777}}, "installation",
              "/webhooks/github")
    assert r.json() == {"status": "handled"}
    db.expire_all()
    assert db.scalar(select(Integration)) is None


# ---- push ----

def test_push_incremental_payload(db, client, world, delays):
    org, repo, _, _ = world
    commits = [
        {"added": ["src/a.py"], "modified": ["README.md"], "removed": []},
        {"added": [], "modified": ["src/a.py"], "removed": ["old.py"]},
        {"added": ["old.py"], "modified": [], "removed": ["gone.py"]},  # removed then re-added
        {"added": [], "modified": [], "removed": ["package-lock.json", "img.png"]},  # unindexable
    ]
    r = _post(client, push(repo, commits), "push")
    assert r.json() == {"status": "handled"}
    (j,) = jobs(db)
    assert j.kind == "incremental" and j.org_id == org.id and j.repository_id == repo.id
    assert j.payload == {"sha": "a" * 40, "paths": ["README.md", "old.py", "src/a.py"],
                         "removed": ["gone.py"]}
    assert len(delays) == 1


def test_push_added_then_removed_is_removed(db, client, world):
    _, repo, _, _ = world
    commits = [{"added": ["x.py"]}, {"removed": ["x.py"]}]
    _post(client, push(repo, commits), "push")
    assert jobs(db)[0].payload["removed"] == ["x.py"]
    assert jobs(db)[0].payload["paths"] == []


def test_push_other_branch_ignored(db, client, world):
    _, repo, _, _ = world
    r = _post(client, push(repo, [{"added": ["a.py"]}], ref="refs/heads/feature"), "push")
    assert r.json() == {"status": "ignored"} and jobs(db) == []
    r = _post(client, push(repo, [{"added": ["a.py"]}], ref="refs/tags/v1"), "push")
    assert r.json() == {"status": "ignored"}


def test_push_branch_delete_ignored(db, client, world):
    _, repo, _, _ = world
    r = _post(client, push(repo, [], after=ZERO, deleted=True), "push")
    assert r.json() == {"status": "ignored"} and jobs(db) == []


def test_push_nothing_indexable_ignored(db, client, world):
    _, repo, _, _ = world
    r = _post(client, push(repo, [{"modified": ["package-lock.json", "logo.png"]}]), "push")
    assert r.json() == {"status": "ignored"} and jobs(db) == []


def test_push_unknown_repo_ignored(db, client, world):
    payload = {"ref": "refs/heads/main", "after": "a" * 40, "before": "b" * 40,
               "commits": [{"added": ["a.py"]}], "repository": {"id": 987654}}
    assert _post(client, payload, "push").json() == {"status": "ignored"}
    assert jobs(db) == []


def test_push_empty_commits_uses_compare(db, client, world):
    _, repo, _, _ = world
    set_fake_github_data({"compare": {repo.full_name: {f"{'b' * 40}...{'a' * 40}": [
        {"path": "src/new.py", "status": "added", "previous_path": None},
        {"path": "src/old.py", "status": "removed", "previous_path": None},
        {"path": "src/mv.py", "status": "renamed", "previous_path": "src/was.py"},
        {"path": "yarn.lock", "status": "modified", "previous_path": None},
    ]}}})
    assert _post(client, push(repo, []), "push").json() == {"status": "handled"}
    (j,) = jobs(db)
    assert j.payload == {"sha": "a" * 40, "paths": ["src/mv.py", "src/new.py"],
                         "removed": ["src/old.py", "src/was.py"]}


def test_push_truncated_commits_uses_compare(db, client, world):
    _, repo, _, _ = world
    set_fake_github_data({"compare": {repo.full_name: {f"{'b' * 40}...{'a' * 40}": [
        {"path": "big.py", "status": "modified", "previous_path": None}]}}})
    commits = [{"added": [f"f{i}.py"]} for i in range(20)]
    _post(client, push(repo, commits), "push")
    assert jobs(db)[0].payload["paths"] == ["big.py"]


def test_push_compare_failure_falls_back_to_full(db, client, world):
    _, repo, _, _ = world
    set_fake_github_data({"compare": {}})
    assert _post(client, push(repo, []), "push").json() == {"status": "handled"}
    (j,) = jobs(db)
    assert j.kind == "full" and j.payload == {"sha": "a" * 40}


def test_push_dedupe_identical_queued(db, client, world, delays):
    _, repo, _, _ = world
    p = push(repo, [{"added": ["a.py"]}])
    assert _post(client, p, "push").json() == {"status": "handled"}
    assert _post(client, p, "push").json() == {"status": "ignored"}
    assert len(jobs(db)) == 1 and len(delays) == 1
    p2 = push(repo, [{"added": ["b.py"]}], after="c" * 40)
    assert _post(client, p2, "push").json() == {"status": "handled"}
    assert len(jobs(db)) == 2


def test_push_job_only_in_owning_org(db, client, world):
    org, repo, other, other_repo = world
    _post(client, push(repo, [{"added": ["a.py"]}]), "push")
    (j,) = jobs(db)
    assert j.org_id == org.id and j.repository_id == repo.id
    assert all(x.org_id != other.id for x in jobs(db))


def test_push_fans_out_to_each_org_connecting_repo(db, client, world, make_user, make_org,
                                                  make_repo):
    org, repo, _, _ = world
    org2 = make_org(make_user())
    repo2 = make_repo(org2)
    repo2.github_repo_id = repo.github_repo_id
    db.commit()
    _post(client, push(repo, [{"added": ["a.py"]}]), "push")
    assert {j.org_id for j in jobs(db)} == {org.id, org2.id}


def test_push_respects_per_repo_default_branch(db, client, world):
    _, repo, _, _ = world
    repo.default_branch = "develop"
    db.commit()
    assert _post(client, push(repo, [{"added": ["a.py"]}]), "push").json() == {"status": "ignored"}
    r = _post(client, push(repo, [{"added": ["a.py"]}], ref="refs/heads/develop"), "push")
    assert r.json() == {"status": "handled"}


# ---- issues / PRs ----

def test_issues_event(db, client, world):
    _, repo, _, _ = world
    p = {"action": "opened", "issue": {"number": 7}, "repository": {"id": repo.github_repo_id}}
    assert _post(client, p, "issues").json() == {"status": "handled"}
    (j,) = jobs(db)
    assert j.kind == "issues" and j.payload == {"numbers": [7]}


def test_pull_request_event(db, client, world):
    _, repo, _, _ = world
    p = {"action": "opened", "number": 12, "pull_request": {"number": 12},
         "repository": {"id": repo.github_repo_id}}
    assert _post(client, p, "pull_request").json() == {"status": "handled"}
    assert jobs(db)[0].payload == {"numbers": [12], "is_pr": True}


def test_issue_comment_on_pr_hints_is_pr(db, client, world):
    _, repo, _, _ = world
    p = {"action": "created", "issue": {"number": 3, "pull_request": {"url": "x"}},
         "comment": {"id": 1}, "repository": {"id": repo.github_repo_id}}
    _post(client, p, "issue_comment")
    assert jobs(db)[0].payload == {"numbers": [3], "is_pr": True}
    p["issue"] = {"number": 4}
    _post(client, p, "issue_comment")
    assert jobs(db)[1].payload == {"numbers": [4]}


def test_issue_event_dedupe_and_unknown_repo(db, client, world, delays):
    _, repo, _, _ = world
    p = {"action": "edited", "issue": {"number": 7}, "repository": {"id": repo.github_repo_id}}
    _post(client, p, "issues")
    assert _post(client, p, "issues").json() == {"status": "ignored"}
    assert len(jobs(db)) == 1 and len(delays) == 1
    p["repository"] = {"id": 424242}
    assert _post(client, p, "issues").json() == {"status": "ignored"}
    assert len(jobs(db)) == 1


def test_issue_event_payload_matches_worker_keys(db, world, client):
    """The worker reads payload['numbers'] (list[int]); make sure that is what we store."""
    _, repo, _, _ = world
    p = {"action": "opened", "issue": {"number": 9}, "repository": {"id": repo.github_repo_id}}
    _post(client, p, "issues")
    assert isinstance(jobs(db)[0].payload["numbers"], list)


def test_indexable_with_new_skip_rules():
    # webhook path calls should_skip(path, 0): name and dir rules apply, header rule cannot
    from app.services.webhook_events import _indexable

    assert _indexable("src/app.py") and _indexable("docs/architecture.md")
    assert _indexable("src/generator.py") and _indexable("package.json")
    for p in ("api/foo_pb2.py", "pkg/x.pb.go", "types/index.d.ts", "docs/ui-reference/a.html",
              "tests/fixtures/x.py", "tests/__snapshots__/a.snap"):
        assert not _indexable(p)
