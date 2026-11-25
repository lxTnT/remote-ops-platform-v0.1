from __future__ import annotations

import ipaddress
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BrowserTransportMode = Literal["http", "https"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="GATEWAY_",
        extra="ignore",
    )

    name: str = "Remote Ops Guacamole Gateway"
    environment: str = "development"
    log_level: str = "INFO"
    database_url: SecretStr
    api_base_url: AnyHttpUrl
    gateway_key: SecretStr = Field(min_length=16)
    control_key: SecretStr = Field(min_length=16)
    event_key: SecretStr = Field(min_length=16)
    # A fourth direction key is only available to the Guacamole extension.
    # ``None`` is intentionally fail-closed for the pre-production scaffold.
    extension_key: SecretStr | None = None
    collaboration_enabled: bool = False
    hospital_access_enforced: bool = False
    browser_allowed_origins: list[AnyHttpUrl] = Field(default_factory=list)
    browser_transport_mode: BrowserTransportMode = "http"
    browser_cookie_secure: bool = False
    browser_cookie_name: str = "remote_ops_browser_session"
    guacamole_ticket_cookie_name: str = "remote_ops_guacamole_ticket"
    # P2-003B must set the concrete Guacamole browser path after its 1.6.0
    # extension evidence is frozen.  Empty is fail-closed for the C contract.
    handoff_allowed_paths: list[str] = Field(default_factory=list)
    launch_ttl_seconds: int = Field(default=300, ge=60, le=3600)
    # The browser ticket must survive the complete controlled browser handoff,
    # while remaining bounded by the launch contract below.
    browser_ticket_ttl_seconds: int = Field(default=300, ge=15, le=300)
    handoff_claim_ttl_seconds: int = Field(default=30, ge=5, le=300)
    redeem_claim_ttl_seconds: int = Field(default=30, ge=5, le=120)
    event_retry_deadline_seconds: int = Field(default=86400, ge=3600, le=172800)
    event_worker_lease_seconds: int = Field(default=30, ge=5, le=300)
    browser_session_reap_grace_seconds: int = Field(default=60, ge=15, le=3600)
    browser_session_reap_interval_seconds: int = Field(default=30, ge=5, le=3600)
    api_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    max_event_attempts: int = Field(default=10, ge=1, le=100)
    backoff_seconds: list[int] = Field(default_factory=lambda: [1, 2, 4, 8, 15])
    guacamole_browser_origin: AnyHttpUrl | None = None

    @field_validator("gateway_key", "control_key", "event_key")
    @classmethod
    def validate_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < 16:
            raise ValueError("gateway/control/event secrets must contain at least 16 characters")
        return value

    @field_validator("extension_key")
    @classmethod
    def validate_extension_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value().strip()) < 16:
            raise ValueError("extension secret must contain at least 16 characters")
        return value

    @field_validator("backoff_seconds")
    @classmethod
    def validate_backoff(cls, value: list[int]) -> list[int]:
        if not value or any(item <= 0 for item in value):
            raise ValueError("backoff_seconds must contain positive values")
        return value

    @field_validator("handoff_allowed_paths")
    @classmethod
    def validate_handoff_paths(cls, value: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(item.strip() for item in value))
        if any(
            not item
            or not item.startswith("/")
            or item.startswith("//")
            or "\\" in item
            or "?" in item
            or "#" in item
            or "://" in item
            for item in normalized
        ):
            raise ValueError("handoff paths must be fixed same-origin paths")
        return normalized

    @model_validator(mode="after")
    def validate_secret_separation(self) -> Settings:
        values = {
            self.gateway_key.get_secret_value(),
            self.control_key.get_secret_value(),
            self.event_key.get_secret_value(),
        }
        if self.extension_key is not None:
            values.add(self.extension_key.get_secret_value())
        expected = 4 if self.extension_key is not None else 3
        if len(values) != expected:
            raise ValueError("configured gateway/control/event/extension secrets must be distinct")
        return self

    @model_validator(mode="after")
    def validate_ticket_ttl_contract(self) -> Settings:
        if self.browser_ticket_ttl_seconds > self.launch_ttl_seconds:
            raise ValueError("browser ticket TTL must not exceed launch TTL")
        return self

    @model_validator(mode="after")
    def validate_controlled_browser_origin(self) -> Settings:
        if not self.environment.startswith("controlled"):
            return self
        if len(self.browser_allowed_origins) != 1 or self.guacamole_browser_origin is None:
            raise ValueError(
                "controlled browser origin settings require exactly one allowed origin "
                "and a Guacamole origin"
            )
        for origin in (self.browser_allowed_origins[0], self.guacamole_browser_origin):
            parsed = urlsplit(str(origin))
            if (
                parsed.scheme != self.browser_transport_mode
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.path not in ("", "/")
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "controlled browser origins must be pathless "
                    f"{self.browser_transport_mode} origins"
                )
            try:
                port = parsed.port
                if port is not None and not 1 <= port <= 65_535:
                    raise ValueError("port is out of range")
            except ValueError as error:
                raise ValueError("controlled browser origin has an invalid port") from error
        if str(self.browser_allowed_origins[0]).rstrip("/") != str(
            self.guacamole_browser_origin
        ).rstrip("/"):
            raise ValueError("controlled browser origin settings must match exactly")
        return self

    @model_validator(mode="after")
    def validate_browser_transport_security(self) -> Settings:
        expected_secure = self.browser_transport_mode == "https"
        if "browser_cookie_secure" not in self.model_fields_set:
            self.browser_cookie_secure = expected_secure
        elif self.browser_cookie_secure != expected_secure:
            raise ValueError("GATEWAY_BROWSER_COOKIE_SECURE must match browser transport mode")
        return self

    @model_validator(mode="after")
    def validate_api_transport(self) -> Settings:
        parsed = urlsplit(str(self.api_base_url))
        if parsed.scheme.lower() == "https":
            return self
        hostname = (parsed.hostname or "").strip().lower()
        is_loopback = hostname == "localhost"
        if not is_loopback:
            try:
                is_loopback = ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                is_loopback = False
        if parsed.scheme.lower() != "http" or not is_loopback:
            raise ValueError("api_base_url must use HTTPS except for loopback development URLs")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
