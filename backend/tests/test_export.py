import pytest

from app.models import Chunk, Document
from app.services import export as export_svc


@pytest.fixture
def world(db, make_user, make_org, add_member, make_repo, client_for):
    owner, member, out = make_user(), make_user(), make_user()
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(out)
    repo = make_repo(org)
    repo.last_indexed_sha = "abc123"
    repo_b = make_repo(org_b, full_name="other/secret")
    db.commit()
    return dict(owner=owner, member=member, out=out, org=org, org_b=org_b, repo=repo,
                repo_b=repo_b, c=client_for)


def doc(db, org, repo, path, content, source_type="code", with_chunks=False):
    d = Document(org_id=org.id, repository_id=repo.id, source_type=source_type, path=path,
                 content_hash="h", content=content)
    db.add(d)
    db.flush()
    if with_chunks:
        lines = (content or "").split("\n")
        db.add(Chunk(org_id=org.id, document_id=d.id, text="\n".join(lines[0:3]),
                     start_line=1, end_line=3))
        db.add(Chunk(org_id=org.id, document_id=d.id, text="\n".join(lines[2:5]),
                     start_line=3, end_line=5))  # overlaps line 3
    db.commit()
    return d


def url(w, org="org", repo="repo", q=""):
    return f"/orgs/{w[org].id}/repos/{w[repo].id}/export{q}"


def test_format_and_filtering(db, world):
    w = world
    doc(db, w["org"], w["repo"], "src/a.py", "x = 1\ny = 2\n")
    doc(db, w["org"], w["repo"], "src/sub/b.py", "print('b')\n")
    doc(db, w["org"], w["repo"], "README.md", "# hi\n", source_type="doc")
    doc(db, w["org"], w["repo"], "issues/1", "issue body", source_type="issue")
    doc(db, w["org"], w["repo"], "pulls/2", "pr body", source_type="pr")
    r = w["c"](w["member"]).get(url(w))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    t = r.text
    assert t.startswith("Repository: acme/app\n")
    assert "Commit: abc123" in t and "Files: 3" in t and "Approx tokens:" in t
    assert "Directory structure:" in t and "src/" in t and "sub/" in t
    assert "================\nFILE: src/a.py\n================\n  1 | x = 1\n  2 | y = 2\n" in t
    assert "FILE: issues/1" not in t and "FILE: pulls/2" not in t
    assert t.index("FILE: README.md") < t.index("FILE: src/a.py")  # sorted by path

    t = w["c"](w["owner"]).get(url(w, q="?paths=src/sub")).text
    assert "FILE: src/sub/b.py" in t and "FILE: src/a.py" not in t and "Files: 1" in t
    t = w["c"](w["owner"]).get(url(w, q="?paths=src/a.py,README.md&format=text")).text
    assert "Files: 2" in t and "FILE: src/sub/b.py" not in t
    t = w["c"](w["owner"]).get(url(w, q="?paths=sr")).text  # not a path-segment prefix
    assert "Files: 0" in t and "(no files)" in t


def test_bad_format_422(world):
    w = world
    assert w["c"](w["owner"]).get(url(w, q="?format=zip")).status_code == 422


def test_reconstruct_when_content_missing(db, world):
    w = world
    doc(db, w["org"], w["repo"], "old.py", "l1\nl2\nl3\nl4\nl5", with_chunks=False)
    d = db.query(Document).filter_by(path="old.py").one()
    d.content = None
    lines = d.path and ["l1", "l2", "l3", "l4", "l5"]
    db.add(Chunk(org_id=w["org"].id, document_id=d.id, text="\n".join(lines[0:3]),
                 start_line=1, end_line=3))
    db.add(Chunk(org_id=w["org"].id, document_id=d.id, text="\n".join(lines[2:5]),
                 start_line=3, end_line=5))
    db.commit()
    t = w["c"](w["owner"]).get(url(w)).text
    assert "  1 | l1\n  2 | l2\n  3 | l3\n  4 | l4\n  5 | l5\n" in t


def test_size_cap_truncates(db, world, monkeypatch):
    w = world
    monkeypatch.setattr(export_svc, "MAX_EXPORT_BYTES", 600)
    for i in range(5):
        doc(db, w["org"], w["repo"], f"f{i}.py", "x" * 200)
    t = w["c"](w["owner"]).get(url(w)).text
    assert "NOTICE: output truncated" in t
    assert "FILE: f0.py" in t and "FILE: f4.py" not in t


def test_no_truncation_notice_under_cap(db, world):
    w = world
    doc(db, w["org"], w["repo"], "a.py", "x")
    assert "NOTICE" not in w["c"](w["owner"]).get(url(w)).text


def test_auth_and_isolation(db, world, client):
    w = world
    doc(db, w["org_b"], w["repo_b"], "secret.py", "TOP SECRET")
    assert client.get(url(w, "org_b", "repo_b")).status_code == 401
    assert w["c"](w["owner"]).get(url(w, "org_b", "repo_b")).status_code == 403
    assert w["c"](w["owner"]).get(url(w, "org", "repo_b")).status_code == 404
    assert w["c"](w["out"]).get(url(w, "org_b", "repo")).status_code == 404
    assert "TOP SECRET" not in w["c"](w["owner"]).get(url(w)).text
    assert "TOP SECRET" in w["c"](w["out"]).get(url(w, "org_b", "repo_b")).text
