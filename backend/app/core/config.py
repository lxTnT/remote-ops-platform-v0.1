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
    feishu_app_id: str | None = None
    feishu_app_secret: SecretStr | None = None
    feishu_redirect_uri: str | None = None
    feishu_api_base_url: AnyHttpUrl = AnyHttpUrl("https://open.feishu.cn")
    feishu_allowed_tenant_keys: list[str] = []
    auth_state_ttl_seconds: int = 600
    auth_session_ttl_seconds: int = 28800
    auth_cookie_secure: bool = True
    admin_feishu_user_ids: list[str] = []
    cors_origins: list[AnyHttpUrl] = [
        AnyHttpUrl("http://localhost:5173"),
        AnyHttpUrl("http://127.0.0.1:5173"),
    ]


@lru_cache
def get_settings() -> Settings:
    # Required values are supplied by pydantic-settings from the environment or .env.
    return Settings()
