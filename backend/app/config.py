import os
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://warden:warden@db:5432/warden"
    redis_url: str = "redis://redis:6379/0"

    github_app_id: str = ""
    github_app_private_key_path: str = ""
    github_webhook_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    github_app_slug: str = ""

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-5"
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

    embedding_dim: int = 768  # must equal the chunks.embedding column dim
    ingest_max_file_bytes: int = 500_000
    ingest_max_retries: int = 3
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
    env: str = "development"
    frontend_url: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
