"""Read-only LDAP schema validation, mirrored into the standalone host gate."""


def require_ldap_schema(inspector, connection, *, revision: str = "20261029_0027"):
    from sqlalchemy import text, types
    from sqlalchemy.dialects import mysql

    expected = {
        "ldap_identity_states": {
            "user_id": ("uuid", False),
            "directory_id": (36, False),
            "object_guid": ("uuid", False),
            "login_name": (320, False),
            "failed_attempts": ("int", False),
            "locked_until": ("datetime", True),
            "created_at": ("datetime", False),
            "updated_at": ("datetime", False),
        },
        "ldap_source_limits": {
            "source_hash": (64, False),
            "window_started_at": ("datetime", False),
            "attempts": ("int", False),
        },
        "auth_admin_guard": {"id": ("int", False)},
    }
    if revision in {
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
    }:
        expected["ldap_identity_states"]["self_enrolled_at"] = ("datetime", True)
    dialect = getattr(getattr(inspector, "bind", None), "dialect", None)
    is_mysql = getattr(dialect, "name", None) == "mysql"

    def valid(column, kind, nullable):
        value = column["type"]
        if column.get("nullable") is not nullable:
            return False
        if type(kind) is int:
            return isinstance(value, types.String) and value.length == kind
        if kind == "uuid":
            return (
                (isinstance(value, types.BINARY) and value.length == 16)
                if is_mysql
                else isinstance(value, types.LargeBinary)
            )
        if kind == "int":
            return isinstance(value, types.Integer) and not getattr(value, "unsigned", False)
        if kind == "datetime":
            return (
                isinstance(value, mysql.DATETIME) and value.fsp == 6
                if is_mysql
                else isinstance(value, types.DateTime)
            )
        return False

    for table, fields in expected.items():
        if not inspector.has_table(table):
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        columns = {c["name"]: c for c in inspector.get_columns(table)}
        if set(columns) != set(fields) or any(
            not valid(columns[name], *kind) for name, kind in fields.items()
        ):
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        if "self_enrolled_at" in fields and "default" not in columns["self_enrolled_at"]:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        pk = {
            "ldap_identity_states": ["user_id"],
            "ldap_source_limits": ["source_hash"],
            "auth_admin_guard": ["id"],
        }[table]
        if inspector.get_pk_constraint(table).get("constrained_columns") != pk:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        for name, column in columns.items():
            default = column.get("default")
            default = str(default).strip("'\"").lower() if default is not None else None
            wanted = (
                "0"
                if name == "failed_attempts"
                else ("current_timestamp(6)" if is_mysql else "current_timestamp")
                if name in ("created_at", "updated_at")
                else None
            )
            if default != wanted:
                raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
        if is_mysql:
            options = inspector.get_table_options(table)
            if str(options.get("mysql_engine", "")).lower() != "innodb" or not str(
                options.get("mysql_collate", "")
            ).startswith("utf8mb4"):
                raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    columns = {c["name"]: c for c in inspector.get_columns("auth_sessions")}
    for name, kind in [("ldap_verified_at", "datetime"), ("ldap_identity_key", 73)]:
        column = columns.get(name)
        if column is None or not valid(column, kind, True) or column.get("default") is not None:
            raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    uniques = {
        tuple(c["column_names"]) for c in inspector.get_unique_constraints("ldap_identity_states")
    }
    if ("directory_id", "object_guid") not in uniques:
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    foreign = inspector.get_foreign_keys("ldap_identity_states")
    if not any(
        f["constrained_columns"] == ["user_id"]
        and f["referred_table"] == "users"
        and f["referred_columns"] == ["id"]
        and f.get("options", {}).get("ondelete") in (None, "RESTRICT", "NO ACTION")
        for f in foreign
    ):
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
    rows = connection.execute(text("SELECT id FROM auth_admin_guard")).scalars().all()
    if rows != [1]:
        raise RuntimeError("LDAP_SCHEMA_UNAVAILABLE")
