from functools import lru_cache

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
    embedding_model: str = "voyage-code-3"

    secret_key: str = "change-me"
    env: str = "development"
    frontend_url: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
