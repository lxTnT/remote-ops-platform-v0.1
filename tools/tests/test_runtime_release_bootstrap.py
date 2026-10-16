"""Actual sealed bash bootstrap, with synthetic package/registry/Docker facts."""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4

import certifi
import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import test_runtime_release_material as materials
from test_runtime_release_config import actual_values, role_snapshots
from runtime_release.application import RuntimeApplication
from runtime_release.config import (
    ConfigRevision,
    CurrentConfigStore,
    SourceIdentity,
    import_actual,
    _render_env_text,
)
from runtime_release.core import canonical_bytes, sha256
from runtime_release.material import _RUNTIME_RELEASE_FILES, prepare_release


def bootstrap_modules():
    raw = (Path(__file__).parents[2] / "deploy/p2-003/scripts/remoteops").read_text()
    tree = ast.parse(raw.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0])
    node = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "runtime_modules" for t in n.targets
        )
    )
    return ast.literal_eval(node.value)


def test_fixed_bootstrap_material_and_receiver_closures_agree():
    expected = {Path(x).stem for x in _RUNTIME_RELEASE_FILES}
    assert set(bootstrap_modules()) == expected and len(bootstrap_modules()) == len(
        expected
    )
    receiver = (
        Path(__file__).parents[2] / "tools/validate-delivery-package.ps1"
    ).read_text()
    assert (
        set(re.findall(r"'scripts/runtime_release/([a-z0-9_]+)\.py'", receiver))
        == expected
    )


@pytest.fixture
def package(tmp_path):
    if os.name != "posix" or os.geteuid() != 0:
        pytest.skip("Real bash/root ownership bootstrap runs in isolated Linux")
    fixture = materials.MaterialTests()
    fixture.setUp(migration_heads=("20261016_0025", "0003_fe01221_event_contract"))
    try:
        root = tmp_path / "package"
        with patch("runtime_release.material.fsync_directory"):
            material = prepare_release(
                fixture.native,
                output_root=root,
                source_commit=materials.SOURCE,
                version="v2.0.0-rc.1",
                source_root=fixture.source_root,
                change_notes="synthetic package\n",
            )
        registry = tmp_path / "registry"
        registry.mkdir(mode=0o700)
        inputs = tmp_path / "private"
        inputs.mkdir(mode=0o700)
        tools = tmp_path / "tools"
        tools.mkdir(mode=0o700)
        values = actual_values()
        values.update(
            COMPOSE_PROJECT_NAME="synthetic",
            APP_PROXMOX_BACKGROUND_REFRESH_ENABLED="false",
            APP_PROXMOX_API_BASE_URL="https://synthetic.invalid/api2/json",
            PROXMOX_API_TOKEN_FILE=str(inputs / "token"),
            PROXMOX_CA_CERT_HOST_PATH=str(inputs / "ca.pem"),
            GUACAMOLE_CONNECTION_CATALOG_HOST_PATH=str(inputs / "catalog.properties"),
        )
        (inputs / "token").write_text("synthetic-public-test-token")
        (inputs / "token").chmod(0o600)
        ca = re.search(
            rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
            Path(certifi.where()).read_bytes(),
            re.S,
        )[0]
        (inputs / "ca.pem").write_bytes(ca + b"\n")
        (inputs / "ca.pem").chmod(0o600)
        (inputs / "catalog.properties").write_text(
            "".join(
                "connection.bound." + key + "=" + value + "\n"
                for key, value in {
                    "protocol": "rdp",
                    "parameter.hostname": "synthetic.invalid",
                    "parameter.port": "3389",
                    "parameter.username": "synthetic-user",
                    "parameter.password": "synthetic-not-a-real-password",
                    "parameter.security": "nla",
                }.items()
            )
        )
        (inputs / "catalog.properties").chmod(0o600)
        app = RuntimeApplication(registry, "synthetic", root)
        values.update(app._material_config_fields(material.version_record, root))
        identity = SourceIdentity(
            str(root),
            materials.SOURCE,
            sha256(canonical_bytes(material.version_record)),
        )
        revision = ConfigRevision.from_draft(
            "base",
            import_actual(
                values,
                environment="synthetic",
                source=identity,
                role_values=role_snapshots(actual=True),
            ),
        )
        store = CurrentConfigStore(registry / "synthetic", environment="synthetic")
        store.root.mkdir(mode=0o700)
        store.bootstrap(revision)
        env = _render_env_text(values).encode()
        compose = b"services: {}\n"
        (root / ".env").write_bytes(env)
        (root / "docker-compose.yml").write_bytes(compose)
        for p in [root / ".env", root / "docker-compose.yml"]:
            p.chmod(0o600)
        (root / "config").mkdir(mode=0o700)
        configured = {
            "status": "CONFIGURED",
            "target_revision": "base",
            "source_commit": materials.SOURCE,
            "version_root": str(root),
            "revision_fingerprint": revision.fingerprint,
            "env_sha256": sha256(env),
            "compose_sha256": sha256(compose),
            "base_revision": "base",
        }
        (root / "config/CONFIGURED.json").write_bytes(canonical_bytes(configured))
        (root / "config/CONFIGURED.json").chmod(0o600)
        descriptor = {
            "python": str(Path(sys.executable).resolve()),
            "path": [
                str(tools),
                str(Path(sys.executable).resolve().parent),
                "/usr/bin",
            ],
        }
        (store.root / "host-runtime.json").write_bytes(canonical_bytes(descriptor))
        (store.root / "host-runtime.json").chmod(0o600)
        facts = {
            "api": {
                "Id": "a" * 64,
                "Image": "sha256:" + "b" * 64,
                "State": {"Running": True},
                "Config": {
                    "Labels": {
                        "com.docker.compose.project": "synthetic",
                        "com.docker.compose.service": "api",
                        "com.docker.compose.project.working_dir": str(root),
                        "org.opencontainers.image.revision": materials.SOURCE,
                    },
                    "Env": [
                        "APP_PROXMOX_API_BASE_URL="
                        + values["APP_PROXMOX_API_BASE_URL"],
                        "APP_PROXMOX_CA_CERT_FILE=/run/secrets/proxmox_ca_bundle.crt",
                    ],
                },
            },
            "database": {
                "bindings": [
                    {
                        "proxmox_node": "synthetic-node",
                        "proxmox_vm_id": 901,
                        "guacamole_connection_id": "bound",
                    }
                ],
                "database_identity": {
                    "server_uuid": "synthetic-server",
                    "database": values["APP_MYSQL_DATABASE"],
                    "user": values["APP_MYSQL_USER"],
                },
            },
        }
        (tools / "facts.json").write_bytes(canonical_bytes(facts))
        docker = tools / "docker"
        docker.write_text(
            "#!"
            + str(Path(sys.executable).resolve())
            + "\nimport json,sys\nfrom pathlib import Path\nf=json.loads(Path(__file__).with_name('facts.json').read_text());a=sys.argv[1:]\nif a[0]=='ps':print(f['api']['Id'])\nelif a[0]=='inspect':print(json.dumps([f['api']]))\nelif a[0]=='exec':sys.stdin.read();print(json.dumps(f['database']))\nelse:raise SystemExit('UNEXPECTED_SYNTHETIC_DOCKER_EFFECT')\n"
        )
        docker.chmod(0o755)
        subprocess.run([str(docker), "ps"], check=True, capture_output=True)
        approval = inputs / "D.json"
        approval.write_bytes(
            canonical_bytes(
                {"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": []}
            )
        )
        approval.chmod(0o600)

        def command(*args):
            return subprocess.run(
                [
                    "/bin/bash",
                    str(root / "scripts/remoteops"),
                    "--registry-root",
                    str(registry),
                    "--environment",
                    "synthetic",
                    "--version-directory",
                    str(root),
                    *args,
                ],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": str(tools) + ":/usr/local/bin:/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                timeout=90,
            )

        yield NS(
            root=root,
            inputs=inputs,
            registry=registry,
            store=store,
            command=command,
            revision=revision,
            values=values,
            approval=approval,
        )
    finally:
        fixture.doCleanups()


def test_real_wrapper_default_factory_c2_producer_and_config_import(package):
    p = package
    out = p.inputs / "staged"
    produced = p.command(
        "registration-source",
        "prepare",
        "--declarations",
        str(p.approval),
        "--state",
        "STAGED",
        "--output",
        str(out),
    )
    assert produced.returncode == 0, produced.stderr
    projection = json.loads(
        json.loads((out / "config-values.json").read_text())[
            "APP_REGISTRATION_SOURCE_JSON"
        ]
    )
    assert projection["state"] == "STAGED" and projection["declarations"] == []
    snapshot = p.inputs / "snapshot.json"
    snapshot.write_bytes(
        canonical_bytes(
            {
                "environment": "synthetic",
                "source": p.revision.source.to_mapping(),
                "values": p.values,
                "role_values": {
                    k: v.to_mapping() for k, v in p.revision.role_values.items()
                },
            }
        )
    )
    snapshot.chmod(0o600)
    imported = p.command(
        "config",
        "import",
        "--snapshot",
        str(snapshot),
        "--revision",
        "staged",
        "--registration-source",
        str(out / "config-values.json"),
    )
    assert imported.returncode == 0, imported.stderr
    assert p.store.read_revision("staged").values["APP_REGISTRATION_ENABLED"] == "false"
    assert p.store.current().revision == "base"


def test_real_wrapper_continuation_consumer_reaches_approval_guard(package):
    bad = package.inputs / "bad-approval.json"
    bad.write_text("{}")
    bad.chmod(0o600)
    result = package.command("config", "continue", "--approval", str(bad))
    assert (
        result.returncode != 0
        and "CONFIG_CONTINUATION_APPROVAL_INVALID" in result.stderr
    )
    assert "OPERATION_INTERNAL_ERROR" not in result.stderr


def test_real_wrapper_same_head_plan_uses_original_source_verifier(package):
    output = package.inputs / "deploy-plan.json"
    result = package.command(
        "deploy",
        "plan",
        "--target-revision",
        "base",
        "--services",
        "api",
        "--output",
        str(output),
    )
    assert result.returncode == 0, result.stderr
    plan = json.loads(output.read_text())["operation_plan"]
    assert (
        plan["source_commit"] == materials.SOURCE
        and "schema_transition" not in plan["metadata"]
    )


def test_real_wrapper_transition_native_lazy_consumers_resume_completed_fixture(
    package,
):
    op = str(uuid4())
    # Completed synthetic journal is an import/dispatch boundary, not migration evidence.
    plan = {
        "operation_id": op,
        "kind": "deploy",
        "environment": "synthetic",
        "project": "synthetic",
        "target_revision": "base",
        "version_root": str(package.root),
        "source_commit": materials.SOURCE,
        "services": ["api"],
        "need_drain": [],
        "metadata": {"schema_transition": {"version": 1}},
    }
    journal = package.store.root / "journal"
    journal.mkdir(mode=0o700)
    path = journal / (op + ".json")
    path.write_bytes(
        canonical_bytes(
            {
                "version": 1,
                "operation_id": op,
                "kind": "deploy",
                "environment": "synthetic",
                "status": "COMPLETE",
                "phase": "COMMITTED",
                "schema_phase": "COMMITTED",
                "plan": plan,
            }
        )
    )
    path.chmod(0o600)
    result = package.command("deploy", "resume", "--operation-id", op)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "COMPLETE"


@pytest.mark.parametrize("module", [Path(x).stem for x in _RUNTIME_RELEASE_FILES])
def test_real_wrapper_rejects_every_missing_registered_module(package, module):
    (package.root / "scripts/runtime_release" / (module + ".py")).unlink()
    result = package.command(
        "registration-source",
        "prepare",
        "--declarations",
        str(package.approval),
        "--state",
        "STAGED",
        "--output",
        str(package.inputs / "unused"),
    )
    assert result.returncode != 0 and "BOOTSTRAP_INPUT_INVALID" in result.stderr


@pytest.mark.parametrize(
    "fault", ["not-in-manifest", "tamper", "group-write", "hardlink", "symlink"]
)
def test_real_wrapper_new_shared_parser_trust_failures(package, fault):
    root = package.root
    p = root / "scripts/runtime_release/registration_source.py"
    if fault == "not-in-manifest":
        m = root / "MANIFEST-SHA256.txt"
        m.write_bytes(
            b"\n".join(
                x
                for x in m.read_bytes().splitlines()
                if not x.endswith(b"  scripts/runtime_release/registration_source.py")
            )
            + b"\n"
        )
    elif fault == "tamper":
        p.write_bytes(p.read_bytes() + b"\n# changed\n")
    elif fault == "group-write":
        p.chmod(0o666)
    elif fault == "hardlink":
        os.link(p, package.inputs / "parser-link")
    else:
        payload = package.inputs / "parser.py"
        p.rename(payload)
        p.symlink_to(payload)
    result = package.command(
        "registration-source",
        "prepare",
        "--declarations",
        str(package.approval),
        "--state",
        "STAGED",
        "--output",
        str(package.inputs / "unused"),
    )
    assert result.returncode != 0 and "BOOTSTRAP_INPUT_INVALID" in result.stderr


def test_real_wrapper_rejects_unknown_runtime_even_if_file_is_manifested(package):
    root = package.root
    cli = root / "scripts/runtime_release/cli.py"
    unknown = root / "scripts/runtime_release/unknown_runtime.py"
    unknown.write_text('raise AssertionError("MUST_NOT_RUN")\n')
    cli.write_text("def main():\n import runtime_release.unknown_runtime\n return 0\n")
    # Deliberately fault a synthetic signed-input boundary: registration must still be fixed.
    manifest = root / "MANIFEST-SHA256.txt"
    rows = {
        name: digest
        for digest, name in (
            x.split("  ", 1) for x in manifest.read_text().splitlines() if x
        )
    }
    for p in [cli, unknown]:
        rows[p.relative_to(root).as_posix()] = hashlib.sha256(
            p.read_bytes()
        ).hexdigest()
    manifest.write_text(
        "".join(digest + "  " + name + "\n" for name, digest in sorted(rows.items()))
    )
    result = package.command("status")
    assert result.returncode != 0 and "unregistered runtime dependency" in result.stderr
    assert "MUST_NOT_RUN" not in result.stderr
