"""Core DEV-002 domain models.

The module intentionally contains persistence models only. Integrations and API
workflows are implemented by later tasks and must use these constraints rather
than maintaining a second copy of the domain state.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import (
    CHAR,
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.dialects.mysql import DATETIME, TINYINT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.functions import FunctionElement

from app.db.base import Base
from app.db.types import UUIDBinary
from app.onboarding_contract import (
    OnboardingMode as ResourceOnboardingMode,
    OnboardingStage as ResourceOnboardingStage,
    OnboardingStatus as ResourceOnboardingStatus,
)


def utcnow() -> datetime:
    """Return a naive UTC datetime suitable for MySQL DATETIME columns."""

    return datetime.now(timezone.utc).replace(tzinfo=None)


def uuid_column() -> Mapped[uuid.UUID]:
    return mapped_column(UUIDBinary(), primary_key=True, default=uuid.uuid4)


class CurrentTimestamp6(FunctionElement):  # type: ignore[type-arg]
    """Render a portable timestamp default with MySQL microsecond precision."""

    type = DATETIME(fsp=6)
    inherit_cache = True


@compiles(CurrentTimestamp6, "mysql")
def _compile_mysql_current_timestamp6(
    element: CurrentTimestamp6, compiler: object, **kw: object
) -> str:
    del element, compiler, kw
    return "CURRENT_TIMESTAMP(6)"


@compiles(CurrentTimestamp6)
def _compile_default_current_timestamp6(
    element: CurrentTimestamp6, compiler: object, **kw: object
) -> str:
    del element, compiler, kw
    return "CURRENT_TIMESTAMP"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=CurrentTimestamp6(),
    )


def table_args(*constraints: Any, **kwargs: Any) -> tuple[Any, ...]:
    """Apply named constraints and the project-wide MySQL table defaults."""

    return (*constraints, {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", **kwargs})


class UserRole(str, Enum):
    ADMIN = "ADMIN"
    OPERATOR = "OPERATOR"


class UserStatus(str, Enum):
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class UserIdentityProvider(str, Enum):
    LOCAL = "LOCAL"
    FEISHU = "FEISHU"
    LDAP = "LDAP"


class EnvironmentType(str, Enum):
    PRODUCTION = "PRODUCTION"
    TEST = "TEST"
    DISASTER_RECOVERY = "DISASTER_RECOVERY"
    OTHER = "OTHER"


class WorkspacePolicy(str, Enum):
    DEDICATED = "DEDICATED"
    POOL = "POOL"


class RemoteEnvironmentStatus(str, Enum):
    CONFIGURING = "CONFIGURING"
    ENABLED = "ENABLED"
    MAINTENANCE = "MAINTENANCE"
    DISABLED = "DISABLED"


class WorkspaceInstanceStatus(str, Enum):
    PROVISIONING = "PROVISIONING"
    AVAILABLE = "AVAILABLE"
    LEASED = "LEASED"
    IN_USE = "IN_USE"
    DISCONNECTED = "DISCONNECTED"
    RELEASING = "RELEASING"
    MAINTENANCE = "MAINTENANCE"
    OFFLINE = "OFFLINE"
    ERROR = "ERROR"


class WorkspaceReuseStatus(str, Enum):
    """Human-confirmed readiness of a reusable pool member."""

    READY = "READY"
    CLEANUP_REQUIRED = "CLEANUP_REQUIRED"
    BLOCKED = "BLOCKED"


class ProxmoxStatus(str, Enum):
    """The last status observed from the read-only Proxmox API."""

    RUNNING = "RUNNING"
    STOPPED = "STOPPED"
    PAUSED = "PAUSED"
    UNKNOWN = "UNKNOWN"
    ERROR = "ERROR"


class WorkspaceLeaseStatus(str, Enum):
    LEASED = "LEASED"
    # Compatibility alias for DEV-002 callers.  New persistence values are
    # always LEASED; the old ACTIVE spelling was the pre-Phase-2 name.
    ACTIVE = "LEASED"
    IN_USE = "IN_USE"
    DISCONNECTED = "DISCONNECTED"
    RELEASING = "RELEASING"
    RELEASED = "RELEASED"
    EXPIRED = "EXPIRED"
    FORCE_RELEASED = "FORCE_RELEASED"


class TransferDirection(str, Enum):
    """The two protocol directions owned by the RemoteOps extension."""

    UPLOAD = "UPLOAD"
    DOWNLOAD = "DOWNLOAD"


class TransferStatus(str, Enum):
    """Durable transfer state; STARTED is the only active state."""

    STARTED = "STARTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class GuacamoleLaunchIntentStatus(str, Enum):
    PENDING = "PENDING"
    CONNECTED = "CONNECTED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class SyncRunStatus(str, Enum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    FAILED = "FAILED"


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = table_args(
        UniqueConstraint("feishu_user_id", name="uq_users_feishu_user_id"),
        Index("ix_users_status", "status"),
    )

    id = uuid_column()
    # Kept for backwards compatibility with the original OAuth mapping. New
    # provider mappings belong in ``user_identities`` and local users leave
    # this legacy column NULL.
    feishu_user_id: Mapped[str | None] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        SAEnum(UserRole, name="user_role", native_enum=True, create_constraint=True),
        nullable=False,
        default=UserRole.OPERATOR,
    )
    status: Mapped[UserStatus] = mapped_column(
        SAEnum(UserStatus, name="user_status", native_enum=True, create_constraint=True),
        nullable=False,
        default=UserStatus.ACTIVE,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))

    leases: Mapped[list[WorkspaceLease]] = relationship(back_populates="user")
    audit_logs: Mapped[list[AuditLog]] = relationship(back_populates="actor_user")
    auth_sessions: Mapped[list[AuthSession]] = relationship(back_populates="user")
    identities: Mapped[list[UserIdentity]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    local_credentials: Mapped[LocalCredential | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    onboarding_operations: Mapped[list[ResourceOnboardingOperation]] = relationship(
        back_populates="actor_user"
    )


class UserIdentity(TimestampMixin, Base):
    """A provider-specific identity attached explicitly to a platform user."""

    __tablename__ = "user_identities"
    __table_args__ = table_args(
        UniqueConstraint("provider", "external_id", name="uq_user_identities_provider_external"),
        UniqueConstraint("user_id", "provider", name="uq_user_identities_user_provider"),
        Index("ix_user_identities_user_id", "user_id"),
    )

    id = uuid_column()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_user_identities_user", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[UserIdentityProvider] = mapped_column(
        SAEnum(
            UserIdentityProvider,
            name="user_identity_provider",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
    )
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)

    user: Mapped[User] = relationship(back_populates="identities")


class LdapIdentityState(TimestampMixin, Base):
    """Platform admission and durable limits for one approved directory subject."""

    __tablename__ = "ldap_identity_states"
    __table_args__ = table_args(
        UniqueConstraint("directory_id", "object_guid", name="uq_ldap_identity_subject"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    directory_id: Mapped[str] = mapped_column(String(36), nullable=False)
    object_guid: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    self_enrolled_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), nullable=True)
    login_name: Mapped[str] = mapped_column(String(320), nullable=False)
    failed_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    locked_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))


class LdapSourceLimit(Base):
    __tablename__ = "ldap_source_limits"
    __table_args__ = table_args()
    source_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AuthAdminGuard(Base):
    """All administrator reductions serialize on this one database row."""

    __tablename__ = "auth_admin_guard"
    __table_args__ = table_args()
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class LocalCredential(TimestampMixin, Base):
    """Password material and lockout state for a local platform user."""

    __tablename__ = "local_credentials"
    __table_args__ = table_args(
        UniqueConstraint("username", name="uq_local_credentials_username"),
        Index("ix_local_credentials_locked_until", "locked_until"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_local_credentials_user", ondelete="CASCADE"),
        primary_key=True,
    )
    username: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    password_must_change: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    failed_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    locked_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    last_password_changed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))

    user: Mapped[User] = relationship(back_populates="local_credentials")


class Hospital(TimestampMixin, Base):
    __tablename__ = "hospitals"
    __table_args__ = table_args(
        UniqueConstraint("external_hospital_id", name="uq_hospitals_external_hospital_id"),
        UniqueConstraint("feishu_record_id", name="uq_hospitals_feishu_record_id"),
        Index("ix_hospitals_enabled", "enabled"),
        Index("ix_hospitals_source_status", "source_status"),
    )

    id = uuid_column()
    external_hospital_id: Mapped[str] = mapped_column(String(128), nullable=False)
    feishu_record_id: Mapped[str | None] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    region: Mapped[str | None] = mapped_column(String(128))
    source_status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    source_updated_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    last_synced_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))

    remote_environments: Mapped[list[RemoteEnvironment]] = relationship(back_populates="hospital")


class AccessGroup(TimestampMixin, Base):
    """An administrator-managed group of platform users."""

    __tablename__ = "access_groups"
    __table_args__ = table_args(
        UniqueConstraint("name_key", name="uq_access_groups_name_key"),
    )

    id = uuid_column()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    name_key: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )


class AccessGroupMember(Base):
    __tablename__ = "access_group_memberships"
    __table_args__ = table_args(
        Index("ix_access_group_memberships_user_group", "user_id", "group_id"),
    )

    group_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "access_groups.id", name="fk_access_group_memberships_group", ondelete="RESTRICT"
        ),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_access_group_memberships_user", ondelete="RESTRICT"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )


class HospitalGrantRule(Base):
    """Administrator-facing identity of a set of hospital grants with one principal and window."""

    __tablename__ = "hospital_grant_rules"
    __table_args__ = table_args(
        CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) "
            "OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_hospital_grant_rules_principal",
        ),
        CheckConstraint(
            "starts_at IS NULL OR expires_at IS NULL OR starts_at < expires_at",
            name="ck_hospital_grant_rules_window",
        ),
        Index("ix_hospital_grant_rules_user", "user_id"),
        Index("ix_hospital_grant_rules_group", "group_id"),
    )

    id = uuid_column()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", name="fk_hospital_grant_rules_user")
    )
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("access_groups.id", name="fk_hospital_grant_rules_group")
    )
    starts_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )


class HospitalAccessGrant(Base):
    """An explicit hospital grant for exactly one user or one access group."""

    __tablename__ = "hospital_access_grants"
    __table_args__ = table_args(
        CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) "
            "OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_hospital_access_grants_principal",
        ),
        CheckConstraint(
            "starts_at IS NULL OR expires_at IS NULL OR starts_at < expires_at",
            name="ck_hospital_access_grants_window",
        ),
        UniqueConstraint(
            "user_id", "hospital_id", name="uq_hospital_access_grants_user_hospital"
        ),
        UniqueConstraint(
            "group_id", "hospital_id", name="uq_hospital_access_grants_group_hospital"
        ),
        Index("ix_hospital_access_grants_hospital", "hospital_id"),
        Index("ix_hospital_access_grants_rule", "rule_id"),
    )

    id = uuid_column()
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("hospital_grant_rules.id", name="fk_hospital_access_grants_rule"),
    )
    hospital_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("hospitals.id", name="fk_hospital_access_grants_hospital", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        # MySQL uses a restrictive default and disallows explicit referential
        # actions on columns used by a CHECK constraint.
        ForeignKey("users.id", name="fk_hospital_access_grants_user"),
    )
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("access_groups.id", name="fk_hospital_access_grants_group"),
    )
    starts_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )


class FeishuSyncSchedule(Base):
    __tablename__ = "feishu_sync_schedule"
    __table_args__ = table_args()

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    interval_seconds: Mapped[int | None] = mapped_column(Integer)
    worker_default_seconds: Mapped[int | None] = mapped_column(Integer)
    next_run_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    pending_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    pending_requested_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    pending_actor_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    last_run_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())


class SyncRun(Base):
    __tablename__ = "sync_runs"
    __table_args__ = table_args(
        Index("ix_sync_runs_provider_started_at", "provider", "started_at"),
        Index("ix_sync_runs_status", "status"),
    )

    id = uuid_column()
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    status: Mapped[SyncRunStatus] = mapped_column(
        SAEnum(SyncRunStatus, name="sync_run_status", native_enum=True, create_constraint=True),
        nullable=False,
        default=SyncRunStatus.RUNNING,
    )
    started_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    records_read: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    records_created: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    records_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    records_deactivated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    records_failed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_page_token: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(64))
    errors: Mapped[list[SyncError]] = relationship(
        back_populates="sync_run", cascade="all, delete-orphan"
    )


class SyncError(Base):
    __tablename__ = "sync_errors"
    __table_args__ = table_args(
        Index("ix_sync_errors_sync_run_id", "sync_run_id"),
        Index("ix_sync_errors_created_at", "created_at"),
    )

    id = uuid_column()
    sync_run_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("sync_runs.id", name="fk_sync_errors_sync_run", ondelete="CASCADE"),
        nullable=False,
    )
    feishu_record_id: Mapped[str | None] = mapped_column(String(128))
    external_hospital_id: Mapped[str | None] = mapped_column(String(128))
    field_name: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )

    sync_run: Mapped[SyncRun] = relationship(back_populates="errors")


class WorkspacePool(TimestampMixin, Base):
    __tablename__ = "workspace_pools"
    __table_args__ = table_args(
        UniqueConstraint("name", name="uq_workspace_pools_name"),
        Index("ix_workspace_pools_enabled", "enabled"),
        Index("ix_workspace_pools_compatibility_key", "compatibility_key"),
    )

    id = uuid_column()
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    pool_type: Mapped[str] = mapped_column(String(32), nullable=False, default="SHARED")
    compatibility_key: Mapped[str | None] = mapped_column(String(255))
    # New pools are deliberately dark until an administrator verifies at least
    # one reusable member. Existing rows keep their stored value during the
    # additive migration.
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    remote_environments: Mapped[list[RemoteEnvironment]] = relationship(
        back_populates="workspace_pool"
    )
    instances: Mapped[list[WorkspaceInstance]] = relationship(back_populates="pool")


class RemoteEnvironment(TimestampMixin, Base):
    __tablename__ = "remote_environments"
    __table_args__ = table_args(
        UniqueConstraint("hospital_id", "name", name="uq_remote_environments_hospital_name"),
        CheckConstraint(
            "(workspace_policy = 'POOL' AND workspace_pool_id IS NOT NULL) OR "
            "(workspace_policy = 'DEDICATED' AND workspace_pool_id IS NULL)",
            name="ck_remote_environments_policy_pool",
        ),
        Index("ix_remote_environments_hospital_id", "hospital_id"),
        Index("ix_remote_environments_workspace_pool_id", "workspace_pool_id"),
        Index("ix_remote_environments_status", "status"),
    )

    id = uuid_column()
    hospital_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("hospitals.id", name="fk_remote_environments_hospital", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    environment_type: Mapped[EnvironmentType] = mapped_column(
        SAEnum(EnvironmentType, name="environment_type", native_enum=True, create_constraint=True),
        nullable=False,
    )
    vpn_vendor: Mapped[str | None] = mapped_column(String(128))
    vpn_entry: Mapped[str | None] = mapped_column(String(512))
    vpn_auth_type: Mapped[str | None] = mapped_column(String(128))
    bastion_url: Mapped[str | None] = mapped_column(String(2048))
    # Deliberately separate from the two legacy write-only fields above.
    access_vpn_entry: Mapped[str | None] = mapped_column(String(512))
    bastion_name: Mapped[str | None] = mapped_column(String(128))
    access_bastion_url: Mapped[str | None] = mapped_column(String(2048))
    workspace_policy: Mapped[WorkspacePolicy] = mapped_column(
        SAEnum(WorkspacePolicy, name="workspace_policy", native_enum=True, create_constraint=True),
        nullable=False,
    )
    workspace_pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_pools.id", name="fk_remote_environments_workspace_pool", ondelete="RESTRICT"
        ),
    )
    asset_list_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    status: Mapped[RemoteEnvironmentStatus] = mapped_column(
        SAEnum(
            RemoteEnvironmentStatus,
            name="remote_environment_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=RemoteEnvironmentStatus.CONFIGURING,
    )
    instructions: Mapped[str | None] = mapped_column(Text)
    # File-transfer policy is intentionally independent per direction.  The
    # additive migration writes both flags off for existing environments;
    # application defaults only apply to newly created environments.
    file_upload_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    file_download_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    hospital: Mapped[Hospital] = relationship(back_populates="remote_environments")
    workspace_pool: Mapped[WorkspacePool | None] = relationship(
        back_populates="remote_environments"
    )
    dedicated_instances: Mapped[list[WorkspaceInstance]] = relationship(
        back_populates="dedicated_environment"
    )
    leases: Mapped[list[WorkspaceLease]] = relationship(back_populates="remote_environment")


class RemoteEnvironmentAsset(Base):
    __tablename__ = "remote_environment_assets"
    __table_args__ = table_args(
        Index("ix_remote_environment_assets_instance", "workspace_instance_id"),
    )

    remote_environment_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "remote_environments.id", name="fk_remote_environment_assets_env", ondelete="RESTRICT"
        ),
        primary_key=True,
    )
    workspace_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_instances.id",
            name="fk_remote_environment_assets_instance",
            ondelete="RESTRICT",
        ),
        primary_key=True,
    )


class WorkspaceInstance(TimestampMixin, Base):
    __tablename__ = "workspace_instances"
    __table_args__ = table_args(
        UniqueConstraint("proxmox_node", "proxmox_vm_id", name="uq_workspace_instances_proxmox_vm"),
        UniqueConstraint(
            "guacamole_connection_id", name="uq_workspace_instances_guacamole_connection"
        ),
        CheckConstraint(
            "(pool_id IS NULL AND dedicated_environment_id IS NOT NULL) OR "
            "(pool_id IS NOT NULL AND dedicated_environment_id IS NULL)",
            name="ck_workspace_instances_assignment_xor",
        ),
        CheckConstraint(
            "proxmox_refresh_failure_count >= 0",
            name="ck_workspace_instances_refresh_failure_count",
        ),
        CheckConstraint(
            "observation_result IS NULL OR observation_result IN ('SUCCESS', 'FAILURE')",
            name="ck_workspace_instances_observation_result",
        ),
        Index("ix_workspace_instances_pool_id", "pool_id"),
        Index("ix_workspace_instances_dedicated_environment_id", "dedicated_environment_id"),
        Index("ix_workspace_instances_status", "status"),
        Index("ix_workspace_instances_proxmox_status", "proxmox_status"),
        Index("ix_workspace_instances_refresh_scan", "status", "reuse_status", "id"),
        Index(
            "ix_workspace_instances_refresh_due",
            "proxmox_refresh_next_attempt_at",
            "id",
        ),
    )

    id = uuid_column()
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("workspace_pools.id", name="fk_workspace_instances_pool", ondelete="RESTRICT"),
    )
    dedicated_environment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "remote_environments.id",
            name="fk_workspace_instances_dedicated_environment",
            ondelete="RESTRICT",
        ),
    )
    proxmox_node: Mapped[str] = mapped_column(String(128), nullable=False)
    proxmox_vm_id: Mapped[int] = mapped_column(Integer, nullable=False)
    vm_name: Mapped[str] = mapped_column(String(255), nullable=False)
    compatibility_key: Mapped[str | None] = mapped_column(String(255))
    vm_ip: Mapped[str | None] = mapped_column(String(45))
    guacamole_connection_id: Mapped[str | None] = mapped_column(String(255))
    registration_source_marker: Mapped[str | None] = mapped_column(String(36), nullable=True)
    vm_power_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    vm_power_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    collaboration_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    status: Mapped[WorkspaceInstanceStatus] = mapped_column(
        SAEnum(
            WorkspaceInstanceStatus,
            name="workspace_instance_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=WorkspaceInstanceStatus.PROVISIONING,
    )
    reuse_status: Mapped[WorkspaceReuseStatus] = mapped_column(
        SAEnum(
            WorkspaceReuseStatus,
            name="workspace_reuse_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=WorkspaceReuseStatus.READY,
        server_default="READY",
    )
    reuse_verified_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    reuse_verified_by: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", name="fk_workspace_instances_reuse_verified_by")
    )
    reuse_verification_key_hash: Mapped[str | None] = mapped_column(String(64))
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    # These fields are an external observation cache.  They are deliberately
    # separate from ``status``, which remains owned by the lease state machine.
    proxmox_status: Mapped[ProxmoxStatus | None] = mapped_column(
        SAEnum(
            ProxmoxStatus,
            name="proxmox_status",
            native_enum=True,
            create_constraint=True,
        )
    )
    proxmox_status_reason: Mapped[str | None] = mapped_column(String(128))
    proxmox_observed_name: Mapped[str | None] = mapped_column(String(255))
    proxmox_uptime_seconds: Mapped[int | None] = mapped_column(Integer)
    proxmox_cpu_usage: Mapped[float | None] = mapped_column()
    proxmox_memory_used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    proxmox_memory_max_bytes: Mapped[int | None] = mapped_column(BigInteger)
    proxmox_last_synced_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    proxmox_last_error_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    proxmox_last_error_code: Mapped[str | None] = mapped_column(String(64))
    observation_generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    observation_applied_generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    observation_binding_revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    observation_settled_generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    observation_started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    observation_received_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    observation_deadline_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    observation_binding_hash: Mapped[str | None] = mapped_column(CHAR(64))
    proxmox_refresh_claim_hash: Mapped[str | None] = mapped_column(CHAR(64))
    proxmox_refresh_claim_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    proxmox_refresh_next_attempt_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    proxmox_refresh_failure_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    observation_result: Mapped[str | None] = mapped_column(String(16))

    pool: Mapped[WorkspacePool | None] = relationship(back_populates="instances")
    dedicated_environment: Mapped[RemoteEnvironment | None] = relationship(
        back_populates="dedicated_instances"
    )
    leases: Mapped[list[WorkspaceLease]] = relationship(back_populates="workspace_instance")
    lease_slot: Mapped[WorkspaceLeaseSlot | None] = relationship(
        back_populates="workspace_instance", uselist=False
    )


class ResourceOnboardingOperation(TimestampMixin, Base):
    """Secret-free durable state for one administrator onboarding attempt.

    The host worker owns the short-lived credential material.  This row keeps
    only the immutable actor/target selection, lifecycle state and the final
    instance identity needed to resume or inspect a bounded operation.
    ``active_reservation`` is true only while the operation is non-terminal;
    its target and instance unique constraints serialize competing jobs.
    """

    __tablename__ = "resource_onboarding_operations"
    __table_args__ = table_args(
        UniqueConstraint(
            "actor_user_id",
            "operation_key",
            name="uq_resource_onboarding_operations_actor_key",
        ),
        UniqueConstraint(
            "proxmox_node",
            "proxmox_vm_id",
            "active_reservation",
            name="uq_resource_onboarding_operations_vm_active_reservation",
        ),
        UniqueConstraint(
            "instance_id",
            "active_reservation",
            name="uq_resource_onboarding_operations_instance_active_reservation",
        ),
        Index(
            "ix_resource_onboarding_operations_target",
            "proxmox_node",
            "proxmox_vm_id",
            "status",
        ),
        Index("ix_resource_onboarding_operations_status_created", "status", "created_at"),
        Index("ix_resource_onboarding_operations_result_instance", "result_instance_id"),
        Index("ix_resource_onboarding_operations_instance", "instance_id", "status"),
    )

    id = uuid_column()
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_resource_onboarding_operations_actor", ondelete="RESTRICT"),
        nullable=False,
    )
    operation_key: Mapped[str] = mapped_column(String(36), nullable=False)
    mode: Mapped[ResourceOnboardingMode] = mapped_column(
        SAEnum(
            ResourceOnboardingMode,
            name="resource_onboarding_mode",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
    )
    proxmox_node: Mapped[str] = mapped_column(String(128), nullable=False)
    proxmox_vm_id: Mapped[int] = mapped_column(Integer, nullable=False)
    pve_selection_marker: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    source_version_marker: Mapped[str | None] = mapped_column(CHAR(36))
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("workspace_pools.id", name="fk_resource_onboarding_operations_pool", ondelete="RESTRICT"),
    )
    dedicated_environment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "remote_environments.id",
            name="fk_resource_onboarding_operations_dedicated_environment",
            ondelete="RESTRICT",
        ),
    )
    compatibility_key: Mapped[str | None] = mapped_column(String(255))
    instance_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_instances.id",
            name="fk_resource_onboarding_operations_instance",
            ondelete="RESTRICT",
        ),
    )
    active_reservation: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=True, server_default="1"
    )
    connection_id: Mapped[str | None] = mapped_column(String(255))
    result_instance_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_instances.id",
            name="fk_resource_onboarding_operations_result_instance",
            ondelete="RESTRICT",
        ),
    )
    metadata_fingerprint: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    vm_power_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    retry_of: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "resource_onboarding_operations.id",
            name="fk_resource_onboarding_operations_retry_of",
            ondelete="RESTRICT",
        ),
    )
    status: Mapped[ResourceOnboardingStatus] = mapped_column(
        SAEnum(
            ResourceOnboardingStatus,
            name="resource_onboarding_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=ResourceOnboardingStatus.AWAITING_INPUT,
        server_default=ResourceOnboardingStatus.AWAITING_INPUT.value,
    )
    stage: Mapped[ResourceOnboardingStage] = mapped_column(
        SAEnum(
            ResourceOnboardingStage,
            name="resource_onboarding_stage",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=ResourceOnboardingStage.AWAITING_INPUT,
        server_default=ResourceOnboardingStage.AWAITING_INPUT.value,
    )
    reason_code: Mapped[str] = mapped_column(
        String(64), nullable=False, default="NONE", server_default="NONE"
    )
    last_host_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    credentials_received: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )

    actor_user: Mapped[User] = relationship(back_populates="onboarding_operations")


class GuacamoleMaintenanceFence(Base):
    """Durable singleton fence for all new Guacamole activity."""

    __tablename__ = "guacamole_maintenance_fence"
    __table_args__ = table_args(
        CheckConstraint("generation >= 0", name="ck_guacamole_maintenance_fence_generation"),
        CheckConstraint(
            "phase IN ('IDLE', 'APPLYING', 'REGISTERING', 'ENDING_MAINTENANCE')",
            name="ck_guacamole_maintenance_fence_phase",
        ),
    )

    scope: Mapped[str] = mapped_column(String(32), primary_key=True, default="GLOBAL")
    holder_operation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "resource_onboarding_operations.id",
            name="fk_guacamole_maintenance_fence_holder",
            ondelete="RESTRICT",
        ),
    )
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    phase: Mapped[str] = mapped_column(
        String(32), nullable=False, default="IDLE", server_default="IDLE"
    )
    acquired_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    released_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))


class ProxmoxRefreshControl(Base):
    """The single durable coordination row shared by refresh workers."""

    __tablename__ = "proxmox_refresh_control"
    __table_args__ = table_args(
        CheckConstraint("id = 1", name="ck_proxmox_refresh_control_singleton"),
        CheckConstraint(
            "consecutive_failures >= 0",
            name="ck_proxmox_refresh_control_consecutive_failures",
        ),
    )

    id: Mapped[int] = mapped_column(
        Integer().with_variant(TINYINT(), "mysql"),
        primary_key=True,
        default=1,
        server_default="1",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    owner_hash: Mapped[str | None] = mapped_column(CHAR(64))
    claim_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    circuit_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    cursor_instance_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    time_block: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    pending_instance_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    pending_generation: Mapped[int | None] = mapped_column(BigInteger)
    pending_owner_hash: Mapped[str | None] = mapped_column(CHAR(64))
    pending_binding_revision: Mapped[int | None] = mapped_column(BigInteger)
    pending_binding_hash: Mapped[str | None] = mapped_column(CHAR(64))
    pending_deadline: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))

    runtime_reported_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    runtime_capability_enabled: Mapped[bool | None] = mapped_column(Boolean)
    runtime_report_version: Mapped[int | None] = mapped_column(Integer)
    runtime_report: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class WorkspaceLease(TimestampMixin, Base):
    __tablename__ = "workspace_leases"
    __table_args__ = table_args(
        CheckConstraint("expected_end_at >= started_at", name="ck_workspace_leases_expected_end"),
        CheckConstraint(
            "released_at IS NULL OR released_at >= started_at",
            name="ck_workspace_leases_released_at",
        ),
        Index("ix_workspace_leases_workspace_instance_status", "workspace_instance_id", "status"),
        Index("ix_workspace_leases_user_status", "user_id", "status"),
        Index("ix_workspace_leases_remote_environment_id", "remote_environment_id"),
        Index("ix_workspace_leases_expected_end_at", "expected_end_at"),
    )

    id = uuid_column()
    workspace_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_instances.id",
            name="fk_workspace_leases_workspace_instance",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    remote_environment_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "remote_environments.id",
            name="fk_workspace_leases_remote_environment",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_workspace_leases_user", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[WorkspaceLeaseStatus] = mapped_column(
        SAEnum(
            WorkspaceLeaseStatus,
            name="workspace_lease_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=WorkspaceLeaseStatus.ACTIVE,
    )
    reason: Mapped[str | None] = mapped_column(String(500))
    ticket_no: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False, default=utcnow)
    expected_end_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    last_activity_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    released_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    release_reason: Mapped[str | None] = mapped_column(String(500))
    # Allocation-time display identity. Existing leases may predate this record.
    allocated_proxmox_vm_id: Mapped[int | None] = mapped_column(Integer)
    allocated_vm_name: Mapped[str | None] = mapped_column(String(255))
    # A user disconnect is a durable control request, not a lease state.  The
    # timestamp remains visible until a later connect starts a new tunnel so a
    # refreshed browser can render "断开中" without relying on a Window handle.
    disconnect_requested_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    disconnect_request_key_hash: Mapped[str | None] = mapped_column(String(64))
    force_release_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # Monotonic fence for the currently active release transition.  Older
    # leases may remain NULL until their next release; this keeps the
    # migration additive while allowing the completion gate to distinguish
    # current revokes from historical housekeeping.
    release_generation: Mapped[int | None] = mapped_column(Integer)
    # Last administrator retry key for the active release generation.  The
    # key is a digest only; raw idempotency values never enter persistence.
    release_retry_key_hash: Mapped[str | None] = mapped_column(String(64))
    # Snapshot of the lease-to-resource identity at release start.  A release
    # may only return a member to the allocator when this identity is still
    # unchanged; otherwise the member remains fail-closed for review.
    release_binding_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # Immutable file-transfer snapshot.  The directory name is opaque and is
    # resolved by the controlled service only; it is never a host path.
    file_upload_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    file_download_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    transfer_directory_name: Mapped[str | None] = mapped_column(String(64))

    workspace_instance: Mapped[WorkspaceInstance] = relationship(back_populates="leases")
    remote_environment: Mapped[RemoteEnvironment] = relationship(back_populates="leases")
    user: Mapped[User] = relationship(back_populates="leases")
    lease_slot: Mapped[WorkspaceLeaseSlot | None] = relationship(
        back_populates="lease", uselist=False
    )
    remote_sessions: Mapped[list[RemoteSession]] = relationship(back_populates="lease")
    guacamole_launch_intents: Mapped[list[GuacamoleLaunchIntent]] = relationship(
        back_populates="lease"
    )
    renewal_records: Mapped[list[WorkspaceLeaseRenewal]] = relationship(back_populates="lease")
    transfer_records: Mapped[list[FileTransferRecord]] = relationship(
        back_populates="lease", cascade="all, delete-orphan"
    )


class WorkspaceDurationPolicy(Base):
    __tablename__ = "workspace_duration_policy"
    __table_args__ = table_args()

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    options_minutes: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    default_request_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    default_renew_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    max_minutes: Mapped[int] = mapped_column(Integer, nullable=False)


class FileTransferSetting(Base):
    """Persistent singleton for the formal global transfer kill switch."""

    __tablename__ = "file_transfer_settings"
    __table_args__ = table_args()

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    kill_switch_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # A durable fence for extension status polling.  It is incremented for
    # every explicit administrator write, including an idempotent write of
    # the same value, so an old response can never reopen transfers.
    state_version: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", name="fk_file_transfer_settings_updated_by")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=CurrentTimestamp6(),
    )


class FileTransferRecord(Base):
    """One protocol-observed file transfer, with exactly one terminal state."""

    __tablename__ = "file_transfer_records"
    __table_args__ = table_args(
        UniqueConstraint("transfer_id", name="uq_file_transfer_records_transfer_id"),
        CheckConstraint("byte_count >= 0", name="ck_file_transfer_records_byte_count"),
        Index("ix_file_transfer_records_lease_direction_status", "lease_id", "direction", "status"),
        Index("ix_file_transfer_records_started_at", "started_at"),
    )

    id = uuid_column()
    transfer_id: Mapped[str] = mapped_column(String(255), nullable=False)
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id",
            name="fk_file_transfer_records_lease",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    operator_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_file_transfer_records_operator", ondelete="RESTRICT"),
        nullable=False,
    )
    direction: Mapped[TransferDirection] = mapped_column(
        SAEnum(
            TransferDirection,
            name="file_transfer_direction",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
    )
    status: Mapped[TransferStatus] = mapped_column(
        SAEnum(
            TransferStatus,
            name="file_transfer_status",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
        default=TransferStatus.STARTED,
    )
    extension: Mapped[str] = mapped_column(String(128), nullable=False)
    file_name_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))

    lease: Mapped[WorkspaceLease] = relationship(back_populates="transfer_records")
    outbox_events: Mapped[list[FileTransferOutbox]] = relationship(
        back_populates="transfer", cascade="all, delete-orphan"
    )


class FileTransferOutbox(Base):
    """Reliable delivery record for transfer terminal events."""

    __tablename__ = "file_transfer_outbox"
    __table_args__ = table_args(
        UniqueConstraint("transfer_id", "event_kind", name="uq_file_transfer_outbox_event"),
        CheckConstraint(
            "event_kind IN ('START', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_file_transfer_outbox_event_kind",
        ),
        CheckConstraint(
            "status IN ('READY', 'IN_FLIGHT', 'DELIVERED', 'RETRYABLE', 'DEAD_LETTER')",
            name="ck_file_transfer_outbox_status",
        ),
        Index("ix_file_transfer_outbox_status_next", "status", "next_attempt_at"),
    )

    id = uuid_column()
    transfer_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "file_transfer_records.id",
            name="fk_file_transfer_outbox_transfer",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    event_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="READY")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))

    transfer: Mapped[FileTransferRecord] = relationship(back_populates="outbox_events")


class WorkspaceLeaseSlot(Base):
    __tablename__ = "workspace_lease_slots"
    __table_args__ = table_args(
        UniqueConstraint("lease_id", name="uq_workspace_lease_slots_lease_id"),
        Index("ix_workspace_lease_slots_lease_id", "lease_id"),
    )

    workspace_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_instances.id",
            name="fk_workspace_lease_slots_workspace_instance",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id", name="fk_workspace_lease_slots_lease", ondelete="CASCADE"
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )

    workspace_instance: Mapped[WorkspaceInstance] = relationship(back_populates="lease_slot")
    lease: Mapped[WorkspaceLease] = relationship(back_populates="lease_slot")


class WorkspaceLeaseRenewal(Base):
    """Persisted idempotency records for lease renewal requests."""

    __tablename__ = "workspace_lease_renewals"
    __table_args__ = table_args(
        UniqueConstraint(
            "lease_id", "idempotency_key_hash", name="uq_workspace_lease_renewals_key"
        ),
        Index("ix_workspace_lease_renewals_lease_id", "lease_id"),
        Index("ix_workspace_lease_renewals_created_at", "created_at"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id", name="fk_workspace_lease_renewals_lease", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_duration_minutes: Mapped[int | None] = mapped_column(Integer)
    requested_end_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    result_expected_end_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    result_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )

    lease: Mapped[WorkspaceLease] = relationship(back_populates="renewal_records")


class WorkspaceLeaseReleaseRetry(Base):
    """Durable idempotency outcomes for administrator release recovery."""

    __tablename__ = "workspace_lease_release_retries"
    __table_args__ = table_args(
        UniqueConstraint(
            "lease_id", "idempotency_key_hash", name="uq_workspace_lease_release_retry_key"
        ),
        Index("ix_workspace_lease_release_retries_lease_id", "lease_id"),
        Index("ix_workspace_lease_release_retries_created_at", "created_at"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        nullable=False,
    )
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    release_generation: Mapped[int | None] = mapped_column(Integer)
    rearmed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )


class WorkspaceLeaseAcquisition(Base):
    """Persisted first outcomes for idempotent lease-acquisition requests."""

    __tablename__ = "workspace_lease_acquisitions"
    __table_args__ = table_args(
        UniqueConstraint(
            "user_id", "idempotency_key_hash", name="uq_workspace_lease_acquisitions_key"
        ),
        Index("ix_workspace_lease_acquisitions_user_id", "user_id"),
        Index("ix_workspace_lease_acquisitions_lease_id", "lease_id"),
        Index("ix_workspace_lease_acquisitions_created_at", "created_at"),
    )

    id = uuid_column()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_workspace_lease_acquisitions_user", ondelete="RESTRICT"),
        nullable=False,
    )
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    lease_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id", name="fk_workspace_lease_acquisitions_lease", ondelete="RESTRICT"
        ),
    )
    result_error_code: Mapped[str | None] = mapped_column(String(64))
    result_status_code: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )


class GuacamoleLaunchIntent(TimestampMixin, Base):
    """Persistent idempotency/compensation record for a pending launch."""

    __tablename__ = "guacamole_launch_intents"
    __table_args__ = table_args(
        UniqueConstraint(
            "lease_id", "idempotency_key_hash", name="uq_guacamole_launch_intents_key"
        ),
        UniqueConstraint("launch_reference", name="uq_guacamole_launch_intents_reference"),
        Index("ix_guacamole_launch_intents_lease_status", "lease_id", "status"),
        Index("ix_guacamole_launch_intents_expires_at", "expires_at"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id",
            name="fk_guacamole_launch_intents_lease",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    connection_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # Present only for controlled acceptance launches.  The digest contains no
    # credential material; the Gateway binds it to the launch and the
    # Guacamole extension proves that its currently loaded company-only
    # catalog has the same digest before returning a connection.
    catalog_digest: Mapped[str | None] = mapped_column(String(64))
    collaboration_tracking: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[GuacamoleLaunchIntentStatus] = mapped_column(
        SAEnum(
            GuacamoleLaunchIntentStatus,
            name="guacamole_launch_intent_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=GuacamoleLaunchIntentStatus.PENDING,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(64))

    lease: Mapped[WorkspaceLease] = relationship(back_populates="guacamole_launch_intents")


class GuacamoleLaunchClaim(Base):
    """One-time Gateway control claim issued by the API."""

    __tablename__ = "guacamole_launch_claims"
    __table_args__ = table_args(
        UniqueConstraint(
            "launch_reference",
            "redeem_attempt_id",
            "operation",
            name="uq_guacamole_launch_claim_attempt",
        ),
        Index("ix_guacamole_launch_claims_launch_status", "launch_reference", "state"),
        Index("ix_guacamole_launch_claims_expires_at", "claim_expires_at"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id", name="fk_guacamole_launch_claims_lease", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    redeem_attempt_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    operation: Mapped[str] = mapped_column(String(20), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="AUTHORIZED")
    claim_expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    browser_session_digest: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )


class GuacamoleRevokeOutbox(Base):
    """Durable post-commit revoke command for the Gateway.

    Lease terminal transitions write this row in the same MySQL transaction as
    claim/intent cancellation.  A separate delivery worker may retry the
    fixed Gateway revoke endpoint without re-running the lease transition.
    """

    __tablename__ = "guacamole_revoke_outbox"
    __table_args__ = table_args(
        UniqueConstraint(
            "lease_id", "launch_reference", name="uq_guacamole_revoke_outbox_reference"
        ),
        Index("ix_guacamole_revoke_outbox_status_next", "status", "next_attempt_at"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id", name="fk_guacamole_revoke_outbox_lease", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="READY")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    # A revoke is counted by a release only when it belongs to that release's
    # durable fence.  Existing rows default to historical housekeeping.
    required_for_release: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    release_generation: Mapped[int | None] = mapped_column(Integer)
    rearm_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class P2_003EReadinessGate(Base):
    """Short-lived server-side witness for the controlled P2-003E fixture.

    The sole ``purpose`` primary key prevents multiple concurrent acceptance
    fixtures.  The row contains only object identifiers and content digests;
    it never stores a catalog value, credential, ticket, target address, or
    fixture contents.
    """

    __tablename__ = "p2_003e_readiness_gates"

    purpose: Mapped[str] = mapped_column(String(64), primary_key=True)
    remote_environment_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "remote_environments.id",
            name="fk_p2_003e_readiness_gates_remote_environment",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    workspace_instance_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_instances.id",
            name="fk_p2_003e_readiness_gates_workspace_instance",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    operator_user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_p2_003e_readiness_gates_operator", ondelete="RESTRICT"),
        nullable=False,
    )
    guacamole_connection_id: Mapped[str] = mapped_column(String(255), nullable=False)
    proxmox_node: Mapped[str] = mapped_column(String(128), nullable=False)
    proxmox_vm_id: Mapped[int] = mapped_column(Integer, nullable=False)
    vm_ip: Mapped[str] = mapped_column(String(45), nullable=False)
    operator_username: Mapped[str] = mapped_column(String(128), nullable=False)
    fixture_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    catalog_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    validated_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)

    remote_environment: Mapped[RemoteEnvironment] = relationship()
    workspace_instance: Mapped[WorkspaceInstance] = relationship()
    operator_user: Mapped[User] = relationship()


class RemoteSession(Base):
    __tablename__ = "remote_sessions"
    __table_args__ = table_args(
        UniqueConstraint("guacamole_session_id", name="uq_remote_sessions_guacamole_session_id"),
        Index("uq_remote_sessions_connect_event_id", "connect_event_id", unique=True),
        Index("uq_remote_sessions_disconnect_event_id", "disconnect_event_id", unique=True),
        CheckConstraint(
            "disconnected_at IS NULL OR disconnected_at >= connected_at",
            name="ck_remote_sessions_disconnected_at",
        ),
        Index("ix_remote_sessions_lease_id", "lease_id"),
        Index("ix_remote_sessions_connected_at", "connected_at"),
        Index("ix_remote_sessions_remote_event_identity", "lease_id", "launch_reference"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("workspace_leases.id", name="fk_remote_sessions_lease", ondelete="RESTRICT"),
        nullable=False,
    )
    guacamole_session_id: Mapped[str] = mapped_column(String(255), nullable=False)
    connect_event_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    disconnect_event_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    connection_id: Mapped[str | None] = mapped_column(String(255))
    launch_reference: Mapped[str | None] = mapped_column(String(255))
    ticket_digest: Mapped[str | None] = mapped_column(CHAR(64))
    browser_session_digest: Mapped[str | None] = mapped_column(CHAR(64))
    release_generation: Mapped[int | None] = mapped_column(Integer)
    release_binding_fingerprint: Mapped[str | None] = mapped_column(CHAR(64))
    connected_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False, default=utcnow)
    disconnected_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    disconnect_reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )

    lease: Mapped[WorkspaceLease] = relationship(back_populates="remote_sessions")


class GuacamoleEventReceipt(Base):
    """Immutable backend receipt for one v1 connect/disconnect event."""

    __tablename__ = "guacamole_event_receipts"
    __table_args__ = table_args(
        UniqueConstraint(
            "event_type",
            "lease_id",
            "launch_reference",
            "guacamole_session_id",
            name="uq_guacamole_event_receipts_semantic",
        ),
        CheckConstraint(
            "event_type IN ('CONNECT', 'DISCONNECT')",
            name="ck_guacamole_event_receipts_type",
        ),
        CheckConstraint(
            "status IN ('COMMITTED', 'REJECTED_FINAL')",
            name="ck_guacamole_event_receipts_status",
        ),
        Index("ix_guacamole_event_receipts_remote_session", "remote_session_id"),
        Index("ix_guacamole_event_receipts_terminal", "event_type", "status", "committed_at"),
    )

    event_id = uuid_column()
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)
    lease_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "workspace_leases.id",
            name="fk_guacamole_event_receipts_lease",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    connection_id: Mapped[str] = mapped_column(String(255), nullable=False)
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    guacamole_session_id: Mapped[str] = mapped_column(String(255), nullable=False)
    ticket_digest: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    browser_session_digest: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    canonicalization_version: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default="v1"
    )
    payload_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    result_http_status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    result_code: Mapped[str] = mapped_column(String(64), nullable=False)
    remote_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("remote_sessions.id", name="fk_guacamole_event_receipts_remote_session"),
    )
    accepted_release_generation: Mapped[int | None] = mapped_column(Integer)
    witness_recorded_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )
    committed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = table_args(
        Index("ix_audit_logs_actor_user_id", "actor_user_id"),
        Index("ix_audit_logs_object", "object_type", "object_id"),
        Index("ix_audit_logs_occurred_at", "occurred_at"),
        Index("ix_audit_logs_action_result", "action", "result"),
    )

    id = uuid_column()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", name="fk_audit_logs_actor_user", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    object_type: Mapped[str] = mapped_column(String(128), nullable=False)
    object_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ip: Mapped[str | None] = mapped_column(String(45))
    change_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    occurred_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )

    actor_user: Mapped[User | None] = relationship(back_populates="audit_logs")


class OAuthState(Base):
    __tablename__ = "oauth_states"
    __table_args__ = table_args(
        UniqueConstraint("state_hash", name="uq_oauth_states_state_hash"),
        Index("ix_oauth_states_expires_at", "expires_at"),
    )

    id = uuid_column()
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = table_args(
        UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
    )

    id = uuid_column()
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", name="fk_auth_sessions_user", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[UserIdentityProvider] = mapped_column(
        SAEnum(
            UserIdentityProvider,
            name="auth_session_provider",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=UserIdentityProvider.FEISHU,
        server_default="FEISHU",
    )
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    ldap_verified_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    ldap_identity_key: Mapped[str | None] = mapped_column(String(73))
    created_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, default=utcnow, server_default=CurrentTimestamp6()
    )

    user: Mapped[User] = relationship(back_populates="auth_sessions")


class CollaborationPairingCode(Base):
    __tablename__ = "collaboration_pairing_codes"
    __table_args__ = table_args(
        UniqueConstraint("digest", name="uq_collaboration_pairing_digest"),
        Index("ix_collaboration_pairing_expiration", "auth_session_id", "expires_at"),
    )

    id = uuid_column()
    digest: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    auth_session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))


class CollaborationRecipientConfirmation(Base):
    __tablename__ = "collaboration_recipient_confirmations"
    __table_args__ = table_args(
        UniqueConstraint(
            "lease_id", "owner_auth_session_id", "pairing_code_id",
            name="uq_collaboration_recipient_binding",
        ),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    owner_auth_session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    remote_session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    pairing_code_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)


class WorkspaceCollaboration(TimestampMixin, Base):
    __tablename__ = "workspace_collaborations"
    __table_args__ = table_args(
        UniqueConstraint("active_parent_id", name="uq_collaboration_active_parent"),
        Index("ix_collaboration_lease_state", "lease_id", "state"),
        Index("ix_collaboration_owner_state", "owner_user_id", "state"),
        Index("ix_collaboration_guest_state", "guest_user_id", "state"),
        CheckConstraint("owner_user_id <> guest_user_id", name="ck_collaboration_distinct_users"),
        CheckConstraint("epoch >= 0", name="ck_collaboration_epoch"),
    )

    id = uuid_column()
    lease_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    instance_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    remote_session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    active_parent_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    launch_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    original_tunnel_id: Mapped[str] = mapped_column(String(255), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    owner_auth_session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    guest_user_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    guest_auth_session_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    guest_left_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    invitation_expires_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gateway_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=-1)
    writer: Mapped[str | None] = mapped_column(String(5))
    last_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    activated_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    stop_generation: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    stop_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    close_witness_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    close_runtime_generation: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    release_after_close: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CollaborationOperation(Base):
    __tablename__ = "collaboration_operations"
    __table_args__ = table_args(
        UniqueConstraint("auth_session_id", "key_digest", name="uq_collaboration_operation_key"),
        Index("ix_collaboration_operation_scope", "collaboration_id"),
    )

    id = uuid_column()
    collaboration_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    auth_session_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    key_digest: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    fingerprint: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False, default=utcnow)



class VmSnapshotCapability(Base):
    __tablename__ = "vm_snapshot_capabilities"
    __table_args__ = table_args()

    instance_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(), ForeignKey("workspace_instances.id", ondelete="RESTRICT"), primary_key=True
    )
    target_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))


class VmSnapshotOperation(Base):
    __tablename__ = "vm_snapshot_operations"
    __table_args__ = table_args(
        UniqueConstraint("active_instance_id", name="uq_vm_snapshot_active_asset"),
        Index("ix_vm_snapshot_asset_time", "instance_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), primary_key=True)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    instance_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(), ForeignKey("workspace_instances.id", ondelete="RESTRICT"), nullable=False
    )
    active_instance_id: Mapped[uuid.UUID | None] = mapped_column(UUIDBinary())
    environment_id: Mapped[uuid.UUID] = mapped_column(UUIDBinary(), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    target_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    purpose: Mapped[str] = mapped_column(String(200), nullable=False)
    task_upid: Mapped[str | None] = mapped_column(String(255))
    original_running: Mapped[bool | None] = mapped_column(Boolean)
    pve_snapshot_time: Mapped[int | None] = mapped_column(BigInteger)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6), nullable=False, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))


class VmSnapshotScopeBinding(Base):
    """The exact ownership set accepted for a snapshot create or restore request."""

    __tablename__ = "vm_snapshot_scope_bindings"
    __table_args__ = table_args()

    operation_id: Mapped[uuid.UUID] = mapped_column(
        UUIDBinary(), ForeignKey("vm_snapshot_operations.id", ondelete="RESTRICT"), primary_key=True
    )
    scope_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


__all__ = [
    "AuditLog",
    "AuthSession",
    "GuacamoleMaintenanceFence",
    "FileTransferOutbox",
    "FileTransferRecord",
    "FileTransferSetting",
    "LocalCredential",
    "EnvironmentType",
    "GuacamoleLaunchIntent",
    "GuacamoleLaunchIntentStatus",
    "GuacamoleLaunchClaim",
    "GuacamoleRevokeOutbox",
    "ProxmoxStatus",
    "Hospital",
    "RemoteEnvironment",
    "RemoteEnvironmentStatus",
    "RemoteSession",
    "ResourceOnboardingMode",
    "ResourceOnboardingOperation",
    "ResourceOnboardingStage",
    "ResourceOnboardingStatus",
    "SyncError",
    "FeishuSyncSchedule",
    "SyncRun",
    "SyncRunStatus",
    "TransferDirection",
    "TransferStatus",
    "User",
    "UserIdentity",
    "UserIdentityProvider",
    "UserRole",
    "UserStatus",
    "OAuthState",
    "P2_003EReadinessGate",
    "WorkspaceInstance",
    "WorkspaceInstanceStatus",
    "VmSnapshotCapability",
    "VmSnapshotOperation",
    "VmSnapshotScopeBinding",
    "WorkspaceReuseStatus",
    "WorkspaceLeaseAcquisition",
    "WorkspaceLease",
    "WorkspaceLeaseRenewal",
    "WorkspaceLeaseReleaseRetry",
    "WorkspaceLeaseSlot",
    "WorkspaceLeaseStatus",
    "WorkspacePool",
    "WorkspacePolicy",
    "utcnow",
]
