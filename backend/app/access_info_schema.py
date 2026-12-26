"""Contract for addresses explicitly published to granted operators."""

from sqlalchemy.engine.reflection import Inspector

ACCESS_INFO_REVISION = "20261222_0039"
ACCESS_COLUMNS = {"access_vpn_entry": 512, "bastion_name": 128, "access_bastion_url": 2048}


def require_access_info_schema(inspector: Inspector, revision: str) -> None:
    if revision not in {ACCESS_INFO_REVISION, "20261224_0040", "20261226_0041"}:
        return
    columns = {c["name"]: c for c in inspector.get_columns("remote_environments")}
    for name, length in ACCESS_COLUMNS.items():
        c = columns.get(name)
        if (
            c is None
            or c["nullable"] is not True
            or c["default"] is not None
            or c.get("computed") is not None
            or c.get("autoincrement") is True
            or c["type"].compile(dialect=inspector.bind.dialect).lower() != f"varchar({length})"
        ):
            raise RuntimeError("ACCESS_INFO_SCHEMA_INVALID")
