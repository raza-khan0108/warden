"""Embedding providers: local (fastembed, default), Voyage, deterministic hash vectors (tests).

The API key is never logged or included in exception messages.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import struct
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Literal, Protocol

from app.config import get_settings

log = logging.getLogger(__name__)

InputType = Literal["document", "query"]
MAX_BATCH = 128
WINDOW_SECONDS = 60.0
BATCH_TPM_FRACTION = 0.6
TPM_HEADROOM = 0.9
RATE_LIMIT_SLEEP = 25.0
RATE_LIMIT_RETRIES = 4
CHARS_PER_TOKEN = 2.5  # conservative; observed ~2.6 on real code


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


class EmbeddingError(RuntimeError):
    """Embedding failed. `retryable` hints that the caller may retry (rate limit / transient)."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


class ConfigError(RuntimeError):
    """Embedding configuration is inconsistent (provider/model/dim/DB column)."""


VOYAGE_DIMS = (256, 512, 1024, 2048)
LOCAL_MODEL_DIMS = {"jinaai/jina-embeddings-v2-base-code": 768}
LOCAL_BATCH = 8  # measured: 8 beat 16/32 on CPU (small batches + length sorting = less padding)
LOCAL_MAX_CHARS = 4000  # embed-input cap: attention cost grows with length; model max is 8192 tok


class Embedder(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def dim(self) -> int: ...
    def embed(self, texts: list[str], input_type: InputType = "document") -> list[list[float]]: ...


class FakeEmbedder:
    """Deterministic unit vectors derived from sha256(text). No network."""

    def __init__(self, dim: int | None = None):
        self._dim = dim or get_settings().embedding_dim

    @property
    def name(self) -> str:
        return f"fake-hash-{self._dim}"

    model = name

    @property
    def dim(self) -> int:
        return self._dim

    def _one(self, text: str) -> list[float]:
        vals: list[float] = []
        counter = 0
        seed = text.encode("utf-8")
        while len(vals) < self._dim:
            digest = hashlib.sha256(seed + b"\x00" + counter.to_bytes(4, "big")).digest()
            for (u,) in struct.iter_unpack(">I", digest):
                vals.append(u / 2**31 - 1.0)  # [-1, 1)
            counter += 1
        vals = vals[: self._dim]
        norm = math.sqrt(sum(v * v for v in vals)) or 1.0
        return [v / norm for v in vals]

    def embed(self, texts: list[str], input_type: InputType = "document") -> list[list[float]]:
        return [self._one(t) for t in texts]


class VoyageEmbedder:
    def __init__(self, api_key: str | None = None, model: str | None = None,
                 dim: int | None = None, client: Any = None, *,
                 rpm: int | None = None, tpm: int | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        s = get_settings()
        self._model = model or s.voyage_model
        self._dim = dim or s.embedding_dim
        self._rpm = s.voyage_rpm if rpm is None else rpm
        self._tpm = s.voyage_tpm if tpm is None else tpm
        self._clock = clock
        self._sleep = sleep
        self._window: deque[tuple[float, int]] = deque()  # (request time, estimated tokens)
        if client is None:
            import voyageai

            client = voyageai.Client(api_key=api_key or s.voyage_api_key, max_retries=0, timeout=60)
        self._client = client

    @property
    def name(self) -> str:
        return self._model

    model = name

    @property
    def dim(self) -> int:
        return self._dim

    def _batches(self, texts: list[str]) -> list[tuple[list[str], int]]:
        """Greedy split by estimated tokens (<= 60% of tpm per request, <= MAX_BATCH items).
        A single oversize item always goes alone."""
        budget = self._tpm * BATCH_TPM_FRACTION if self._tpm else math.inf
        out: list[tuple[list[str], int]] = []
        cur: list[str] = []
        cur_tok = 0
        for t in texts:
            est = estimate_tokens(t)
            if cur and (len(cur) >= MAX_BATCH or cur_tok + est > budget):
                out.append((cur, cur_tok))
                cur, cur_tok = [], 0
            cur.append(t)
            cur_tok += est
        if cur:
            out.append((cur, cur_tok))
        return out

    def _wait_for_capacity(self, est: int) -> None:
        """Block (via injected sleep) until a request of `est` tokens fits the 60s window."""
        while True:
            now = self._clock()
            while self._window and now - self._window[0][0] >= WINDOW_SECONDS:
                self._window.popleft()
            if not self._window:
                return  # an empty window always admits (lets oversize items through alone)
            used = sum(t for _, t in self._window)
            rpm_full = bool(self._rpm) and len(self._window) >= self._rpm
            tpm_full = bool(self._tpm) and used + est > TPM_HEADROOM * self._tpm
            if not (rpm_full or tpm_full):
                return
            self._sleep(max(self._window[0][0] + WINDOW_SECONDS - now, 0.0) + 0.01)

    def _request(self, batch: list[str], est: int, input_type: InputType) -> Any:
        attempt = 0
        while True:
            self._wait_for_capacity(est)
            self._window.append((self._clock(), est))
            try:
                return self._client.embed(
                    batch, model=self._model, input_type=input_type, output_dimension=self._dim
                )
            except Exception as e:  # noqa: BLE001 - never surface provider text (may echo headers)
                status = getattr(e, "status_code", None)
                limited = status == 429 or type(e).__name__ == "RateLimitError"
                if limited and attempt < RATE_LIMIT_RETRIES:
                    attempt += 1
                    log.warning("Voyage rate limited; sleeping %ss (retry %d)", RATE_LIMIT_SLEEP,
                                attempt)
                    self._sleep(RATE_LIMIT_SLEEP)
                    continue
                retryable = status is None or status == 429 or status >= 500
                raise EmbeddingError(
                    f"Voyage embed failed ({type(e).__name__}"
                    + (f", status {status})" if status else ")"),
                    retryable=retryable,
                ) from None

    def embed(self, texts: list[str], input_type: InputType = "document") -> list[list[float]]:
        out: list[list[float]] = []
        for batch, est in self._batches(texts):
            res = self._request(batch, est, input_type)
            vecs = [list(map(float, v)) for v in res.embeddings]
            if len(vecs) != len(batch) or any(len(v) != self._dim for v in vecs):
                raise EmbeddingError(
                    f"Voyage returned unexpected shape (expected dim {self._dim})", retryable=False
                )
            out.extend(vecs)
        return out


class LocalEmbedder:
    """fastembed (ONNX) on CPU. Import and model load are lazy; no rate limiting."""

    def __init__(self, model_name: str | None = None, dim: int | None = None,
                 cache_dir: str | None = None, model: Any = None, batch_size: int = LOCAL_BATCH,
                 threads: int | None = None, max_chars: int = LOCAL_MAX_CHARS):
        s = get_settings()
        self._name = model_name or s.embedding_model
        self._expected_dim = dim or s.embedding_dim
        self._cache_dir = cache_dir if cache_dir is not None else s.fastembed_cache_dir
        self._batch = batch_size
        self._threads = threads if threads is not None else (
            s.embedding_threads or os.cpu_count() or None)
        self._max_chars = max_chars
        self._model = model
        self._dim: int | None = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._name

    model_id = name

    @property
    def dim(self) -> int:
        return self._dim if self._dim is not None else self._expected_dim

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from fastembed import TextEmbedding

                    self._model = TextEmbedding(
                        self._name, cache_dir=self._cache_dir,
                        **({"threads": self._threads} if self._threads else {}),
                    )
                except Exception as e:  # noqa: BLE001
                    raise EmbeddingError(
                        f"Could not load local embedding model {self._name} ({type(e).__name__})",
                        retryable=False,
                    ) from None
            return self._model

    def embed(self, texts: list[str], input_type: InputType = "document") -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        # Longest-last ordering makes each ONNX batch uniform in length (less padding); the
        # original order is restored below. Inputs are capped so one huge chunk can't dominate.
        capped = [t[: self._max_chars] for t in texts]
        order = sorted(range(len(capped)), key=lambda i: len(capped[i]))
        out: list[list[float] | None] = [None] * len(texts)
        for i in range(0, len(order), self._batch):
            idx = order[i : i + self._batch]
            batch = [capped[j] for j in idx]
            try:
                vecs = [[float(x) for x in v] for v in model.embed(batch, batch_size=self._batch)]
            except Exception as e:  # noqa: BLE001
                raise EmbeddingError(
                    f"Local embed failed ({type(e).__name__})", retryable=False
                ) from None
            if len(vecs) != len(batch) or any(len(v) != self._expected_dim for v in vecs):
                raise EmbeddingError(
                    f"Local model {self._name} returned unexpected shape "
                    f"(expected dim {self._expected_dim})", retryable=False)
            for j, v in zip(idx, vecs, strict=True):
                out[j] = v
        self._dim = self._expected_dim
        return out  # type: ignore[return-value]


class Reranker(Protocol):
    @property
    def name(self) -> str: ...
    def score(self, query: str, docs: list[str]) -> list[float]: ...


class LocalReranker:
    """fastembed cross-encoder (ONNX, CPU). Lazy load; scores are only comparable within one call.
    Never logs query or document text."""

    def __init__(self, model_name: str | None = None, cache_dir: str | None = None,
                 model: Any = None, max_chars: int | None = None):
        s = get_settings()
        self._name = model_name or s.rerank_model
        self._cache_dir = cache_dir if cache_dir is not None else s.fastembed_cache_dir
        self._max_chars = max_chars or s.rerank_max_chars
        self._model = model
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._name

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from fastembed.rerank.cross_encoder import TextCrossEncoder

                    self._model = TextCrossEncoder(self._name, cache_dir=self._cache_dir)
                except Exception as e:  # noqa: BLE001
                    raise EmbeddingError(
                        f"Could not load reranker {self._name} ({type(e).__name__})",
                        retryable=False,
                    ) from None
            return self._model

    def score(self, query: str, docs: list[str]) -> list[float]:
        if not docs:
            return []
        model = self._load()
        try:
            out = [float(x) for x in model.rerank(query, [d[: self._max_chars] for d in docs])]
        except Exception as e:  # noqa: BLE001
            raise EmbeddingError(f"Rerank failed ({type(e).__name__})", retryable=False) from None
        if len(out) != len(docs):
            raise EmbeddingError("Reranker returned a wrong number of scores", retryable=False)
        return out


_reranker: Reranker | None = None
_reranker_lock = threading.Lock()


def get_reranker() -> Reranker | None:
    """The shared local reranker, or None when disabled in config or running tests (ENV=test)."""
    global _reranker
    s = get_settings()
    if s.env == "test" or not s.rerank_enabled:
        return None
    with _reranker_lock:
        if _reranker is None:
            _reranker = LocalReranker()
        return _reranker


def get_embedder() -> Embedder:
    s = get_settings()
    if s.env == "test":
        return FakeEmbedder()
    from app.models.chunk import EMBEDDING_DIM

    if s.embedding_dim != EMBEDDING_DIM:
        raise ConfigError(
            f"EMBEDDING_DIM={s.embedding_dim} does not match the database column "
            f"chunks.embedding (vector({EMBEDDING_DIM})); a dimension migration is needed."
        )
    if s.embedding_provider == "fake":
        return FakeEmbedder()
    if s.embedding_provider == "voyage":
        if s.embedding_dim not in VOYAGE_DIMS:
            raise ConfigError(
                f"Voyage supports output dimensions {VOYAGE_DIMS}, not {s.embedding_dim}. "
                "Use a supported dim (requires a dim migration of chunks.embedding) or switch "
                "EMBEDDING_PROVIDER."
            )
        return VoyageEmbedder()
    known = LOCAL_MODEL_DIMS.get(s.embedding_model)
    if known is not None and known != s.embedding_dim:
        raise ConfigError(
            f"Local model {s.embedding_model} outputs {known} dims but EMBEDDING_DIM="
            f"{s.embedding_dim}."
        )
    return LocalEmbedder()
