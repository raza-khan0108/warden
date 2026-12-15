import logging
import math
from types import SimpleNamespace

import pytest

from app.config import Settings, get_settings
from app.models.chunk import EMBEDDING_DIM
from app.services import embeddings
from app.services.embeddings import (
    ConfigError,
    EmbeddingError,
    FakeEmbedder,
    LocalEmbedder,
    VoyageEmbedder,
    get_embedder,
)


def test_fake_deterministic_unit_and_dim():
    e = FakeEmbedder()
    a, b = e.embed(["hello", "hello"])
    assert a == b and len(a) == get_settings().embedding_dim == 768
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-9)
    assert e.embed(["other"])[0] != a
    assert e.name == "fake-hash-768" and e.dim == 768
    assert e.embed(["hello"], input_type="query")[0] == a


class FakeVoyage:
    def __init__(self, dim=768, fail=None):
        self.calls = []
        self.dim = dim
        self.fail = fail

    def embed(self, texts, model=None, input_type=None, output_dimension=None, **kw):
        self.calls.append((len(texts), model, input_type, output_dimension))
        if self.fail:
            raise self.fail
        return SimpleNamespace(embeddings=[[0.1] * self.dim for _ in texts])


def test_voyage_batches_of_128():
    fv = FakeVoyage()
    e = VoyageEmbedder(client=fv, rpm=0, tpm=0)
    out = e.embed([f"t{i}" for i in range(300)], input_type="document")
    assert len(out) == 300
    assert [c[0] for c in fv.calls] == [128, 128, 44]
    assert all(c[1] == "voyage-code-4" and c[2] == "document" and c[3] == 768 for c in fv.calls)
    e.embed(["q"], input_type="query")
    assert fv.calls[-1][2] == "query"
    assert e.name == "voyage-code-4"


def test_voyage_dim_mismatch_is_permanent():
    e = VoyageEmbedder(client=FakeVoyage(dim=512), rpm=0, tpm=0)
    with pytest.raises(EmbeddingError) as ei:
        e.embed(["x"])
    assert ei.value.retryable is False


def test_voyage_errors_retryable_and_key_not_leaked(caplog):
    class RateLimit(Exception):
        status_code = 429

    secret = "pa-SUPERSECRETKEY123"
    e = VoyageEmbedder(client=FakeVoyage(fail=RateLimit(f"bad key {secret}")), rpm=0, tpm=0,
                       sleep=lambda s: None)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(EmbeddingError) as ei:
            e.embed(["x"])
    assert ei.value.retryable is True
    assert secret not in str(ei.value) and secret not in caplog.text
    e = VoyageEmbedder(client=FakeVoyage(fail=type("Auth", (Exception,), {"status_code": 401})()),
                       rpm=0, tpm=0)
    with pytest.raises(EmbeddingError) as ei:
        e.embed(["x"])
    assert ei.value.retryable is False


def _pick(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, str(v))
    get_settings.cache_clear()
    try:
        return get_embedder()
    finally:
        get_settings.cache_clear()


@pytest.fixture
def restore_settings(monkeypatch):
    monkeypatch.setattr(embeddings.VoyageEmbedder, "__init__", lambda self, *a, **k: None)
    yield
    monkeypatch.undo()
    monkeypatch.setenv("ENV", "test")
    get_settings.cache_clear()


def test_selection_matrix(monkeypatch, restore_settings):
    assert isinstance(_pick(monkeypatch, ENV="test", EMBEDDING_PROVIDER="voyage"), FakeEmbedder)
    assert isinstance(_pick(monkeypatch, ENV="test", EMBEDDING_PROVIDER="local"), FakeEmbedder)
    e = _pick(monkeypatch, ENV="development", EMBEDDING_PROVIDER="local")
    assert isinstance(e, LocalEmbedder) and e.name == "jinaai/jina-embeddings-v2-base-code"
    assert isinstance(_pick(monkeypatch, ENV="development", EMBEDDING_PROVIDER="fake"),
                      FakeEmbedder)


def test_voyage_with_768_is_config_error(monkeypatch, restore_settings):
    with pytest.raises(ConfigError, match="dim"):
        _pick(monkeypatch, ENV="development", EMBEDDING_PROVIDER="voyage", EMBEDDING_DIM=768)


def test_dim_must_match_db_column(monkeypatch, restore_settings):
    with pytest.raises(ConfigError, match="migration"):
        _pick(monkeypatch, ENV="development", EMBEDDING_PROVIDER="local", EMBEDDING_DIM=1024)


def test_defaults_are_local_jina_768(monkeypatch):
    for k in ("EMBEDDING_PROVIDER", "EMBEDDING_MODEL", "EMBEDDING_DIM", "VOYAGE_MODEL"):
        monkeypatch.delenv(k, raising=False)
    s = Settings(_env_file=None)
    assert (s.embedding_provider, s.embedding_model, s.embedding_dim, s.voyage_model) == (
        "local", "jinaai/jina-embeddings-v2-base-code", 768, "voyage-code-4")
    assert EMBEDDING_DIM == 768


class FakeFastembed:
    def __init__(self, dim=768):
        self.dim = dim
        self.batches = []

    def embed(self, texts, batch_size=None, **kw):
        texts = list(texts)
        self.batches.append(len(texts))
        for _ in texts:
            yield [0.5] * self.dim


def test_local_embedder_batches_dim_and_name():
    fm = FakeFastembed()
    e = LocalEmbedder(model=fm, batch_size=32)
    out = e.embed([f"t{i}" for i in range(70)])
    assert len(out) == 70 and all(len(v) == 768 for v in out)
    assert fm.batches == [32, 32, 6]
    assert e.name == "jinaai/jina-embeddings-v2-base-code" and e.dim == 768
    assert e.embed([]) == []


def test_local_embedder_dim_mismatch_is_permanent():
    e = LocalEmbedder(model=FakeFastembed(dim=512))
    with pytest.raises(EmbeddingError) as ei:
        e.embed(["x"])
    assert ei.value.retryable is False


def test_local_embedder_is_lazy_no_download():
    e = LocalEmbedder()  # constructing must not import fastembed or load anything
    assert e._model is None


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def _emb(client, clock, **kw):
    return VoyageEmbedder(client=client, clock=clock.now, sleep=clock.sleep, **kw)


def test_rpm_limiter_waits_for_window():
    clock = FakeClock()
    fv = FakeVoyage()
    e = _emb(fv, clock, rpm=3, tpm=0)
    for _ in range(3):
        e.embed(["x"])
    assert clock.sleeps == []
    e.embed(["x"])  # 4th request must wait for the first to leave the 60s window
    assert len(clock.sleeps) == 1 and 59.9 <= clock.sleeps[0] <= 60.1
    assert len(fv.calls) == 4


def test_tpm_batches_by_estimate_and_waits():
    clock = FakeClock()
    fv = FakeVoyage()
    e = _emb(fv, clock, rpm=3, tpm=10000)
    # 2500 chars ~ 1000 est tokens each; budget per request 6000 -> 6 items per batch
    out = e.embed(["a" * 2500] * 13)
    assert len(out) == 13
    assert [c[0] for c in fv.calls] == [6, 6, 1]
    # batch1 6000, batch2 would make 12000 > 9000 -> waits ~60s; then batch3 (1000) fits with 6000
    assert len(clock.sleeps) == 1 and 59.9 <= clock.sleeps[0] <= 60.1


def test_oversize_item_goes_alone_without_deadlock():
    clock = FakeClock()
    fv = FakeVoyage()
    e = _emb(fv, clock, rpm=3, tpm=10000)
    e.embed(["a" * 100_000, "b", "c"])
    assert [c[0] for c in fv.calls] == [1, 2]


def test_429_retry_then_success():
    class RL(Exception):
        status_code = 429

    class Flaky(FakeVoyage):
        def embed(self, texts, **kw):
            if len(self.calls) < 2:
                self.calls.append((len(texts), None, None, None))
                raise RL("slow down")
            return super().embed(texts, **kw)

    clock = FakeClock()
    e = _emb(Flaky(), clock, rpm=0, tpm=0)
    assert len(e.embed(["x"])) == 1
    assert clock.sleeps == [25.0, 25.0]


def test_429_exhaustion_is_retryable_and_hides_key():
    class RateLimitError(Exception):
        pass

    secret = "pa-SUPERSECRETKEY123"
    fv = FakeVoyage(fail=RateLimitError(f"key {secret}"))
    clock = FakeClock()
    e = _emb(fv, clock, rpm=0, tpm=0)
    with pytest.raises(EmbeddingError) as ei:
        e.embed(["x"])
    assert ei.value.retryable is True and secret not in str(ei.value)
    assert len(fv.calls) == 5 and clock.sleeps == [25.0] * 4


def test_local_embedder_sorts_by_length_and_restores_order():
    class Rec(FakeFastembed):
        def embed(self, texts, batch_size=None):
            self.seen = getattr(self, "seen", []) + [list(texts)]
            for t in texts:
                v = [0.0] * 768
                v[0] = float(len(t))
                yield v

    fm = Rec()
    e = LocalEmbedder(model=fm, batch_size=2, max_chars=5)
    out = e.embed(["abcdefghij", "a", "abc", "ab"])
    assert [v[0] for v in out] == [5.0, 1.0, 3.0, 2.0]  # original order, capped at 5 chars
    assert [len(t) for b in fm.seen for t in b] == [1, 2, 3, 5]  # batches go short -> long


def test_local_reranker_scores_and_caps_input():
    from app.services.embeddings import EmbeddingError, LocalReranker

    seen = {}

    class M:
        def rerank(self, query, docs):
            seen["docs"] = docs
            return iter([0.5, -1.0][: len(docs)])

    r = LocalReranker("m", cache_dir=None, model=M(), max_chars=5)
    assert r.score("q", ["abcdefgh", "x"]) == [0.5, -1.0]
    assert seen["docs"] == ["abcde", "x"]
    assert r.score("q", []) == []

    class Short:
        def rerank(self, q, d):
            return iter([1.0])

    with pytest.raises(EmbeddingError):
        LocalReranker("m", model=Short()).score("q", ["a", "b"])

    class Bad:
        def rerank(self, q, d):
            raise RuntimeError("secret text")

    with pytest.raises(EmbeddingError) as ei:
        LocalReranker("m", model=Bad()).score("q", ["a"])
    assert "secret" not in str(ei.value)
