"""Manual PR review endpoint + listing. Fake GitHub, no broker."""
import pytest

from app.models import PrReview
from app.services.github_app import set_fake_github_data
from app.workers import tasks
from tests.pr_review_support import SHA1, SHA2, reviews


@pytest.fixture
def world(gw, monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(tasks.run_pr_review, "delay", lambda o, r: calls.append((o, r)))
    gw.tasks = calls

    def head(sha):
        set_fake_github_data({"pulls": {"acme/app": [
            {"number": 5, "title": "t", "state": "open", "head": {"sha": sha}}]}})

    gw.head = head
    head(SHA1)
    gw.url = lambda n=5, repo=None: (
        f"/orgs/{gw.org.id}/repos/{(repo or gw.repo).id}/pulls/{n}/review")
    return gw


def test_member_requests_review_202_and_enqueues(world):
    w = world
    r = w.c(w.member).post(w.url())
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "queued" and body["head_sha"] == SHA1 and body["pr_number"] == 5
    assert body["findings"] == []
    (row,) = reviews(w.db)
    assert row.trigger == "manual" and row.org_id == w.org.id
    assert w.tasks == [(str(w.org.id), str(row.id))]


def test_owner_ok_and_existing_returned_without_rerun(world):
    w = world
    first = w.c(w.owner).post(w.url())
    again = w.c(w.member).post(w.url())
    assert first.status_code == 202 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert len(reviews(w.db)) == 1 and len(w.tasks) == 1


def test_failed_review_is_requeued(world):
    w = world
    rid = w.c(w.owner).post(w.url()).json()["id"]
    row = w.db.get(PrReview, rid)
    row.status, row.skip_reason = "failed", "LLM error"
    w.db.commit()
    r = w.c(w.owner).post(w.url())
    assert r.status_code == 202 and r.json()["status"] == "queued" and r.json()["id"] == rid
    assert len(w.tasks) == 2


def test_new_head_creates_second_review_and_supersedes_queued(world):
    w = world
    w.c(w.owner).post(w.url())
    w.head(SHA2)
    r = w.c(w.owner).post(w.url())
    assert r.status_code == 202
    assert [(x.head_sha, x.status) for x in reviews(w.db)] == [
        (SHA1, "superseded"), (SHA2, "queued")]


def test_non_member_forbidden_and_anonymous_401(world, make_user, client):
    w = world
    assert w.c(w.owner_b).post(w.url()).status_code == 403
    assert w.c(make_user("z")).post(w.url()).status_code == 403
    assert client.post(w.url()).status_code == 401
    assert reviews(w.db) == [] and w.tasks == []


def test_other_orgs_repo_is_404(world):
    w = world
    r = w.c(w.owner).post(w.url(repo=w.repo_b))
    assert r.status_code == 404 and reviews(w.db) == []
    assert w.c(w.owner).get(
        f"/orgs/{w.org.id}/repos/{w.repo_b.id}/reviews").status_code == 404


@pytest.mark.parametrize("n", [0, -3, "abc"])
def test_bad_number_422(world, n):
    assert world.c(world.owner).post(world.url(n)).status_code == 422


def test_unknown_pr_404_and_github_error_502(world, monkeypatch):
    w = world
    assert w.c(w.owner).post(w.url(99)).status_code == 404
    from app.services import github_app

    def boom(self, full_name, number):
        raise github_app.GitHubError("GET", "/x", 500, "boom")

    monkeypatch.setattr(github_app.FakeGitHubClient, "get_pull", boom)
    assert w.c(w.owner).post(w.url()).status_code == 502


def test_bad_head_sha_from_github_is_502(world):
    world.head("nothex")
    assert world.c(world.owner).post(world.url()).status_code == 502
    assert reviews(world.db) == []


def test_enqueue_failure_marks_failed(world, monkeypatch):
    w = world

    def boom(*a):
        raise RuntimeError("broker down")

    monkeypatch.setattr(tasks.run_pr_review, "delay", boom)
    r = w.c(w.owner).post(w.url())
    assert r.status_code == 202 and r.json()["status"] == "failed"
    assert "worker queue" in r.json()["skip_reason"]


def test_list_newest_first_limit_and_org_isolation(world):
    w = world
    for sha in (SHA1, SHA2, "c" * 40):
        w.head(sha)
        w.c(w.owner).post(w.url())
    url = f"/orgs/{w.org.id}/repos/{w.repo.id}/reviews"
    got = w.c(w.member).get(url).json()
    assert [g["head_sha"] for g in got] == ["c" * 40, SHA2, SHA1]
    assert len(w.c(w.member).get(url + "?limit=2").json()) == 2
    assert w.c(w.member).get(url + "?limit=101").status_code == 422
    assert w.c(w.owner_b).get(url).status_code == 403
    # org B's own repo lists nothing of org A's reviews
    assert w.c(w.owner_b).get(
        f"/orgs/{w.org_b.id}/repos/{w.repo_b.id}/reviews").json() == []
