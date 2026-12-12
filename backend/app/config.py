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

    secret_key: str = "change-me"
    env: str = "development"
    frontend_url: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
