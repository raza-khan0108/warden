import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import Organization, PrReview, Repository


def _review(org, repo, pr=1, sha="a" * 40, status="queued"):
    return PrReview(
        org_id=org.id, repository_id=repo.id, pr_number=pr, head_sha=sha, status=status,
        trigger="manual",
    )


@pytest.fixture
def setup(db, make_user, make_org, make_repo):
    owner = make_user("own")
    org = make_org(owner)
    return owner, org, make_repo(org, "acme/app")


def test_defaults(db, setup):
    _, org, repo = setup
    r = _review(org, repo)
    db.add(r)
    db.commit()
    db.refresh(r)
    assert r.findings == [] and r.status == "queued" and r.created_at and r.updated_at
    assert repo.auto_review_prs is False


def test_unique_repo_pr_sha(db, setup):
    _, org, repo = setup
    db.add(_review(org, repo))
    db.commit()
    db.add(_review(org, repo))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(_review(org, repo, sha="b" * 40))
    db.add(_review(org, repo, pr=2))
    db.commit()


def test_status_check_rejects_junk(db, setup):
    _, org, repo = setup
    db.add(_review(org, repo, status="bogus"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    for i, st in enumerate(
        ("queued", "running", "awaiting_approval", "posted", "rejected", "superseded",
         "skipped", "failed")
    ):
        db.add(_review(org, repo, pr=10 + i, status=st))
    db.commit()


def test_org_cascade_delete(db, setup):
    _, org, repo = setup
    db.add(_review(org, repo))
    db.commit()
    db.execute(text("DELETE FROM organizations WHERE id = :i"), {"i": org.id})
    db.commit()
    assert db.scalar(select(PrReview.id).where(PrReview.org_id == org.id)) is None
    assert db.scalar(select(Repository.id).where(Repository.id == repo.id)) is None
    assert db.scalar(select(Organization.id).where(Organization.id == org.id)) is None


def test_patch_auto_review_owner_member_isolation(
    db, setup, make_user, make_org, add_member, client_for
):
    owner, org, repo = setup
    member, outsider = make_user("mem"), make_user("out")
    add_member(org, member)
    org_b = make_org(outsider)
    url = f"/orgs/{org.id}/repos/{repo.id}"

    r = client_for(owner).patch(url, json={"auto_review_prs": True})
    assert r.status_code == 200 and r.json()["auto_review_prs"] is True
    db.expire_all()
    assert db.get(Repository, repo.id).auto_review_prs is True
    assert client_for(owner).patch(url, json={"auto_review_prs": False}).json()[
        "auto_review_prs"] is False

    assert client_for(member).patch(url, json={"auto_review_prs": True}).status_code == 403
    # another org's owner: not a member of this org, and the repo id is not in theirs
    assert client_for(outsider).patch(url, json={"auto_review_prs": True}).status_code in (403, 404)
    r = client_for(outsider).patch(
        f"/orgs/{org_b.id}/repos/{repo.id}", json={"auto_review_prs": True}
    )
    assert r.status_code == 404
    db.expire_all()
    assert db.get(Repository, repo.id).auto_review_prs is False

    assert client_for(owner).patch(url, json={}).status_code == 422
    assert client_for(owner).patch(url, json={"auto_review_prs": True, "x": 1}).status_code == 422
    assert uuid.UUID(str(repo.id))
