"""GET /orgs/{org}/approvals/{id}/context: owner only, org-scoped, stored data, redacted."""
import uuid

from app.models import Document, PrReview
from tests.gw_support import pend

SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def url(org, tc):
    return f"/orgs/{org.id}/approvals/{tc}/context"


def add_doc(gw, number=2, diff="diff --git a b", org=None, repo=None):
    gw.db.add(Document(org_id=(org or gw.org).id, repository_id=(repo or gw.repo).id,
                       source_type="pr", path=f"pulls/{number}", content_hash="h", diff=diff))
    gw.db.commit()


def add_review(gw, tc):
    gw.db.add(PrReview(org_id=gw.org.id, repository_id=gw.repo.id, pr_number=2, head_sha="a" * 40,
                       status="awaiting_approval", trigger="manual", tool_call_id=tc,
                       findings={"findings": [{"title": "t"}], "meta": {}}))
    gw.db.commit()


def test_owner_gets_body_review_and_stored_diff(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    add_doc(gw)
    add_review(gw, tc)
    r = gw.c(gw.owner).get(url(gw.org, tc))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["tool_call_id"] == str(tc)
    assert j["repo_full_name"] == "acme/app" and j["pr_number"] == 2
    assert j["pr_url"] == "https://github.com/acme/app/pull/2"
    assert j["comment_body"] == "hi"
    assert j["review"]["findings"] == [{"title": "t"}]
    assert j["diff"] == "diff --git a b" and j["diff_source"] == "stored"
    assert j["diff_truncated"] is False


def test_member_forbidden(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    assert gw.c(gw.member).get(url(gw.org, tc)).status_code == 403


def test_other_org_owner_404(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    assert gw.c(gw.owner_b).get(url(gw.org_b, tc)).status_code == 404


def test_unknown_id_404(gw):
    assert gw.c(gw.owner).get(url(gw.org, uuid.uuid4())).status_code == 404


def test_no_review_row(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    j = gw.c(gw.owner).get(url(gw.org, tc)).json()
    assert j["review"] is None


def test_no_stored_diff_unavailable(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    j = gw.c(gw.owner).get(url(gw.org, tc)).json()
    assert j["diff"] is None and j["diff_source"] == "unavailable"
    assert j["diff_truncated"] is False


def test_other_orgs_diff_not_used(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    add_doc(gw, org=gw.org_b, repo=gw.repo_b, diff="other org diff")
    assert gw.c(gw.owner).get(url(gw.org, tc)).json()["diff"] is None


def test_create_issue_has_no_pr_fields(gw):
    tc = pend(gw.db, gw.org, "create_issue",
              {"repo": "acme/app", "title": "t", "body": "b"}).tool_call_id
    r = gw.c(gw.owner).get(url(gw.org, tc))
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["pr_number"] is None and j["pr_url"] is None and j["comment_body"] is None
    assert j["diff"] is None and j["diff_source"] == "unavailable" and j["review"] is None


def test_secret_in_stored_diff_redacted(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    add_doc(gw, diff=f"+token = {SECRET}\n")
    j = gw.c(gw.owner).get(url(gw.org, tc)).json()
    assert SECRET not in j["diff"] and j["diff_source"] == "stored"


def test_diff_capped(gw):
    tc = pend(gw.db, gw.org).tool_call_id
    add_doc(gw, diff="x" * 250_000)
    j = gw.c(gw.owner).get(url(gw.org, tc)).json()
    assert len(j["diff"]) == 200_000 and j["diff_truncated"] is True


def test_pr_url_built_from_repo_name_not_args(gw):
    from sqlalchemy import update

    from app.models import ToolCall

    tc = pend(gw.db, gw.org).tool_call_id
    gw.db.execute(update(ToolCall).where(ToolCall.id == tc).values(
        args={"repo": "evil/repo", "number": 2, "body": "hi", "url": "https://evil.example/x"}))
    gw.db.commit()
    j = gw.c(gw.owner).get(url(gw.org, tc)).json()
    assert j["pr_url"] == "https://github.com/acme/app/pull/2"
    assert j["repo_full_name"] == "acme/app"
