import json
import os
import re
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import certifi

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.c2_producer import produce, revoke
from runtime_release.c2_config import (
    KEYS,
    JSON_KEY,
    ENABLED_KEY,
    validate_proof,
    project_compose,
    validate_render,
)
from runtime_release.c2_shared import source
from runtime_release.config import (
    ConfigRevision,
    import_actual,
    create_plan,
    render_env,
    parse_env,
)
from runtime_release.core import ReleaseError, sha256
from test_runtime_release_config import SOURCE, actual_values, role_snapshots, Resolver


def input_files(tmp_path):
    catalog = tmp_path / "catalog.properties"
    catalog.write_text(
        "".join(
            "connection." + cid + "." + k + "=" + v + "\n"
            for cid in ["bound", "new"]
            for k, v in {
                "protocol": "rdp",
                "parameter.hostname": "synthetic.invalid",
                "parameter.port": "3389",
                "parameter.username": "synthetic-user",
                "parameter.password": "synthetic-password",
                "parameter.security": "nla",
            }.items()
        )
    )
    catalog.chmod(0o600)
    declarations = tmp_path / "approval.json"
    declarations.write_text(
        json.dumps(
            {
                "version": 1,
                "approval": "EXPLICIT_HOST_C2",
                "declarations": [
                    {
                        "provider": "primary",
                        "proxmox_node": "synthetic-node",
                        "proxmox_vm_id": 901,
                        "connection_id": "new",
                        "certificate_policy": "STRICT",
                    }
                ],
            }
        )
    )
    declarations.chmod(0o600)
    return catalog, declarations


class Reader:
    root = Path("/synthetic/runtime")
    project = "synthetic"

    def __init__(self, path):
        self.path = path
        self.loaded_ok = True
        self.consumed = False
        token = path.parent / "synthetic-pve-token"
        token.write_text("synthetic-token-only")
        token.chmod(0o600)
        ca = path.parent / "public-test-ca.pem"
        blocks = re.findall(
            rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
            Path(certifi.where()).read_bytes(),
            re.S,
        )
        assert blocks
        ca.write_bytes(blocks[0] + b"\n")
        ca.chmod(0o644)
        self.provider_values = {
            "APP_PROXMOX_API_BASE_URL": "https://synthetic.invalid/api2/json",
            "PROXMOX_API_TOKEN_FILE": str(token),
            "PROXMOX_CA_CERT_HOST_PATH": str(ca),
            "APP_MYSQL_DATABASE": "app_actual",
            "APP_MYSQL_USER": "app_user",
            "APP_MYSQL_VOLUME_NAME": "synthetic-app-volume",
        }

    def bindings(self):
        rows = [
            {
                "proxmox_node": "bound-node",
                "proxmox_vm_id": 900,
                "guacamole_connection_id": "bound",
            }
        ]
        if self.consumed:
            rows.append(
                {
                    "proxmox_node": "synthetic-node",
                    "proxmox_vm_id": 901,
                    "guacamole_connection_id": "new",
                }
            )
        return rows, {
            "c2_database_identity": {
                "server_uuid": "synthetic-server",
                "database": "app_actual",
                "user": "app_user",
            },
            "Id": "a" * 64,
            "Image": "sha256:" + "b" * 64,
            "Config": {
                "Env": ["APP_PROXMOX_API_BASE_URL=https://synthetic.invalid/api2/json"]
            },
        }

    def loaded_catalog(self):
        return (sha256(self.path.read_bytes()) if self.loaded_ok else "0" * 64), {
            "id": "c" * 64,
            "image_id": "d" * 64,
        }


@pytest.mark.skipif(
    os.name != "posix",
    reason="Native root-owned publication/directory fsync is verified on Linux",
)
def test_real_producer_to_revision_plan_env_import_and_consumed_D(tmp_path):
    catalog, approval = input_files(tmp_path)
    reader = Reader(catalog)
    result = produce(
        reader=reader,
        catalog_path=catalog,
        declarations_path=approval,
        output=tmp_path / "out",
        environment="synthetic",
        version_root=Path(SOURCE.version_root),
        source_commit=SOURCE.source_commit,
        state="ACTIVE",
        provider_values=reader.provider_values,
    )
    values = json.loads(Path(result["output_path"]).read_text())
    assert set(values) == set(KEYS)
    assert (
        "synthetic-password" not in values[JSON_KEY]
        and "hostname" not in values[JSON_KEY]
    )
    validate_proof(
        {**values, **reader.provider_values},
        environment="synthetic",
        version_root=SOURCE.version_root,
        source_commit=SOURCE.source_commit,
    )
    for key in (
        "APP_PROXMOX_API_BASE_URL",
        "APP_MYSQL_DATABASE",
        "APP_MYSQL_USER",
        "APP_MYSQL_VOLUME_NAME",
    ):
        changed = {**values, **reader.provider_values}
        changed[key] += "-changed"
        with pytest.raises(ReleaseError):
            validate_proof(changed, version_root=SOURCE.version_root)
    with pytest.raises(ReleaseError):
        validate_proof(
            {**values, **reader.provider_values},
            version_root=SOURCE.version_root,
            pve_host_mapping={"synthetic.invalid": "192.0.2.1"},
        )
    token = Path(reader.provider_values["PROXMOX_API_TOKEN_FILE"])
    old_token = token.read_bytes()
    token.write_bytes(old_token + b"-changed")
    with pytest.raises(ReleaseError):
        validate_proof(
            {**values, **reader.provider_values}, version_root=SOURCE.version_root
        )
    token.write_bytes(old_token)
    base = ConfigRevision.from_draft(
        "base",
        import_actual(
            {**actual_values(), **reader.provider_values},
            environment="synthetic",
            source=SOURCE,
            role_values=role_snapshots(actual=True),
        ),
    )
    target = ConfigRevision.from_values(
        "target",
        "synthetic",
        SOURCE,
        {**base.values, **values},
        role_values=base.role_values,
        capability_rules=base.capability_rules,
    )
    assert target.fingerprint != base.fingerprint
    assert create_plan(base, target, allowed_fields=KEYS).allowed_fields == tuple(
        sorted(KEYS)
    )
    env = render_env(target, capability_resolver=Resolver())
    readback = parse_env(env)
    assert readback[JSON_KEY] == values[JSON_KEY] and readback[ENABLED_KEY] == "true"
    inherited = ConfigRevision.from_draft(
        "again",
        import_actual(
            {**readback},
            environment="synthetic",
            source=SOURCE,
            role_values=target.role_values,
        ),
    )
    assert inherited.values[JSON_KEY] == values[JSON_KEY]
    reader.consumed = True
    again = produce(
        reader=reader,
        catalog_path=catalog,
        declarations_path=approval,
        output=tmp_path / "out2",
        environment="synthetic",
        version_root=Path(SOURCE.version_root),
        source_commit=SOURCE.source_commit,
        state="STAGED",
        provider_values=reader.provider_values,
    )
    assert json.loads(Path(again["output_path"]).read_text())[ENABLED_KEY] == "false"


def test_explicit_D_is_required_and_loaded_file_mismatch_never_activates(tmp_path):
    catalog, approval = input_files(tmp_path)
    reader = Reader(catalog)
    reader.loaded_ok = False
    with pytest.raises(ReleaseError):
        produce(
            reader=reader,
            catalog_path=catalog,
            declarations_path=approval,
            output=tmp_path / "bad",
            environment="synthetic",
            version_root=tmp_path,
            source_commit="f" * 40,
            state="ACTIVE",
            provider_values=reader.provider_values,
        )
    assert not (tmp_path / "bad").exists()
    approval.write_text(
        json.dumps({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": []})
    )
    approval.chmod(0o600)
    with pytest.raises(ReleaseError):
        produce(
            reader=reader,
            catalog_path=catalog,
            declarations_path=approval,
            output=tmp_path / "bad2",
            environment="synthetic",
            version_root=tmp_path,
            source_commit="f" * 40,
            state="STAGED",
            provider_values=reader.provider_values,
        )


def test_optional_role_projection_and_readback_rejects_cross_role_or_tampering():
    raw = source.canonical(
        {
            "version": 1,
            "state": "STAGED",
            "source_version_marker": str(uuid4()),
            "declarations": [],
        }
    ).decode()
    values = {JSON_KEY: raw, ENABLED_KEY: "false"}
    text = "services:\n" + "".join(
        "  " + role + ":\n    environment:\n      OLD: value\n"
        for role in (
            "api",
            "p2-003e-readiness",
            "p2-003e-readiness-gate",
            "revoke-worker",
        )
    )
    rendered = project_compose(text, values)
    assert (
        rendered.count("      " + JSON_KEY + ":") == 3
        and rendered.count("      " + ENABLED_KEY + ":") == 1
    )
    assert project_compose(text, {}) == text
    services = {
        r: {
            "environment": {
                JSON_KEY: raw,
                **({ENABLED_KEY: "false"} if r == "api" else {}),
            }
        }
        for r in ("api", "p2-003e-readiness", "p2-003e-readiness-gate")
    }
    validate_render({"services": services}, values)
    services["revoke-worker"] = {"environment": {JSON_KEY: raw}}
    with pytest.raises(ReleaseError):
        validate_render({"services": services}, values)


@pytest.mark.parametrize("mutation", ["state", "policy", "duplicate", "oversized"])
def test_malformed_source_projection_is_a_fixed_closed_failure(mutation):
    value = {
        "version": 1,
        "state": "ACTIVE",
        "source_version_marker": str(uuid4()),
        "declarations": [
            {
                "provider": "primary",
                "proxmox_node": "synthetic",
                "proxmox_vm_id": 901,
                "connection_id": "new",
                "certificate_policy": "STRICT",
            }
        ],
    }
    if mutation == "state":
        value["state"] = []
    elif mutation == "policy":
        value["declarations"][0]["certificate_policy"] = []
    elif mutation == "duplicate":
        value["declarations"] *= 2
    else:
        value["declarations"][0]["connection_id"] = "x" * 65536
    with pytest.raises(source.SourceError):
        source.parse_source(json.dumps(value))


@pytest.mark.skipif(
    os.name != "posix",
    reason="Native root-owned publication/directory fsync is verified on Linux",
)
def test_withdrawal_is_fail_closed_and_no_catalog_read_required(tmp_path):
    result = revoke(tmp_path / "withdraw")
    values = json.loads(Path(result["output_path"]).read_text())
    assert values[JSON_KEY] == "" and values[ENABLED_KEY] == "false"
    validate_proof(values)
