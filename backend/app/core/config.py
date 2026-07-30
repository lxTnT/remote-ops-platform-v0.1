from functools import lru_cache

from pydantic import AnyHttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="APP_",
        extra="ignore",
    )

    name: str = "Hospital Remote Operations Platform"
    environment: str = "development"
    log_level: str = "INFO"
    database_url: SecretStr
    cors_origins: list[AnyHttpUrl] = [
        AnyHttpUrl("http://localhost:5173"),
        AnyHttpUrl("http://127.0.0.1:5173"),
    ]


@lru_cache
def get_settings() -> Settings:
    # Required values are supplied by pydantic-settings from the environment or .env.
    return Settings()  # type: ignore[call-arg]
