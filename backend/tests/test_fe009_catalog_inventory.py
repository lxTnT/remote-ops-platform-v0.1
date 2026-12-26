from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

from app.p2_003e_readiness import CatalogError


def test_catalog_inventory_parses_multiple_connection_records_without_values(
    tmp_path: Path,
) -> None:
    from app.catalog_inventory import load_catalog_inventory

    path = tmp_path / "catalog.properties"
    path.write_text(
        "\n".join(
            (
                "connection.conn-a.protocol=rdp",
                "connection.conn-a.parameter.hostname=synthetic-a.invalid",
                "connection.conn-a.parameter.port=3389",
                "connection.conn-a.parameter.username=operator-a",
                "connection.conn-a.parameter.password=secret-a",
                "connection.conn-a.parameter.security=nla",
                "connection.conn-b.protocol=rdp",
                "connection.conn-b.parameter.hostname=synthetic-b.invalid",
                "connection.conn-b.parameter.port=3390",
                "connection.conn-b.parameter.username=operator-b",
                "connection.conn-b.parameter.password=secret-b",
                "connection.conn-b.parameter.security=nla",
                "",
            )
        ),
        encoding="iso-8859-1",
    )
    inventory = load_catalog_inventory(path)
    assert inventory.connection_ids == ("conn-a", "conn-b")
    assert inventory.records["conn-a"].protocol == "rdp"
    assert "secret-a" not in repr(inventory)


@pytest.mark.parametrize(
    "content,reason",
    [
        ("connection.conn-a.protocol=rdp\nconnection.conn-a.protocol=rdp\n", "CATALOG_DUPLICATE"),
        ("connection.conn-a.protocol=ssh\n", "CATALOG_PROTOCOL_INVALID"),
        (
            "connection.conn-a.protocol=rdp\nconnection.conn-a.parameter.port=0\n",
            "CATALOG_RDP_PARAMETER_MISSING",
        ),
    ],
)
def test_catalog_inventory_fails_closed_for_invalid_records(
    tmp_path: Path, content: str, reason: str
) -> None:
    from app.catalog_inventory import load_catalog_inventory

    path = tmp_path / "invalid.properties"
    path.write_text(content, encoding="iso-8859-1")
    with pytest.raises(CatalogError, match=reason):
        load_catalog_inventory(path)


def test_catalog_inventory_rejects_orphan_connection_ids(tmp_path: Path) -> None:
    from app.catalog_inventory import load_catalog_inventory, validate_catalog_bindings

    path = tmp_path / "orphan.properties"
    path.write_text(
        "connection.conn-a.protocol=rdp\n"
        "connection.conn-a.parameter.hostname=synthetic.invalid\n"
        "connection.conn-a.parameter.port=3389\n"
        "connection.conn-a.parameter.username=operator\n"
        "connection.conn-a.parameter.password=secret\n"
        "connection.conn-a.parameter.security=nla\n",
        encoding="iso-8859-1",
    )
    inventory = load_catalog_inventory(path)
    with pytest.raises(CatalogError, match="CATALOG_ORPHAN_CONNECTION"):
        validate_catalog_bindings(inventory, expected_connection_ids={"conn-b"})


def _load_generator():
    path = (
        Path(__file__).resolve().parents[2]
        / "deploy"
        / "p2-003"
        / "scripts"
        / "p2-003e-generate-catalog.py"
    )
    spec = importlib.util.spec_from_file_location("fe009_catalog_generator", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_catalog_generator_upsert_is_atomic_and_preserves_existing_record(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    from runtime_release.asset_store import AssetStore
    store = AssetStore("test", parent=tmp_path / "store")
    store.initialize()
    generator = _load_generator()
    output = tmp_path / "catalog.properties"
    first = generator.CatalogRecord(
        connection_id="conn-a",
        hostname="synthetic-a.invalid",
        port="3389",
        username="operator-a",
        password="secret-a",
        domain=None,
        ignore_certificate=False,
    )
    second = generator.CatalogRecord(
        connection_id="conn-b",
        hostname="synthetic-b.invalid",
        port="3390",
        username="operator-b",
        password="secret-b",
        domain=None,
        ignore_certificate=False,
    )
    generator.write_catalog(output, [first], mode="create", store=store)
    generator.write_catalog(output, [second], mode="upsert", store=store)
    rendered = output.read_text(encoding="iso-8859-1")
    assert "connection.conn-a.protocol=rdp" in rendered
    assert "connection.conn-b.protocol=rdp" in rendered
    assert "secret-a" not in rendered and "secret-b" not in rendered
    assert b"secret-a" in store.base_record(output.read_bytes(), "conn-a", sealed=True)
    assert b"secret-b" in store.base_record(output.read_bytes(), "conn-b", sealed=True)
    if os.name != "nt":
        assert output.stat().st_mode & 0o077 == 0
