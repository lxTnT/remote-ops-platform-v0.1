"""Shared stdlib-only FE-013D wire names; never contains credential values.

The API imports this module and the host material ships the exact same file
beside runtime_release modules. Names implement frozen design 8211dbd5.
"""

from enum import Enum

PROTOCOL_VERSION = 1
MAX_REQUEST_BYTES = 32 * 1024
RPC_TIMEOUT_SECONDS = 5
RPC_ACTIONS = frozenset({"submit", "status", "confirm", "connection", "resolve-input", "network"})
CERTIFICATE_EXCEPTION_APPROVAL = "COMPANY-TEST-RDP-EXCEPTION-20261020"
CERTIFICATE_POLICIES = frozenset(
    {"STRICT", "TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"}
)
PUBLIC_CERTIFICATE_POLICIES = frozenset({"STRICT", "COMPANY_TEST_VM_EXCEPTION"})
DOMAIN_CLI_COMMAND = "resource-onboarding"
OPERATION_TABLE = "resource_onboarding_operations"
FENCE_TABLE = "guacamole_maintenance_fence"
FENCE_SCOPE = "GLOBAL"
DOMAIN_CLI_ACTIONS = frozenset(
    {"authorize", "begin-maintenance", "report", "complete", "end-maintenance", "inspect",
     "begin-asset-update", "finish-asset-update"}
)
ASSET_UPDATE_BEGIN_FIELDS = frozenset({"connection_revision"})
ASSET_UPDATE_PROJECTION_KEY = "asset_update"
ASSET_UPDATE_PROJECTION_FIELDS = frozenset({"connection_revision", "outcome", "applied_revision"})
ASSET_UPDATE_FINISH_FIELDS = {
    "APPLIED": frozenset({"connection_revision", "outcome", "applied_revision"}),
    "NOT_APPLIED": frozenset({"connection_revision", "outcome"}),
}


class OnboardingMode(str, Enum):
    CREATE = "CREATE"
    CREDENTIAL_UPDATE = "CREDENTIAL_UPDATE"


class OnboardingStatus(str, Enum):
    AWAITING_INPUT = "AWAITING_INPUT"
    QUEUED = "QUEUED"
    WAITING_FOR_IDLE = "WAITING_FOR_IDLE"
    APPLYING = "APPLYING"
    REGISTERING = "REGISTERING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"


class OnboardingStage(str, Enum):
    AWAITING_INPUT = "AWAITING_INPUT"
    ACCEPTED = "ACCEPTED"
    WAITING_FOR_IDLE = "WAITING_FOR_IDLE"
    PREPARING = "PREPARING"
    STAGING = "STAGING"
    APPLYING_CATALOG = "APPLYING_CATALOG"
    VERIFYING_JAVA = "VERIFYING_JAVA"
    ACTIVATING = "ACTIVATING"
    REGISTERING = "REGISTERING"
    REGISTERED = "REGISTERED"
    ENDING_MAINTENANCE = "ENDING_MAINTENANCE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"


PUBLIC_STATUSES = frozenset(item.value for item in OnboardingStatus)
TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED"})
REASON_CODES = frozenset(
    {
        "NONE",
        "INPUT_REQUIRED",
        "INPUT_NOT_RECEIVED",
        "INVALID_INPUT",
        "HOST_UNAVAILABLE",
        "HOST_IDENTITY_UNAVAILABLE",
        "HOST_SOURCE_MISMATCH",
        "PEER_FORBIDDEN",
        "CREDENTIAL_INPUT_CONFLICT",
        "TARGET_RESERVATION_CONFLICT",
        "RESOURCE_ONBOARDING_IN_PROGRESS",
        "WORKSPACE_CONFIGURATION_MAINTENANCE",
        "ACTOR_NOT_AUTHORIZED",
        "SOURCE_CHANGED",
        "TARGET_CHANGED",
        "WAITING_FOR_IDLE",
        "CONFIG_FAILED",
        "CONFIG_EFFECT_UNKNOWN",
        "JAVA_LOAD_UNCONFIRMED",
        "REGISTRATION_CONFLICT",
        "CONFIRMATION_REQUIRED",
        "OPERATION_NOT_FOUND",
        "PROTOCOL_INVALID",
        "FEATURE_DISABLED",
    }
)

RPC_REQUEST_FIELDS = {
    "network": frozenset({
        "version", "action", "operation_id", "connection_id", "proxmox_node", "proxmox_vm_id",
        "observed_ipv4", "verified_peers",
    }),
    "connection": frozenset(
        {"version", "action", "operation_id", "connection_id", "proxmox_node", "proxmox_vm_id"}
    ),
    "submit": frozenset({"version", "action", "operation_id", "credentials"}),
    "status": frozenset({"version", "action", "operation_id"}),
    "confirm": frozenset({"version", "action", "operation_id"}),
    "resolve-input": frozenset({"version", "action", "operation_id"}),
}
CREATE_CREDENTIAL_FIELDS = frozenset({"hostname", "port", "username", "password", "domain"})
UPDATE_CREDENTIAL_FIELDS = frozenset(
    {
        "password", "username_action", "username", "domain_action", "domain",
        "hostname", "port", "revision",
    }
)
USERNAME_ACTIONS = frozenset({"KEEP", "SET"})
DOMAIN_ACTIONS = frozenset({"KEEP", "SET", "CLEAR"})


def site_certificate_policy(enabled: bool) -> str:
    """Return the policy available for a newly accepted site operation.

    The legacy TEST_DEDICATED_EXCEPTION policy is declaration-owned and is
    intentionally not selected by this helper.  A site switch only selects
    the new company-wide test policy or the default strict policy.
    """

    return "COMPANY_TEST_VM_EXCEPTION" if enabled else "STRICT"


def certificate_exception_approval(policy: str) -> str | None:
    if policy == "COMPANY_TEST_VM_EXCEPTION":
        return CERTIFICATE_EXCEPTION_APPROVAL
    return None
