"""Hybrid search: RRF, tenancy, filters, mismatch, identifier splitting. Offline (FakeEmbedder)."""
import uuid

import pytest

from app.models import Chunk, Document
from app.services import search as svc
from app.services.embeddings import FakeEmbedder

EMB = FakeEmbedder()


def add_chunk(db, org, repo, path, body, *, source_type="code", symbol=None, embed_text=None,
              model=None, embed=True, sha="a" * 40):
    doc = Document(org_id=org.id, repository_id=repo.id, source_type=source_type, path=path,
                   content_hash=uuid.uuid4().hex, commit_sha=sha)
    db.add(doc)
    db.flush()
    ch = Chunk(
        org_id=org.id, document_id=doc.id, text=body, symbol=symbol, start_line=1, end_line=5,
        embedding=EMB.embed([embed_text or body])[0] if embed else None,
        embedding_model=(model or EMB.name) if embed else None,
    )
    db.add(ch)
    db.commit()
    return ch


@pytest.fixture
def world(db, make_user, make_org, make_repo):
    owner = make_user()
    org = make_org(owner)
    repo = make_repo(org)
    return owner, org, repo


def test_identifier_splitting():
    assert svc.query_terms("parse_config") == ["parseconfig", "parse", "config"]
    assert svc.query_terms("verifyWebhook") == ["verifywebhook", "verify", "webhook"]
    assert svc.query_terms("HTTPServer") == ["httpserver", "http", "server"]
    # stopwords and 1-char tokens dropped
    assert svc.query_terms("how is the a x webhook") == ["webhook"]
    assert svc.build_tsquery("foo_bar; DROP TABLE x --'") == "foobar | foo | bar | drop | table"
    assert svc.build_tsquery("the a ?!") == ""


def test_fts_matches_split_identifier(db, world):
    _, org, repo = world
    c = add_chunk(db, org, repo, "a.py", "def parse_config(): pass", embed=False)
    add_chunk(db, org, repo, "b.py", "unrelated text here", embed=False)
    hits = svc.hybrid_search(db, org.id, "parseConfig", embedder=EMB)
    assert [h.chunk_id for h in hits] == [c.id]
    assert hits[0].fts_match and hits[0].fts_rank == 1
    assert hits[0].distance is None and hits[0].vec_rank is None


def test_rrf_ordering_and_fields(db, world):
    _, org, repo = world
    # both: exact embedding match AND text match -> top
    both = add_chunk(db, org, repo, "both.py", "alpha beta", symbol="alpha")
    vec_only = add_chunk(db, org, repo, "vec.py", "zzz qqq", embed_text="alpha beta")
    fts_only = add_chunk(db, org, repo, "fts.py", "alpha beta gamma", embed_text="something else")
    hits = svc.hybrid_search(db, org.id, "alpha beta", embedder=EMB)
    assert hits[0].chunk_id == both.id
    assert {h.chunk_id for h in hits} == {both.id, vec_only.id, fts_only.id}
    top = hits[0]
    assert top.vec_rank is not None and top.fts_rank is not None
    assert top.distance == pytest.approx(0.0, abs=1e-6)
    expected = (svc.VEC_WEIGHT / (svc.RRF_K + top.vec_rank)
                + svc.FTS_WEIGHT / (svc.RRF_K + top.fts_rank))
    assert top.rrf == pytest.approx(expected)
    assert top.rrf > max(h.rrf for h in hits[1:])
    assert top.repo == "acme/app" and top.sha == "a" * 40
    by_id = {h.chunk_id: h for h in hits}
    assert by_id[vec_only.id].fts_match is False and by_id[vec_only.id].fts_rank is None
    assert by_id[fts_only.id].distance is not None  # present in the vector leg too (all embedded)
    assert [h.rrf for h in hits] == sorted((h.rrf for h in hits), reverse=True)


def test_k_limits(db, world):
    _, org, repo = world
    for i in range(5):
        add_chunk(db, org, repo, f"f{i}.py", f"common word {i}")
    assert len(svc.hybrid_search(db, org.id, "common word", k=3, embedder=EMB)) == 3


def test_sha_falls_back_to_last_indexed(db, world):
    _, org, repo = world
    repo.last_indexed_sha = "b" * 40
    db.commit()
    add_chunk(db, org, repo, "a.py", "hello world", sha=None)
    assert svc.hybrid_search(db, org.id, "hello", embedder=EMB)[0].sha == "b" * 40


def test_org_isolation(db, make_user, make_org, make_repo):
    o1, o2 = make_user(), make_user()
    org1, org2 = make_org(o1), make_org(o2)
    r1, r2 = make_repo(org1, "a/one"), make_repo(org2, "b/two")
    c1 = add_chunk(db, org1, r1, "x.py", "secret token handler")
    c2 = add_chunk(db, org2, r2, "x.py", "secret token handler")
    h1 = svc.hybrid_search(db, org1.id, "secret token handler", embedder=EMB)
    h2 = svc.hybrid_search(db, org2.id, "secret token handler", embedder=EMB)
    assert [h.chunk_id for h in h1] == [c1.id]
    assert [h.chunk_id for h in h2] == [c2.id]
    # a foreign repo_id yields nothing
    assert svc.hybrid_search(db, org1.id, "secret", repository_id=r2.id, embedder=EMB) == []


def test_chunk_org_mismatch_with_document_never_leaks(db, make_user, make_org, make_repo):
    o1, o2 = make_user(), make_user()
    org1, org2 = make_org(o1), make_org(o2)
    r1 = make_repo(org1)
    c = add_chunk(db, org1, r1, "x.py", "leaky words")
    c.org_id = org2.id  # corrupted row: chunk says org2, document says org1
    db.commit()
    assert svc.hybrid_search(db, org1.id, "leaky words", embedder=EMB) == []
    assert svc.hybrid_search(db, org2.id, "leaky words", embedder=EMB) == []


def test_repo_and_path_and_source_filters(db, world, make_repo):
    _, org, repo = world
    repo2 = make_repo(org, "acme/other")
    a = add_chunk(db, org, repo, "src/app/a.py", "needle")
    b = add_chunk(db, org, repo, "docs/b.md", "needle", source_type="doc")
    c = add_chunk(db, org, repo2, "src/app/c.py", "needle")

    def ids(**kw):
        return {h.chunk_id for h in svc.hybrid_search(db, org.id, "needle", embedder=EMB, **kw)}

    assert ids() == {a.id, b.id, c.id}
    assert ids(repository_id=repo.id) == {a.id, b.id}
    assert ids(path_prefix="src/") == {a.id, c.id}
    assert ids(repository_id=repo.id, path_prefix="src/") == {a.id}
    assert ids(source_types=["doc"]) == {b.id}


def test_like_wildcards_escaped(db, world):
    _, org, repo = world
    lit = add_chunk(db, org, repo, "a_b/x.py", "needle")
    other = add_chunk(db, org, repo, "aXb/x.py", "needle")
    pct = add_chunk(db, org, repo, "100%/y.py", "needle")

    def ids(p):
        return {h.chunk_id for h in svc.hybrid_search(db, org.id, "needle", path_prefix=p,
                                                      embedder=EMB)}

    assert ids("a_b/") == {lit.id}  # '_' is literal, not "any char"
    assert ids("%") == set()
    assert ids("100%") == {pct.id}
    assert other.id not in ids("a_")


def test_mismatch_raises_409_with_both_models(db, world):
    _, org, repo = world
    add_chunk(db, org, repo, "a.py", "hello", model="voyage-code-3")
    with pytest.raises(svc.EmbeddingMismatchError) as ei:
        svc.hybrid_search(db, org.id, "hello", embedder=EMB)
    e = ei.value
    assert e.status_code == 409
    assert EMB.name in e.detail and "voyage-code-3" in e.detail and "Re-index" in e.detail
    assert isinstance(e, svc.SearchError)


def test_mismatch_ignores_other_org_and_null_models(db, make_user, make_org, make_repo):
    o1, o2 = make_user(), make_user()
    org1, org2 = make_org(o1), make_org(o2)
    r1, r2 = make_repo(org1), make_repo(org2)
    add_chunk(db, org2, r2, "a.py", "hello", model="other-model")
    ok = add_chunk(db, org1, r1, "a.py", "hello")
    add_chunk(db, org1, r1, "n.py", "hello again", embed=False)
    hits = svc.hybrid_search(db, org1.id, "hello", embedder=EMB)
    assert ok.id in {h.chunk_id for h in hits}


def test_empty_query_and_no_corpus(db, world):
    _, org, _ = world
    assert svc.hybrid_search(db, org.id, "   ", embedder=EMB) == []
    assert svc.hybrid_search(db, org.id, "anything", embedder=EMB) == []


def test_injection_text_is_inert(db, world):
    _, org, repo = world
    add_chunk(db, org, repo, "a.py", "hello", embed=False)
    svc.hybrid_search(db, org.id, "'); DROP TABLE chunks; -- & | ! ( ) :*", embedder=EMB)
    assert db.query(Chunk).count() == 1


# ---- API ----

def test_search_api(db, client_for, world):
    owner, org, repo = world
    add_chunk(db, org, repo, "api/github.py", "def webhook(): verify signature", symbol="webhook")
    c = client_for(owner)
    r = c.get(f"/orgs/{org.id}/search", params={"q": "webhook signature", "k": 999})
    assert r.status_code == 200
    body = r.json()
    assert body["hits"][0]["path"] == "api/github.py"
    assert body["hits"][0]["fts_match"] is True
    assert body["hits"][0]["repo"] == "acme/app"
    r = c.get(f"/orgs/{org.id}/search", params={"q": "webhook", "repo_id": str(repo.id),
                                                "path": "nope/"})
    assert r.json()["hits"] == []


def test_search_api_auth_and_validation(db, client, client_for, make_user, world):
    owner, org, _ = world
    assert client.get(f"/orgs/{org.id}/search", params={"q": "x"}).status_code == 401
    outsider = client_for(make_user())
    assert outsider.get(f"/orgs/{org.id}/search", params={"q": "x"}).status_code == 403
    c = client_for(owner)
    assert c.get(f"/orgs/{org.id}/search").status_code == 422
    assert c.get(f"/orgs/{org.id}/search", params={"q": "x" * 501}).status_code == 422


def test_search_api_mismatch_409(db, client_for, world):
    owner, org, repo = world
    add_chunk(db, org, repo, "a.py", "hello", model="voyage-code-3")
    r = client_for(owner).get(f"/orgs/{org.id}/search", params={"q": "hello"})
    assert r.status_code == 409
    assert "voyage-code-3" in r.json()["detail"] and "re-index" in r.json()["detail"].lower()


def test_code_tsv_matches_whole_and_parts(db, world):
    """Migration 0013: chunk text `parse_config` / `parseConfig` / `a.b_c` is findable by whole
    identifier, by each part, and snake vs camel spellings meet in the middle."""
    _, org, repo = world
    snake = add_chunk(db, org, repo, "s.py", "def parse_config(path): pass", embed=False)
    camel = add_chunk(db, org, repo, "c.ts", "function loadUserProfile() {}", embed=False)
    dotted = add_chunk(db, org, repo, "d.py", "from app.services.search import x", embed=False)
    add_chunk(db, org, repo, "n.py", "unrelated words only", embed=False)

    def ids(q):
        return {h.chunk_id for h in svc.hybrid_search(db, org.id, q, embedder=EMB)}

    assert ids("parse_config") == {snake.id}
    assert ids("parseConfig") == {snake.id}  # camel query hits the snake chunk via the joined form
    assert ids("config") == {snake.id}
    assert ids("load_user_profile") == {camel.id}
    assert ids("loadUserProfile") == {camel.id}
    assert ids("profile") == {camel.id}
    assert ids("services") == {dotted.id}
    assert ids("appservicessearch") == {dotted.id}


def test_search_options_override_weights(db, world):
    _, org, repo = world
    add_chunk(db, org, repo, "a.py", "alpha beta", symbol="alpha")
    a = svc.hybrid_search(db, org.id, "alpha beta", embedder=EMB, rrf_k=60, fts_weight=1.0)[0]
    assert a.rrf == pytest.approx(1 / (60 + a.vec_rank) + 1 / (60 + a.fts_rank))


class _FakeReranker:
    name = "fake-rerank"

    def __init__(self, prefer):
        self.prefer = prefer
        self.calls = 0

    def score(self, query, docs):
        self.calls += 1
        return [1.0 if self.prefer in d else 0.0 for d in docs]


def test_rerank_reorders_and_truncates(db, world):
    _, org, repo = world
    best = add_chunk(db, org, repo, "best.py", "alpha beta", symbol="alpha")
    other = add_chunk(db, org, repo, "other.py", "alpha beta gamma delta", embed_text="zzz")
    base = svc.hybrid_search(db, org.id, "alpha beta", embedder=EMB, rerank=False)
    assert base[0].chunk_id == best.id and base[0].rerank_score is None
    rr = _FakeReranker("gamma")
    out = svc.hybrid_search(db, org.id, "alpha beta", embedder=EMB, rerank=True, reranker=rr, k=1)
    assert rr.calls == 1
    assert [h.chunk_id for h in out] == [other.id]
    assert out[0].rerank_score == 1.0


def test_rerank_failure_keeps_fused_order(db, world):
    from app.services.embeddings import EmbeddingError

    class Boom:
        name = "boom"

        def score(self, q, d):
            raise EmbeddingError("x", retryable=False)

    _, org, repo = world
    best = add_chunk(db, org, repo, "best.py", "alpha beta", symbol="alpha")
    out = svc.hybrid_search(db, org.id, "alpha beta", embedder=EMB, rerank=True, reranker=Boom())
    assert out[0].chunk_id == best.id


def test_rerank_off_in_test_env_by_default(db, world):
    from app.services.embeddings import get_reranker

    assert get_reranker() is None
