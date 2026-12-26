from functools import lru_cache
from ipaddress import IPv4Address, IPv6Address
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, Field, SecretStr, StrictBool, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BrowserTransportMode = Literal["http", "https"]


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
    feishu_base_app_token: SecretStr | None = None
    feishu_base_table_id: str | None = None
    feishu_base_view_id: str | None = None
    feishu_base_field_mapping: dict[str, str] = Field(
        default_factory=lambda: {
            "record_id": "record_id",
            "external_hospital_id": "external_hospital_id",
            "name": "name",
            "source_status": "source_status",
            "source_updated_at": "source_updated_at",
        }
    )
    feishu_sync_page_size: int = Field(default=100, ge=1, le=500)
    feishu_sync_timeout_seconds: float = Field(default=8.0, gt=0, le=60)
    feishu_sync_max_retries: int = Field(default=2, ge=0, le=5)
    feishu_sync_interval_seconds: int = Field(default=3600, ge=60, le=86_400)
    feishu_allowed_tenant_keys: list[str] = []
    auth_state_ttl_seconds: int = 600
    auth_session_ttl_seconds: int = 86_400
    auth_cookie_secure: bool = False
    trusted_proxy_ip: IPv4Address | IPv6Address | None = None
    browser_transport_mode: BrowserTransportMode = "http"
    local_password_enabled: bool = True
    # Kept enabled for the existing Fake provider tests; controlled/company
    # deployments set APP_FEISHU_OAUTH_ENABLED=false until real OAuth is ready.
    feishu_oauth_enabled: bool = True
    ldap_enabled: bool = False
    ldap_transport: str = "starttls"
    ldap_host: str = ""
    ldap_port: int = 389
    ldap_base_dn: str = ""
    ldap_directory_id: str = ""
    ldap_netbios_domain: str = ""
    ldap_query_username: str = ""
    ldap_query_password_file: str = ""
    ldap_ca_file: str = ""
    ldap_connect_timeout_seconds: int = 5
    ldap_receive_timeout_seconds: int = 5
    ldap_request_timeout_seconds: int = 20
    ldap_recheck_seconds: int = 300
    ldap_login_max_attempts: int = 5
    ldap_login_lock_seconds: int = 900
    ldap_self_service_enabled: bool = False
    local_password_min_length: int = Field(default=12, ge=12, le=128)
    local_login_max_attempts: int = Field(default=5, ge=1, le=20)
    local_login_lock_seconds: int = Field(default=900, ge=60, le=86_400)
    csrf_enabled: bool = True
    # This is a narrowly scoped, explicitly enabled company-acceptance page.
    # It is not the product frontend and remains unavailable by default.
    p2_003e_acceptance_ui_enabled: bool = False
    # A successful P2-003E readiness run issues a short-lived, database-backed
    # attestation.  The acceptance endpoint refuses to lease after it expires,
    # so a previously passing precheck cannot be reused after fixture, catalog
    # or Proxmox state may have changed.
    p2_003e_acceptance_gate_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    admin_feishu_user_ids: list[str] = []
    workspace_lease_ttl_seconds: int = Field(default=14_400, ge=60, le=86_400)
    workspace_disconnect_grace_seconds: int = Field(default=900, ge=60, le=86_400)
    workspace_expiry_scan_interval_seconds: int = Field(default=5, ge=1, le=3600)
    # FE012-05 owns the actual file-transfer implementation.  Until it is
    # enabled, the release reuse gate may only pass when this explicit
    # disabled state has no configured per-lease directory root.
    file_transfer_enabled: bool = False
    file_transfer_directory_root: str | None = None
    # These are admission thresholds, not caller-supplied measurements.  They
    # may be made stricter for a deployment, but never weaker than the formal
    # 80%/20 GiB safety contract.
    file_transfer_volume_limit_ratio: float = Field(default=0.80, gt=0, le=0.80)
    file_transfer_host_min_free_bytes: int = Field(default=20 * 1024**3, ge=20 * 1024**3)
    # The official guacd image runs with uid/gid 1000.  The API creates the
    # opaque lease directory as root-owned and grants only this group access.
    file_transfer_directory_gid: int = Field(default=1000, ge=0, le=2**31 - 1)
    file_transfer_outbox_retry_seconds: int = Field(default=15, ge=1, le=3600)
    file_transfer_outbox_lease_seconds: int = Field(default=30, ge=5, le=300)
    file_transfer_outbox_max_attempts: int = Field(default=10, ge=1, le=100)
    file_transfer_release_wait_seconds: int = Field(default=30, ge=1, le=300)
    workspace_expiry_scan_batch_size: int = Field(default=100, ge=1, le=1000)
    workspace_release_finalize_batch_size: int = Field(default=100, ge=1, le=1000)
    workspace_renewal_max_seconds: int = Field(default=86_400, ge=60, le=172_800)
    proxmox_api_base_url: AnyHttpUrl | None = None
    # Host-produced non-secret C2 declaration; never the RDP catalog itself.
    registration_source_json: str | None = None
    registration_enabled: bool = False
    # FE-013D is dark unless the host supplies a verified Unix socket.  The
    # API never receives a Docker socket, catalog mount, or root path.
    resource_onboarding_enabled: bool = False
    resource_onboarding_socket_path: str | None = None
    resource_onboarding_rpc_timeout_seconds: float = Field(default=5.0, gt=0, le=5)
    # The company test certificate exception is an explicit typed site policy.
    # StrictBool rejects permissive spellings such as 1/yes while accepting
    # the normal JSON true/false values used by the controlled configuration.
    company_test_rdp_certificate_exception_enabled: StrictBool = False
    proxmox_api_token: SecretStr | None = None
    # The controlled runtime injects the PVE CA bundle as a read-only file.
    # Keep this unset by default so an unconfigured Proxmox provider remains a
    # harmless no-op; a configured provider fails closed when the file is
    # missing or unreadable.
    proxmox_ca_cert_file: str | None = None
    # A single read-only provider call is never allowed to wait longer than
    # ten seconds. The orchestration layer supplies the smaller remaining
    # value when a bounded refresh budget is in effect.
    proxmox_timeout_seconds: float = Field(default=5.0, gt=0, le=10)
    proxmox_refresh_budget_seconds: float = Field(default=20.0, gt=0, le=20)
    proxmox_snapshot_max_age_seconds: int = Field(default=900, ge=1, le=86_400)
    guacamole_event_key: SecretStr | None = None
    # Gateway->API authorize/commit control-plane secret.  It is deliberately
    # distinct from launch and lifecycle-event keys.
    guacamole_control_key: SecretStr | None = None
    # The gateway URL is an exact, fixed launch endpoint.  The provider never
    # accepts a caller-supplied URL or method.
    guacamole_gateway_url: AnyHttpUrl | None = None
    guacamole_gateway_key: SecretStr | None = None
    guacamole_gateway_ca_cert_file: str | None = None
    guacamole_gateway_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    collaboration_enabled: bool = False
    collaboration_file_transfer_enabled: bool = False
    hospital_access_enforced: bool = False
    collaboration_browser_cookie_name: str = "remote_ops_browser_session"
    collaboration_ticket_cookie_name: str = "remote_ops_guacamole_ticket"
    guacamole_launch_ttl_seconds: int = Field(default=300, ge=60, le=3600)
    guacamole_redeem_claim_ttl_seconds: int = Field(default=30, ge=5, le=120)
    guacamole_launch_max_attempts: int = Field(default=3, ge=1, le=5)
    guacamole_revoke_max_attempts: int = Field(default=10, ge=1, le=100)
    guacamole_revoke_retry_seconds: int = Field(default=15, ge=1, le=3600)
    guacamole_revoke_lease_seconds: int = Field(default=30, ge=5, le=300)
    guacamole_disconnect_alert_seconds: int = Field(default=120, ge=30, le=86_400)
    cors_origins: list[AnyHttpUrl] = [
        AnyHttpUrl("http://localhost:5173"),
        AnyHttpUrl("http://127.0.0.1:5173"),
    ]

    @field_validator("trusted_proxy_ip", mode="before")
    @classmethod
    def parse_trusted_proxy_ip(cls, value: object) -> object:
        if isinstance(value, str) and "%" in value:
            raise ValueError("Expected a single proxy address without a zone")
        return None if value == "" else value

    @field_validator("company_test_rdp_certificate_exception_enabled", mode="before")
    @classmethod
    def parse_company_test_certificate_flag(cls, value: object) -> object:
        # Environment variables arrive as text. Accept only the two explicit
        # JSON spellings; permissive values such as 1/yes/on are rejected.
        if isinstance(value, str):
            if value == "true":
                return True
            if value == "false":
                return False
            raise ValueError(
                "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED must be true or false"
            )
        if type(value) is bool:
            return value
        raise ValueError(
            "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED must be true or false"
        )

    @model_validator(mode="after")
    def validate_controlled_browser_origin(self) -> "Settings":
        if not self.environment.startswith("controlled"):
            return self
        if len(self.cors_origins) != 1:
            raise ValueError("controlled APP_CORS_ORIGINS must contain exactly one origin")
        origin = urlsplit(str(self.cors_origins[0]))
        if (
            origin.scheme != self.browser_transport_mode
            or not origin.hostname
            or origin.username
            or origin.password
            or origin.path not in ("", "/")
            or origin.query
            or origin.fragment
        ):
            raise ValueError(
                "controlled APP_CORS_ORIGINS must be a pathless "
                f"{self.browser_transport_mode} origin"
            )
        try:
            port = origin.port
            if port is not None and not 1 <= port <= 65_535:
                raise ValueError("port is out of range")
        except ValueError as error:
            raise ValueError("controlled APP_CORS_ORIGINS has an invalid port") from error
        return self

    @model_validator(mode="after")
    def validate_browser_transport_security(self) -> "Settings":
        expected_secure = self.browser_transport_mode == "https"
        if "auth_cookie_secure" not in self.model_fields_set:
            self.auth_cookie_secure = expected_secure
        elif self.auth_cookie_secure != expected_secure:
            raise ValueError("APP_AUTH_COOKIE_SECURE must match browser transport mode")
        return self

    @model_validator(mode="after")
    def validate_proxmox_api_base_url(self) -> "Settings":
        if self.proxmox_api_base_url is None:
            return self
        parsed = urlsplit(str(self.proxmox_api_base_url))
        if (
            parsed.scheme.lower() != "https"
            or not parsed.netloc
            or parsed.path.rstrip("/") != "/api2/json"
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or "?" in str(self.proxmox_api_base_url)
            or "#" in str(self.proxmox_api_base_url)
        ):
            raise ValueError("APP_PROXMOX_API_BASE_URL must include the /api2/json prefix")
        return self

    @model_validator(mode="after")
    def validate_file_transfer_runtime(self) -> "Settings":
        if self.file_transfer_enabled and not self.file_transfer_directory_root:
            raise ValueError(
                "APP_FILE_TRANSFER_DIRECTORY_ROOT is required when file transfer is enabled"
            )
        return self


class ProxmoxRefreshSettings(BaseSettings):
    """Minimal configuration surface for the disabled-by-default PVE worker.

    This class intentionally does not inherit ``Settings``.  The worker only
    needs the business DB and read-only PVE inputs; loading Feishu, Gateway,
    Guacamole, or file-transfer settings would widen its secret surface.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="APP_",
        extra="ignore",
    )

    database_url: SecretStr
    proxmox_api_base_url: AnyHttpUrl | None = None
    proxmox_api_token: SecretStr | None = None
    proxmox_ca_cert_file: str | None = None
    # The provider keeps its own hard upper bound at ten seconds.  The
    # background worker supplies the smaller per-attempt value below.
    proxmox_timeout_seconds: float = Field(default=8.0, gt=0, le=10)
    proxmox_snapshot_max_age_seconds: int = Field(default=900, ge=900, le=900)
    proxmox_background_refresh_enabled: bool = False
    proxmox_background_refresh_target_seconds: int = Field(default=300, ge=60, le=600)
    proxmox_background_refresh_lead_seconds: int = Field(default=120, ge=30, le=600)
    proxmox_background_refresh_interval_seconds: int = Field(default=15, ge=5, le=60)
    proxmox_background_refresh_batch_size: int = Field(default=10, ge=1, le=10)
    proxmox_background_refresh_round_budget_seconds: int = Field(default=12, ge=4, le=30)
    proxmox_background_refresh_request_timeout_seconds: int = Field(default=8, ge=1, le=10)
    proxmox_background_refresh_concurrency: int = Field(default=1, ge=1, le=1)
    proxmox_background_refresh_min_start_gap_seconds: int = Field(default=1, ge=1, le=5)
    proxmox_background_refresh_claim_lease_seconds: int = Field(default=30, ge=30, le=120)
    proxmox_background_refresh_backoff_base_seconds: int = Field(default=30, ge=5, le=60)
    proxmox_background_refresh_backoff_max_seconds: int = Field(default=300, ge=60, le=300)
    proxmox_background_refresh_success_jitter_seconds: int = Field(default=30, ge=0, le=30)
    proxmox_background_refresh_failure_jitter_ratio: float = Field(default=0.2, ge=0, le=0.2)

    @field_validator("proxmox_api_base_url", mode="before")
    @classmethod
    def empty_provider_url_is_unconfigured(cls, value: object) -> object:
        # Docker health exec does not inherit PID 1's exported environment;
        # the DB-only runtime loader leaves the template's empty URL intact.
        return None if value == "" else value

    @model_validator(mode="after")
    def validate_background_relationships(self) -> "ProxmoxRefreshSettings":
        if self.proxmox_background_refresh_target_seconds > (
            self.proxmox_snapshot_max_age_seconds - self.proxmox_background_refresh_lead_seconds
        ):
            raise ValueError("background target must satisfy target <= TTL-lead")
        if self.proxmox_background_refresh_lead_seconds >= self.proxmox_snapshot_max_age_seconds:
            raise ValueError("background lead must be less than TTL")
        if self.proxmox_background_refresh_round_budget_seconds >= (
            self.proxmox_background_refresh_interval_seconds
        ):
            raise ValueError("round budget must be less than interval")
        if self.proxmox_background_refresh_request_timeout_seconds + 2 > (
            self.proxmox_background_refresh_round_budget_seconds
        ):
            raise ValueError("request timeout plus two seconds must fit the round budget")
        if self.proxmox_background_refresh_claim_lease_seconds < (
            self.proxmox_background_refresh_round_budget_seconds + 7
        ):
            raise ValueError("claim lease must cover round budget plus exit and clock margin")
        if self.proxmox_background_refresh_backoff_base_seconds > (
            self.proxmox_background_refresh_backoff_max_seconds
        ):
            raise ValueError("backoff base must not exceed backoff max")
        return self

    @model_validator(mode="after")
    def validate_proxmox_api_base_url(self) -> "ProxmoxRefreshSettings":
        if self.proxmox_api_base_url is None:
            return self
        parsed = urlsplit(str(self.proxmox_api_base_url))
        if (
            parsed.scheme.lower() != "https"
            or not parsed.netloc
            or parsed.path.rstrip("/") != "/api2/json"
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or "?" in str(self.proxmox_api_base_url)
            or "#" in str(self.proxmox_api_base_url)
        ):
            raise ValueError("APP_PROXMOX_API_BASE_URL must include the /api2/json prefix")
        return self


@lru_cache
def get_settings() -> Settings:
    # Required values are supplied by pydantic-settings from the environment or .env.
    return Settings()


@lru_cache
def get_proxmox_refresh_settings() -> ProxmoxRefreshSettings:
    """Return the isolated configuration used by the PVE refresh worker."""

    return ProxmoxRefreshSettings()
