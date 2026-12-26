"""Exact read-only Backend control schema for the FE-014 A1 runtime."""

from sqlalchemy import text, types
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Connection
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.orm import Session

BACKEND_SCHEMA_REVISIONS = frozenset(
    {
        "20261029_0027",
        "20261121_0028",
        "20261124_0029",
        "20261125_0030",
        "20261126_0031",
        "20261126_0032",
        "20261127_0033",
        "20261127_0034",
        "20261127_0035",
        "20261127_0036",
        "20261204_0037",
        "20261208_0038",
        "20261222_0039",
        "20261224_0040", "20261226_0041",
    }
)
_ONBOARDING_COLUMNS = {
    "resource_onboarding_operations": {
        "id",
        "actor_user_id",
        "operation_key",
        "mode",
        "proxmox_node",
        "proxmox_vm_id",
        "pve_selection_marker",
        "source_version_marker",
        "pool_id",
        "dedicated_environment_id",
        "compatibility_key",
        "instance_id",
        "active_reservation",
        "connection_id",
        "result_instance_id",
        "metadata_fingerprint",
        "retry_of",
        "status",
        "stage",
        "reason_code",
        "last_host_sequence",
        "credentials_received",
        "created_at",
        "updated_at",
    },
    "guacamole_maintenance_fence": {
        "scope",
        "holder_operation_id",
        "generation",
        "phase",
        "acquired_at",
        "released_at",
    },
}
_ONBOARDING_UNIQUES = {
    "resource_onboarding_operations": (
        ("id",),
        ("actor_user_id", "operation_key"),
        ("proxmox_node", "proxmox_vm_id", "active_reservation"),
        ("instance_id", "active_reservation"),
    ),
    "guacamole_maintenance_fence": (("scope",),),
}


def require_onboarding_schema(inspector, connection, revision=None):
    """026 layout is strict; a legitimate active maintenance holder is valid.

    Migration initialization being idle is checked by the host transition,
    not by this normal SERVICE/runtime check used while a job owns the fence.
    """
    reflected = {}
    dialect = getattr(getattr(getattr(inspector, "bind", None), "dialect", None), "name", "mysql")
    for table, names in _ONBOARDING_COLUMNS.items():
        if table == "resource_onboarding_operations" and revision in {
            "20261127_0034",
            "20261127_0035",
            "20261127_0036",
            "20261204_0037",
            "20261208_0038",
            "20261222_0039",
            "20261224_0040", "20261226_0041",
        }:
            names = names | {"vm_power_enabled"}
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        if set(columns) != names:
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = columns
        unique = {tuple(inspector.get_pk_constraint(table).get("constrained_columns", []))}
        unique.update(
            tuple(i.get("column_names", []))
            for i in inspector.get_indexes(table)
            if i.get("unique") in (True, 1)
        )
        unique.update(
            tuple(i.get("column_names", [])) for i in inspector.get_unique_constraints(table)
        )
        if not all(shape in unique for shape in _ONBOARDING_UNIQUES[table]):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        if table == "resource_onboarding_operations":
            regular = {
                tuple(i.get("column_names", []))
                for i in inspector.get_indexes(table)
                if i.get("unique") in (False, 0)
            }
            if (
                not {
                    ("proxmox_node", "proxmox_vm_id", "status"),
                    ("status", "created_at"),
                    ("result_instance_id",),
                    ("instance_id", "status"),
                }
                <= regular
            ):
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    operation = reflected["resource_onboarding_operations"]
    nullable = {
        "source_version_marker",
        "pool_id",
        "dedicated_environment_id",
        "compatibility_key",
        "instance_id",
        "active_reservation",
        "connection_id",
        "result_instance_id",
        "retry_of",
    }
    if any(bool(c.get("nullable")) != (name in nullable) for name, c in operation.items()):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in (
        "id",
        "actor_user_id",
        "pool_id",
        "dedicated_environment_id",
        "instance_id",
        "result_instance_id",
        "retry_of",
    ):
        kind = operation[name]["type"]
        if dialect == "mysql" and (
            not isinstance(kind, types.BINARY) or getattr(kind, "length", None) != 16
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name, width in {
        "operation_key": 36,
        "proxmox_node": 128,
        "pve_selection_marker": 64,
        "source_version_marker": 36,
        "compatibility_key": 255,
        "connection_id": 255,
        "metadata_fingerprint": 64,
        "reason_code": 64,
    }.items():
        if (
            not isinstance(operation[name]["type"], types.String)
            or operation[name]["type"].length != width
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("proxmox_vm_id", "last_host_sequence"):
        if not isinstance(operation[name]["type"], types.Integer):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql" and not isinstance(
        operation["last_host_sequence"]["type"], types.BigInteger
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("active_reservation", "credentials_received"):
        kind = operation[name]["type"]
        if not isinstance(kind, types.Boolean) and not (
            type(kind) is mysql.TINYINT and kind.display_width == 1
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("created_at", "updated_at"):
        kind = operation[name]["type"]
        if (
            not isinstance(kind, types.DateTime)
            or dialect == "mysql"
            and (type(kind) is not mysql.DATETIME or kind.fsp != 6)
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql":
        expected_enums = {
            "mode": {"CREATE", "CREDENTIAL_UPDATE"},
            "status": {
                "AWAITING_INPUT",
                "QUEUED",
                "WAITING_FOR_IDLE",
                "APPLYING",
                "REGISTERING",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
            },
            "stage": {
                "AWAITING_INPUT",
                "ACCEPTED",
                "WAITING_FOR_IDLE",
                "PREPARING",
                "STAGING",
                "APPLYING_CATALOG",
                "VERIFYING_JAVA",
                "ACTIVATING",
                "REGISTERING",
                "REGISTERED",
                "ENDING_MAINTENANCE",
                "COMPLETED",
                "FAILED",
                "NEEDS_ATTENTION",
            },
        }
        for name, expected in expected_enums.items():
            kind = operation[name]["type"]
            if not isinstance(kind, mysql.ENUM) or set(kind.enums) != expected:
                raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    fence = reflected["guacamole_maintenance_fence"]
    if any(
        bool(c.get("nullable")) != (name in {"holder_operation_id", "acquired_at", "released_at"})
        for name, c in fence.items()
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if (
        not isinstance(fence["generation"]["type"], types.BigInteger)
        or not isinstance(fence["scope"]["type"], types.String)
        or fence["scope"]["type"].length != 32
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if dialect == "mysql" and (
        not isinstance(fence["holder_operation_id"]["type"], types.BINARY)
        or fence["holder_operation_id"]["type"].length != 16
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if not isinstance(fence["phase"]["type"], types.String) or fence["phase"]["type"].length != 32:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in ("acquired_at", "released_at"):
        kind = fence[name]["type"]
        if (
            not isinstance(kind, types.DateTime)
            or dialect == "mysql"
            and (type(kind) is not mysql.DATETIME or kind.fsp != 6)
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    rows = (
        connection.execute(
            text(
                "SELECT scope, holder_operation_id, generation, phase FROM guacamole_maintenance_fence"
            )
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    row = rows[0]
    if row["scope"] != "GLOBAL" or type(row["generation"]) is not int or row["generation"] < 0:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    if row["holder_operation_id"] is None:
        if row["phase"] != "IDLE":
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    elif (
        row["phase"] not in {"APPLYING", "REGISTERING", "ENDING_MAINTENANCE"}
        or row["generation"] < 1
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    elif (
        connection.execute(
            text(
                "SELECT COUNT(*) FROM resource_onboarding_operations WHERE id=:holder AND active_reservation=1 AND status NOT IN ('COMPLETED','FAILED')"
            ),
            {"holder": row["holder_operation_id"]},
        ).scalar_one()
        != 1
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")


_CONTROL_COLUMNS = {
    "id",
    "enabled",
    "owner_hash",
    "claim_until",
    "heartbeat_at",
    "circuit_until",
    "consecutive_failures",
    "time_block",
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
}
_AUDIT_COLUMNS = {
    "actor_user_id",
    "action",
    "object_type",
    "result",
    "source_ip",
    "change_summary",
    "occurred_at",
}
_RUNTIME_COLUMNS = {
    "runtime_reported_at",
    "runtime_capability_enabled",
    "runtime_report_version",
    "runtime_report",
}


def _null_default(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or len(value) > 64:
        return False
    value = value.strip()
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value.upper() == "NULL"


def _runtime_type(name: str, value: object) -> bool:
    if name == "runtime_reported_at":
        return type(value) is mysql.DATETIME and value.fsp == 6
    if name == "runtime_capability_enabled":
        return isinstance(value, types.Boolean) or (
            type(value) is mysql.TINYINT and value.display_width == 1 and not value.unsigned
        )
    if name == "runtime_report_version":
        return type(value) in (types.Integer, types.INTEGER, mysql.INTEGER) and not getattr(
            value, "unsigned", False
        )
    return name == "runtime_report" and type(value) in (types.JSON, mysql.JSON)


def require_backend_control_schema(
    inspector: Inspector, connection: Connection | Session, revision: str
) -> None:
    """Preserve the control and registration layout across additive revisions.

    Host and SERVICE preflights carry the same small validator inline because
    the host package does not import application code. Their original event
    columns, indexes and legacy checks remain in their respective entrypoints.
    """
    if revision not in BACKEND_SCHEMA_REVISIONS:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    reflected = {}
    for table, required in (
        ("proxmox_refresh_control", _CONTROL_COLUMNS),
        ("audit_logs", _AUDIT_COLUMNS),
    ):
        if not inspector.has_table(table):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
        reflected[table] = {c["name"]: c for c in inspector.get_columns(table)}
        if not required <= reflected[table].keys():
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    singleton = connection.execute(
        text("SELECT COUNT(*) FROM proxmox_refresh_control WHERE id=1")
    ).scalar_one()
    if singleton != 1:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    marker = {c["name"]: c for c in inspector.get_columns("workspace_instances")}.get(
        "registration_source_marker"
    )
    if (
        marker is None
        or not isinstance(marker.get("type"), types.String)
        or marker["type"].length != 36
        or marker.get("nullable") is not True
        or not _null_default(marker.get("default"))
    ):
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    columns = reflected["proxmox_refresh_control"]
    if not columns.keys() >= _RUNTIME_COLUMNS:
        raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    for name in _RUNTIME_COLUMNS:
        column = columns[name]
        if (
            not _runtime_type(name, column.get("type"))
            or column.get("nullable") is not True
            or "default" not in column
            or not _null_default(column.get("default"))
        ):
            raise RuntimeError("CONTROL_SCHEMA_UNAVAILABLE")
    require_onboarding_schema(inspector, connection, revision)
    from app.access_info_schema import require_access_info_schema
    from app.auth_schema import require_ldap_schema
    from app.hospital_grant_rule_schema import require_hospital_grant_rule_schema
    from app.lease_allocation_schema import require_lease_allocation_schema
    from app.settings_schema import require_settings_schema
    from app.vm_power_schema import require_power_schema
    from app.vm_capacity_schema import require_vm_capacity_schema
    from app.vm_snapshot_schema import require_snapshot_scope_schema, require_vm_snapshot_schema

    require_ldap_schema(inspector, connection, revision=revision)
    require_settings_schema(inspector, revision)
    require_power_schema(inspector, revision)
    require_vm_snapshot_schema(inspector, revision)
    require_snapshot_scope_schema(inspector, revision)
    require_hospital_grant_rule_schema(inspector, revision)
    require_lease_allocation_schema(inspector, revision)
    require_access_info_schema(inspector, revision)
    require_vm_capacity_schema(inspector, revision)
    require_unused_network(connection, revision)


def require_unused_network(connection: Connection | Session, revision: str) -> None:
    if revision == "20261226_0041" and connection.execute(text(
        "SELECT EXISTS(SELECT 1 FROM vm_asset_networks) OR EXISTS(SELECT 1 FROM vm_network_waits)"
    )).scalar_one():
        raise RuntimeError("RETAINED_NETWORK_DATA_PRESENT")
