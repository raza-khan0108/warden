"""Migration 0009 shapes, llm_store org isolation, and the repo privacy API."""
import threading
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import inspect, select, text

from app.db import SessionLocal, engine
from app.models import LLMCache, Repository
from app.services import llm_store as store
from app.services.github_app import set_fake_github_data


def _two_orgs(make_user, make_org):
    return make_org(make_user("a")), make_org(make_user("b"))


# ---- migration shapes ----

def test_0009_shapes(migrated):
    insp = inspect(engine)
    cols = {c["name"]: c for c in insp.get_columns("repositories")}
    assert cols["is_private"]["nullable"] is False
    assert "true" in str(cols["is_private"]["default"])
    assert cols["github_private"]["nullable"] is False
    for t in ("llm_cache", "org_token_usage"):
        c = {x["name"]: x for x in insp.get_columns(t)}
        assert c["org_id"]["nullable"] is False
        assert any(fk["referred_table"] == "organizations" and
                   fk["options"].get("ondelete") == "CASCADE" for fk in insp.get_foreign_keys(t))
        assert any(i["column_names"] == ["org_id"] for i in insp.get_indexes(t))
    assert {"org_id", "cache_key"} in [
        set(u["column_names"]) for u in insp.get_unique_constraints("llm_cache")]
    assert {"org_id", "day"} in [
        set(u["column_names"]) for u in insp.get_unique_constraints("org_token_usage")]


def test_new_repo_defaults_private(db, make_user, make_org):
    org = make_org(make_user())
    db.execute(text(
        "INSERT INTO repositories (id, org_id, github_repo_id, full_name, default_branch) "
        "VALUES (gen_random_uuid(), :o, 1, 'a/b', 'main')"), {"o": org.id})
    db.commit()
    r = db.scalar(select(Repository).where(Repository.org_id == org.id))
    assert r.is_private is True and r.github_private is True


# ---- cache ----

def test_cache_roundtrip_upsert_and_expiry(db, make_user, make_org):
    a, _ = _two_orgs(make_user, make_org)
    assert store.cache_get(db, a.id, "k") is None
    store.cache_put(db, a.id, "k", "groq", "m", "one", 10, 5, 60)
    hit = store.cache_get(db, a.id, "k")
    assert hit.response == "one" and hit.input_tokens == 10 and hit.output_tokens == 5
    store.cache_put(db, a.id, "k", "groq", "m", "two", 1, 2, 60)
    db.expire_all()
    assert store.cache_get(db, a.id, "k").response == "two"
    assert len(db.scalars(select(LLMCache).where(LLMCache.org_id == a.id)).all()) == 1
    row = db.scalar(select(LLMCache).where(LLMCache.org_id == a.id))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert store.cache_get(db, a.id, "k") is None


def test_cache_org_isolation(db, make_user, make_org):
    a, b = _two_orgs(make_user, make_org)
    store.cache_put(db, a.id, "same", "p", "m", "secret-a", 1, 1, 60)
    assert store.cache_get(db, b.id, "same") is None
    store.cache_put(db, b.id, "same", "p", "m", "b-val", 1, 1, 60)
    assert store.cache_get(db, a.id, "same").response == "secret-a"
    assert store.cache_get(db, b.id, "same").response == "b-val"


# ---- usage ----

def test_usage_accumulates_and_isolated(db, make_user, make_org):
    a, b = _two_orgs(make_user, make_org)
    assert store.usage_today(db, a.id) == 0
    store.add_usage(db, a.id, 100, 20)
    store.add_usage(db, a.id, 5, 5)
    assert store.usage_today(db, a.id) == 130
    assert store.usage_today(db, b.id) == 0


def test_usage_atomic_across_sessions(db, make_user, make_org):
    a, _ = _two_orgs(make_user, make_org)
    n_threads, per = 6, 10
    errors = []

    def work():
        s = SessionLocal()
        try:
            for _ in range(per):
                store.add_usage(s, a.id, 2, 1)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
        finally:
            s.close()

    ts = [threading.Thread(target=work) for _ in range(n_threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    assert store.usage_today(db, a.id) == n_threads * per * 3
    rows = db.execute(text("SELECT count(*) FROM org_token_usage WHERE org_id=:o"),
                      {"o": a.id}).scalar()
    assert rows == 1


# ---- privacy lookup ----

def test_repo_privacy_org_scoped(db, make_user, make_org, make_repo):
    a, b = _two_orgs(make_user, make_org)
    ra, rb = make_repo(a), make_repo(b)
    ra.is_private = False
    db.commit()
    assert store.repo_privacy(db, a.id, [ra.id]) == {ra.id: False}
    assert store.repo_privacy(db, a.id, [ra.id, rb.id]) == {ra.id: False}  # rb absent
    assert store.repo_privacy(db, b.id, [ra.id]) == {}
    assert store.repo_privacy(db, a.id, []) == {}
    assert store.repo_privacy(db, a.id, [uuid.uuid4()]) == {}


# ---- API ----

GH = [
    {"id": 101, "full_name": "acme/app", "default_branch": "main", "private": True},
    {"id": 102, "full_name": "acme/lib", "default_branch": "main", "private": False},
]


def _setup(make_user, make_org, add_member, make_repo, db):
    owner, member, outsider = make_user("o"), make_user("m"), make_user("x")
    org = make_org(owner)
    add_member(org, member)
    org_b = make_org(outsider)
    repo = make_repo(org)
    repo.github_private, repo.is_private = False, False
    db.commit()
    return owner, member, outsider, org, org_b, repo


def test_patch_permissions_and_semantics(db, make_user, make_org, add_member, make_repo,
                                         client_for):
    owner, member, outsider, org, org_b, repo = _setup(
        make_user, make_org, add_member, make_repo, db)
    url = f"/orgs/{org.id}/repos/{repo.id}"
    assert client_for(member).patch(url, json={"is_private": True}).status_code == 403
    assert client_for(outsider).patch(url, json={"is_private": True}).status_code == 403
    # cross-org: outsider owns org_b, repo id from org A under org B path -> 404
    r = client_for(outsider).patch(f"/orgs/{org_b.id}/repos/{repo.id}", json={"is_private": True})
    assert r.status_code == 404
    assert client_for(owner).patch(url, json={}).status_code == 422
    r = client_for(owner).patch(url, json={"is_private": True})
    assert r.status_code == 200 and r.json()["is_private"] is True
    r = client_for(owner).patch(url, json={"is_private": False})
    assert r.status_code == 200 and r.json()["is_private"] is False
    assert client_for(owner).patch(
        f"/orgs/{org.id}/repos/{uuid.uuid4()}", json={"is_private": True}).status_code == 404


def test_patch_cannot_unprivate_github_private(db, make_user, make_org, add_member, make_repo,
                                               client_for):
    owner, _, _, org, _, repo = _setup(make_user, make_org, add_member, make_repo, db)
    repo.github_private = repo.is_private = True
    db.commit()
    r = client_for(owner).patch(f"/orgs/{org.id}/repos/{repo.id}", json={"is_private": False})
    assert r.status_code == 409 and "private on GitHub" in r.json()["detail"]
    db.refresh(repo)
    assert repo.is_private is True


def test_repo_out_includes_is_private_and_connect_stores_it(
        db, make_user, make_org, add_member, make_repo, client_for, delays):
    owner, member, _, org, _, _ = _setup(make_user, make_org, add_member, make_repo, db)
    set_fake_github_data({"repos": GH})
    c = client_for(owner)
    for gid, expect in ((101, True), (102, False)):
        r = c.post(f"/orgs/{org.id}/repos", json={
            "github_repo_id": gid, "full_name": "x/yy", "default_branch": "main"})
        assert r.status_code == 201 and r.json()["repo"]["is_private"] is expect
    listed = client_for(member).get(f"/orgs/{org.id}/repos").json()
    assert all("is_private" in x for x in listed)
    pub = db.scalar(select(Repository).where(
        Repository.org_id == org.id, Repository.github_repo_id == 102))
    assert pub.github_private is False


def test_reindex_refreshes_github_private(db, make_user, make_org, add_member, make_repo,
                                          client_for, delays):
    owner, _, _, org, _, repo = _setup(make_user, make_org, add_member, make_repo, db)
    repo.github_repo_id = 101  # GitHub now reports it private
    db.commit()
    set_fake_github_data({"repos": GH})
    r = client_for(owner).post(f"/orgs/{org.id}/repos/{repo.id}/ingest", json={"kind": "full"})
    assert r.status_code == 202
    db.refresh(repo)
    assert repo.github_private is True and repo.is_private is True
