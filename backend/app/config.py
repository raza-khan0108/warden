import os
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://warden:warden@db:5432/warden"
    # Migrations/DDL run as the owner role; the app runtime uses database_url (least privilege).
    owner_database_url: str = ""  # env OWNER_DATABASE_URL; empty falls back to database_url
    app_db_user: str = Field(
        default="warden_app", validation_alias=AliasChoices("WARDEN_APP_DB_USER")
    )
    # Empty = no runtime role is created by migration 0012.
    app_db_password: str = Field(
        default="", validation_alias=AliasChoices("WARDEN_APP_DB_PASSWORD")
    )
    redis_url: str = "redis://redis:6379/0"

    github_app_id: str = ""
    github_app_private_key_path: str = ""
    github_webhook_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    github_app_slug: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    # Must match an "Authorized redirect URI" of the Google OAuth client exactly.
    google_redirect_uri: str = "http://localhost:8000/auth/google/callback"
    # Optional no-scope PAT for reading public repos by URL (raises 60 -> 5000 req/h).
    github_public_token: str = ""
    # Repos a user may add by public URL (per user, across their workspaces) and the per-user
    # rate limit on the from-url endpoint (requests per window).
    max_public_repos_per_user: int = 5
    from_url_rate_limit: int = 10
    from_url_rate_window_seconds: int = 3600

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-5"

    # --- LLM router (see services/llm_router.py). Limits/policies come only from env. ---
    llm_chain: str = ""  # e.g. "ollama,groq,fake"; empty = anthropic if key else fake
    org_daily_token_budget: int = 0  # input+output tokens per org per UTC day; 0 = off
    llm_cache_ttl_seconds: int = 86400
    llm_breaker_failures: int = 3  # consecutive failures that open a provider's breaker
    llm_breaker_open_seconds: int = 30
    llm_default_cooldown_seconds: int = 30  # cooldown on 429 without Retry-After
    llm_output_reserve_tokens: int = 1024
    llm_timeout_seconds: float = 60.0
    fake_data_policy: str = "local"
    anthropic_data_policy: str = "paid_no_training"
    anthropic_rpm: int = 0
    anthropic_tpm: int = 0
    anthropic_rpd: int = 0
    anthropic_max_request_tokens: int = 0
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ollama_data_policy: str = "local"
    ollama_rpm: int = 0
    ollama_tpm: int = 0
    ollama_rpd: int = 0
    ollama_max_request_tokens: int = 24000
    # Unverified live: confirm these model ids/limits with one real call (check the provider
    # console / AI Studio for current free-tier quotas).
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_data_policy: str = "public_only"
    groq_rpm: int = 30
    groq_tpm: int = 8000
    groq_rpd: int = 1000
    groq_max_request_tokens: int = 8000
    # gpt-oss spends output tokens on hidden reasoning; "low" cuts that (and the 8K TPM cost).
    groq_reasoning_effort: str = "low"
    # Measured live: gpt-oss-120b returns an EMPTY reply in JSON mode on the agent's long prompt
    # (same request answers fine without it), and the retry would double the 8K-TPM cost.
    groq_json_mode: bool = False
    # Max seconds to wait for any chunk before failing over; 0 = use llm_timeout_seconds.
    groq_stall_timeout: float = 15.0
    gemini_api_key: str = ""
    # gemini-3.8-flash measured 10-45 s per tiny call (3 of 5 timed out) on 2026-12-13; the lite
    # model answers in ~1 s and passed the live agent read + write-proposal tasks. Avoid the
    # moving "-latest" aliases. 2.5-flash* now returns 404 for new users.
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_data_policy: str = "public_only"
    gemini_rpm: int = 10
    gemini_tpm: int = 250000
    gemini_rpd: int = 250
    gemini_max_request_tokens: int = 100000
    gemini_reasoning_effort: str = ""  # "" = provider default; measured as not needed/unsafe
    gemini_stall_timeout: float = 20.0
    voyage_api_key: str = ""
    embedding_provider: Literal["local", "voyage", "fake"] = "local"
    embedding_model: str = "jinaai/jina-embeddings-v2-base-code"  # local (fastembed) model id
    voyage_model: str = "voyage-code-4"
    fastembed_cache_dir: str | None = Field(
        default_factory=lambda: "/models" if os.path.isdir("/models") else None,
        validation_alias=AliasChoices("FASTEMBED_CACHE_PATH", "FASTEMBED_CACHE_DIR"),
    )
    voyage_rpm: int = 3  # requests/min cap (free tier without payment method); 0 = unlimited
    voyage_tpm: int = 10000  # tokens/min cap; 0 = unlimited

    embedding_threads: int = 0  # onnx intra-op threads for the local embedder; 0 = all CPUs
    embedding_dim: int = 768  # must equal the chunks.embedding column dim
    # Local cross-encoder reranker over the top-N fused hits (C1). Off unless measured to help.
    rerank_enabled: bool = False
    rerank_model: str = "jinaai/jina-reranker-v1-turbo-en"
    rerank_top_n: int = 20
    rerank_max_chars: int = 2000
    ingest_max_file_bytes: int = 500_000
    ingest_max_retries: int = 3
    max_tarball_bytes: int = 500 * 1024 * 1024  # abort a repo download past this size
    job_stuck_seconds: int = 1800  # queued/running jobs idle longer than this are reaped
    review_stuck_seconds: int = 900  # `running` PR reviews idle longer than this are failed
    max_pending_reviews_per_repo: int = 3  # open (queued/running/awaiting) reviews per repo
    sweep_interval_seconds: int = 300  # periodic stuck-job/review/approval sweep (celery beat)
    # Interactive import graph (C5): default node cap, hard max a client may ask for, and how long
    # a `building` cache row may sit before a request restarts it.
    diagram_max_nodes: int = 250
    diagram_hard_max_nodes: int = 1000
    diagram_build_stuck_seconds: int = 600
    celery_eager: bool = False  # run tasks inline (tests/dev only)
    github_api_url: str = "https://api.github.com"

    # Weak-retrieval cutoff on the BEST cosine distance among the hits. Calibrated on the eval set
    # with the local jina model (in-scope best <= 0.58; off-topic mostly >= 0.62). Re-calibrate
    # if the embedding model changes.
    chat_max_distance: float = 0.62
    chat_top_k: int = 8

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    secret_key: str = "change-me"
    approval_ttl_seconds: int = 86400  # how long a pending write waits for a human decision
    agent_max_steps: int = 8  # LLM calls per agent run; hitting it fails the run
    agent_max_writes: int = 3  # write requests per run; hitting it fails the run
    env: str = "development"
    # Fake GitHub writer/token/client are allowed only when ENV=test AND this is "1" AND the
    # database name ends in _test (see app/safety.py). Never set it outside the test suite.
    allow_fake_writes: str = Field(
        default="", validation_alias=AliasChoices("WARDEN_ALLOW_FAKE_WRITES")
    )
    max_pending_per_member: int = 5  # open write requests (pending/approved/executing) per user
    max_pending_per_org: int = 20  # ... per organization
    read_token_ttl_seconds: int = 60  # cache lifetime of repo+permission scoped READ tokens
    frontend_url: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
