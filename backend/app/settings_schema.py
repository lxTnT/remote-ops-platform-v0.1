"""Business settings tables required by application schema 0032."""

from sqlalchemy.engine.reflection import Inspector


def require_settings_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {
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
        return
    from sqlalchemy import types

    shapes = {
        "workspace_duration_policy": {
            "id": "int",
            "revision": "int",
            "options_minutes": "json",
            "default_request_minutes": "int",
            "default_renew_minutes": "int",
            "max_minutes": "int",
        },
        "feishu_sync_schedule": {
            "id": "int",
            "revision": "int",
            "interval_seconds": "?int",
            "worker_default_seconds": "?int",
            "next_run_at": "?datetime",
            "pending_request_id": "?uuid",
            "pending_requested_at": "?datetime",
            "pending_actor_id": "?uuid",
            "last_run_id": "?uuid",
        },
        "browser_certificate_observations": {
            "id": "int",
            "observed_at": "datetime",
            "expires_at": "datetime",
        },
    }
    mysql = inspector.bind.dialect.name == "mysql"
    for name, shape in shapes.items():
        if not inspector.has_table(name) or inspector.get_pk_constraint(name)[
            "constrained_columns"
        ] != ["id"]:
            raise RuntimeError("SETTINGS_SCHEMA_INVALID")
        columns = {column["name"]: column for column in inspector.get_columns(name)}
        if columns.keys() != shape.keys():
            raise RuntimeError("SETTINGS_SCHEMA_INVALID")
        for key, spec in shape.items():
            column = columns[key]
            kind = column["type"]
            family = spec.lstrip("?")
            if (
                column["nullable"] != spec.startswith("?")
                or (family == "int" and not isinstance(kind, types.Integer))
                or (family == "json" and not isinstance(kind, types.JSON))
                or (
                    family == "uuid"
                    and not (
                        isinstance(kind, types.BINARY) and kind.length == 16
                        if mysql
                        else isinstance(kind, types.LargeBinary)
                    )
                )
                or (
                    family == "datetime"
                    and not (
                        isinstance(kind, types.DateTime)
                        and (not mysql or getattr(kind, "fsp", None) == 6)
                    )
                )
            ):
                raise RuntimeError("SETTINGS_SCHEMA_INVALID")
            default = column.get("default")
            zero = name == "feishu_sync_schedule" and key == "revision"
            if (zero and str(default).strip("'") != "0") or (not zero and default is not None):
                raise RuntimeError("SETTINGS_SCHEMA_INVALID")
