"""Schema contract for the additive ownership metadata on hospital grants."""

import re

from sqlalchemy.engine.reflection import Inspector

HEAD = "20261204_0037"
RULES = "hospital_grant_rules"
GRANTS = "hospital_access_grants"
ERROR = "HOSPITAL_GRANT_RULE_SCHEMA_INVALID"


def require_hospital_grant_rule_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {HEAD, "20261208_0038", "20261222_0039", "20261224_0040", "20261226_0041"}:
        return
    mysql = inspector.bind.dialect.name == "mysql"
    if not inspector.has_table(RULES) or not inspector.has_table(GRANTS):
        raise RuntimeError(ERROR)
    id_type = "binary(16)" if mysql else "blob"
    date_type = "datetime(6)" if mysql else "datetime"
    expected = {
        "id": (id_type, False),
        "name": ("varchar(120)", False),
        "user_id": (id_type, True),
        "group_id": (id_type, True),
        "starts_at": (date_type, True),
        "expires_at": (date_type, True),
        "is_default": ("tinyint(1)" if mysql else "boolean", False),
    }
    columns = inspector.get_columns(RULES)
    if {c["name"] for c in columns} != set(expected):
        raise RuntimeError(ERROR)
    for col in columns:
        typ = col["type"].compile(dialect=inspector.bind.dialect).lower()
        if expected[col["name"]] != (typ, col["nullable"]):
            raise RuntimeError(ERROR)
        if col["name"] == "is_default":
            if str(col.get("default")).strip("'") != "0":
                raise RuntimeError(ERROR)
        elif col.get("default") is not None:
            raise RuntimeError(ERROR)
    child = next((c for c in inspector.get_columns(GRANTS) if c["name"] == "rule_id"), None)
    if (
        not child
        or not child["nullable"]
        or child["default"] is not None
        or (child["type"].compile(dialect=inspector.bind.dialect).lower() != id_type)
    ):
        raise RuntimeError(ERROR)
    if inspector.get_pk_constraint(RULES)["constrained_columns"] != ["id"]:
        raise RuntimeError(ERROR)
    for table, name, field in (
        (RULES, "ix_hospital_grant_rules_user", "user_id"),
        (RULES, "ix_hospital_grant_rules_group", "group_id"),
        (GRANTS, "ix_hospital_access_grants_rule", "rule_id"),
    ):
        if not any(
            i["name"] == name
            and not i.get("unique")
            and i["column_names"] == [field]
            and not i.get("dialect_options", {}).get("mysql_length")
            for i in inspector.get_indexes(table)
        ):
            raise RuntimeError(ERROR)
    if mysql:
        options = inspector.get_table_options(RULES)
        if str(options.get("mysql_engine")).lower() != "innodb" or not str(
            options.get("mysql_collate", options.get("mysql_charset", ""))
        ).startswith("utf8mb4"):
            raise RuntimeError(ERROR)
    for table, field, parent in (
        (RULES, "user_id", "users"),
        (RULES, "group_id", "access_groups"),
        (GRANTS, "rule_id", RULES),
    ):
        edges = [
            fk for fk in inspector.get_foreign_keys(table) if field in fk["constrained_columns"]
        ]
        if len(edges) != 1:
            raise RuntimeError(ERROR)
        fk = edges[0]
        if (
            fk["constrained_columns"] != [field]
            or fk["referred_table"] != parent
            or fk["referred_columns"] != ["id"]
            or fk.get("referred_schema") not in {None, inspector.default_schema_name}
            or any(
                fk.get("options", {}).get(key) not in {None, "RESTRICT", "NO ACTION"}
                for key in ("onupdate", "ondelete")
            )
        ):
            raise RuntimeError(ERROR)
    checks = {
        entry["name"]: re.sub(r"[\s`\(\)]+", "", entry["sqltext"]).lower()
        for entry in inspector.get_check_constraints(RULES)
    }
    if checks != {
        "ck_hospital_grant_rules_principal": (
            "user_idisnotnullandgroup_idisnulloruser_idisnullandgroup_idisnotnull"
        ),
        "ck_hospital_grant_rules_window": "starts_atisnullorexpires_atisnullorstarts_at<expires_at",
    }:
        raise RuntimeError(ERROR)
