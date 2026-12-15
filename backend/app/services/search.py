"""Hybrid retrieval: pgvector cosine + Postgres full text, merged with reciprocal rank fusion.

Every query filters `org_id` on chunks AND documents (and repositories). User text is only ever
passed as bind parameters; the tsquery is built from sanitised `[a-z0-9]+` lexemes. Neither the
query text nor chunk text is logged.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.services.embeddings import Embedder, EmbeddingError, Reranker, get_embedder, get_reranker

log = logging.getLogger(__name__)

RRF_K = 10  # tuned on the tune split (C1 step 2); was 60
VEC_WEIGHT = 1.0
FTS_WEIGHT = 0.75  # vector leg weight stays 1.0
LEG_LIMIT = 50
MAX_QUERY_CHARS = 2000
MAX_TERMS = 40

STOPWORDS = frozenset(
    """a an and are as at be but by can do does did for from has have how i if in into is it its
    me my of on or our so than that the their them then there these they this to us was we were
    what when where which who why will with would you your about""".split()
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


class SearchError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class EmbeddingMismatchError(SearchError):
    """Stored chunk embeddings come from a different model than the query embedder."""

    def __init__(self, query_model: str, stored_models: list[str]):
        stored = ", ".join(sorted(stored_models))
        super().__init__(
            409,
            f"Embedding model mismatch: the query embedder is '{query_model}' but the indexed "
            f"chunks were embedded with '{stored}'. Re-index the repository so the stored "
            "embeddings use the configured model.",
        )
        self.query_model = query_model
        self.stored_models = sorted(stored_models)


@dataclass
class SearchHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    repository_id: uuid.UUID
    repo: str  # repositories.full_name
    path: str
    sha: str | None
    start_line: int
    end_line: int
    symbol: str | None
    text: str
    source_type: str
    rrf: float
    vec_rank: int | None  # 1-based position in the vector leg, None if absent
    fts_rank: int | None  # 1-based position in the FTS leg, None if no FTS match
    distance: float | None  # cosine distance, None if not in the vector leg
    fts_match: bool = False
    rerank_score: float | None = None  # cross-encoder score when reranking ran


def query_terms(query: str) -> list[str]:
    """Lowercased lexemes for an OR tsquery. snake_case and camelCase identifiers contribute
    both the whole identifier and its parts. Stopwords and 1-char tokens are dropped."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(t: str) -> None:
        t = t.lower()
        if len(t) > 1 and t not in STOPWORDS and t not in seen:
            seen.add(t)
            terms.append(t)

    for tok in _TOKEN_RE.findall(query[:MAX_QUERY_CHARS]):
        parts = [p for chunk in tok.split("_") for p in _CAMEL_RE.findall(chunk)]
        if len(parts) > 1:
            add(tok.replace("_", ""))  # whole identifier (matches single-word lexemes)
        for p in parts:
            add(p)
        if len(terms) >= MAX_TERMS:
            break
    return terms[:MAX_TERMS]


def build_tsquery(query: str) -> str:
    """OR tsquery string of sanitised lexemes (each `[a-z0-9]+`), '' if nothing usable."""
    return " | ".join(f"{t}" for t in query_terms(query) if re.fullmatch(r"[a-z0-9]+", t))


def escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _filters(repository_id, path_prefix, source_types) -> tuple[str, dict]:
    sql, params = "", {}
    if repository_id is not None:
        sql += " AND d.repository_id = :repo_id"
        params["repo_id"] = repository_id
    if path_prefix:
        sql += " AND d.path LIKE :path_like ESCAPE '\\'"
        params["path_like"] = escape_like(path_prefix) + "%"
    if source_types:
        sql += " AND d.source_type = ANY(:source_types)"
        params["source_types"] = list(source_types)
    return sql, params


def get_reranker_forced() -> Reranker:
    """A reranker even when RERANK_ENABLED is off (explicit per-call rerank=True, e.g. the eval)."""
    from app.services.embeddings import LocalReranker

    return LocalReranker()


def hybrid_search(
    db: Session,
    org_id: uuid.UUID,
    query: str,
    *,
    k: int = 8,
    repository_id: uuid.UUID | None = None,
    path_prefix: str | None = None,
    source_types: list[str] | tuple[str, ...] | None = None,
    embedder: Embedder | None = None,
    rrf_k: int | None = None,
    vec_weight: float | None = None,
    fts_weight: float | None = None,
    rerank: bool | None = None,
    reranker: Reranker | None = None,
) -> list[SearchHit]:
    query = query.strip()[:MAX_QUERY_CHARS]
    if not query or k < 1:
        return []
    embedder = embedder or get_embedder()
    filt, params = _filters(repository_id, path_prefix, source_types)
    params["org"] = org_id

    # Embedding-model check over the org/repo-scoped candidate chunks.
    models = {
        r[0]
        for r in db.execute(
            text(
                "SELECT DISTINCT c.embedding_model FROM chunks c "
                "JOIN documents d ON d.id = c.document_id "
                "WHERE c.org_id = :org AND d.org_id = :org AND c.embedding IS NOT NULL" + filt
            ),
            params,
        )
    }
    stored = {m for m in models if m is not None}
    if stored and stored != {embedder.name}:
        raise EmbeddingMismatchError(embedder.name, sorted(stored))
    use_vec = bool(models)

    tsq = build_tsquery(query)
    use_fts = bool(tsq)
    if not use_vec and not use_fts:
        return []

    base = (
        "FROM chunks c JOIN documents d ON d.id = c.document_id "
        "WHERE c.org_id = :org AND d.org_id = :org" + filt
    )
    ctes = []
    if use_vec:
        qvec = embedder.embed([query], input_type="query")[0]
        params["qvec"] = "[" + ",".join(repr(float(x)) for x in qvec) + "]"
        ctes.append(
            "vec AS (SELECT c.id, c.embedding <=> CAST(:qvec AS vector) AS dist, "
            "row_number() OVER (ORDER BY c.embedding <=> CAST(:qvec AS vector), c.id) AS rn "
            f"{base} AND c.embedding IS NOT NULL "
            "ORDER BY dist, c.id LIMIT :leg)"
        )
    else:
        ctes.append("vec AS (SELECT NULL::uuid AS id, NULL::float8 AS dist, NULL::bigint AS rn "
                    "WHERE false)")
    if use_fts:
        params["tsq"] = tsq
        ctes.append(
            "fts AS (SELECT c.id, ts_rank_cd(c.tsv, q.q) AS rank, "
            "row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q.q) DESC, c.id) AS rn "
            "FROM chunks c JOIN documents d ON d.id = c.document_id, "
            "to_tsquery('simple', :tsq) AS q(q) "
            "WHERE c.org_id = :org AND d.org_id = :org" + filt + " AND c.tsv @@ q.q "
            "ORDER BY rank DESC, c.id LIMIT :leg)"
        )
    else:
        ctes.append("fts AS (SELECT NULL::uuid AS id, NULL::float8 AS rank, NULL::bigint AS rn "
                    "WHERE false)")
    params["leg"] = LEG_LIMIT
    if rerank is None:
        rerank = get_settings().rerank_enabled
    reranker = (reranker or get_reranker()) if rerank else None
    if rerank and reranker is None and get_settings().env != "test":
        reranker = get_reranker_forced()
    fetch = max(k, get_settings().rerank_top_n) if reranker is not None else k
    params["k"] = fetch
    params["rrf_k"] = RRF_K if rrf_k is None else rrf_k
    params["wv"] = VEC_WEIGHT if vec_weight is None else vec_weight
    params["wf"] = FTS_WEIGHT if fts_weight is None else fts_weight

    sql = (
        "WITH " + ", ".join(ctes) + ", merged AS ("
        "SELECT coalesce(v.id, f.id) AS id, v.rn AS vec_rank, f.rn AS fts_rank, v.dist AS dist, "
        "coalesce(:wv / (:rrf_k + v.rn), 0) + coalesce(:wf / (:rrf_k + f.rn), 0) AS rrf "
        "FROM vec v FULL OUTER JOIN fts f ON f.id = v.id) "
        "SELECT c.id, c.document_id, d.repository_id, r.full_name, d.path, "
        "coalesce(d.commit_sha, r.last_indexed_sha) AS sha, c.start_line, c.end_line, c.symbol, "
        "c.text, d.source_type, m.rrf, m.vec_rank, m.fts_rank, m.dist "
        "FROM merged m JOIN chunks c ON c.id = m.id "
        "JOIN documents d ON d.id = c.document_id "
        "JOIN repositories r ON r.id = d.repository_id "
        "WHERE c.org_id = :org AND d.org_id = :org AND r.org_id = :org "
        "ORDER BY m.rrf DESC, c.id LIMIT :k"
    )
    rows = db.execute(text(sql), params).all()
    hits = [
        SearchHit(
            chunk_id=r[0], document_id=r[1], repository_id=r[2], repo=r[3], path=r[4], sha=r[5],
            start_line=r[6], end_line=r[7], symbol=r[8], text=r[9], source_type=r[10],
            rrf=float(r[11]), vec_rank=int(r[12]) if r[12] is not None else None,
            fts_rank=int(r[13]) if r[13] is not None else None,
            distance=float(r[14]) if r[14] is not None else None,
            fts_match=r[13] is not None,
        )
        for r in rows
    ]
    if reranker is not None and len(hits) > 1:
        try:
            scores = reranker.score(query, [h.text for h in hits])
        except EmbeddingError:
            log.warning("rerank failed; keeping fused order")
        else:
            for h, sc in zip(hits, scores, strict=True):
                h.rerank_score = sc
            hits.sort(key=lambda h: (-(h.rerank_score or 0.0), -h.rrf, str(h.chunk_id)))
    hits = hits[:k]
    log.info("hybrid_search org=%s hits=%d vec=%s fts=%s", org_id, len(hits), use_vec, use_fts)
    return hits
