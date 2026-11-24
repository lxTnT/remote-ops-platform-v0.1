"""D-122 isolated Linux positive chain.

The test runs the public CLI in a disposable Linux boundary. Docker and SQL
answers come from the private process-boundary daemon prepared by the existing
FullDefaultReader fixture. No image is built or loaded and no company path is
used. A temporary bootstrap patches only the PM-authorized synthetic plan
digest for the old 9f7/F2 fixture before invoking the unchanged public
remoteops.py entrypoint; it does not patch the runtime, effect adapter, or
return values.
"""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release import legacy
from runtime_release.application import RuntimeApplication
from runtime_release.cli import main
from runtime_release.config import (
    CONTROLLED_CAPABILITY_KEY,
    CapabilityObservation,
    ConfigRevision,
    SourceIdentity,
    SubprocessComposeRenderer,
    build_compose_render,
    parse_env,
    project_generated_material_role_expectations,
)
from runtime_release.core import canonical_bytes, file_identity, sha256
from runtime_release.material import prepare_release
from runtime_release.operations import OperationError, validate_supersession_link

import test_runtime_release_default_actual as defaults
import test_runtime_release_migration_d117_public as d117  # noqa: F401
import test_runtime_release_migration_d119_public as d119  # noqa: F401
import test_runtime_release_material as materials


NEW_SOURCE = "2" * 40
OLD_OPERATION = legacy.D122_OPERATION_ID
CHILD_OPERATION = "22222222-2222-2222-2222-222222222222"
OLD_REVISION = "d122-old-f2"
NEW_REVISION = "d122-rc5"


def write_json(path: Path, value: object, *, mode: int = 0o600) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(canonical_bytes(value))
    path.chmod(mode)


def make_material(owner: unittest.TestCase, source: str, version: str):
    fixture = materials.MaterialTests()
    with patch.object(materials, "SOURCE", source):
        fixture.setUp(migration_heads=("20261003_0024", "0003_fe01221_event_contract"))
    owner.addCleanup(fixture.doCleanups)
    manifest_path = fixture.native / "MANIFEST.json"
    rows = json.loads(manifest_path.read_bytes())
    for row in rows:
        if source == legacy.F2_SOURCE and row['image'].startswith('remote-ops/api:'):
            row['image_id'] = 'sha256:ebd07cee1528bc6aa05bbacaf0b8e5d0f09bf61c11d268e42639e9a0e58471b9'
        if source == legacy.F2_SOURCE and row['image'].startswith('remote-ops/gateway:'):
            row['image_id'] = 'sha256:dfeeebb62f9eeda7fbedfa818db09a6e2b81d411e4d1ce900d8b7e482a979725'
        row.update(
            source_commit=source,
            build_mode="online" if row["image"].startswith("remote-ops/") else "official",
            repo_digest=row["image"] + "@sha256:" + "3" * 64,
            baseline_image_id="",
            baseline_original_revision="",
            baseline_reference="",
        )
    raw = (json.dumps(rows, indent=2) + "\n").encode()
    manifest_path.write_bytes(raw)
    (fixture.native / "MANIFEST.sha256").write_bytes(
        (sha256(raw) + "  MANIFEST.json\n").encode()
    )
    from runtime_release_native_fixture import install_native_receipts

    fixture.record_source = source
    install_native_receipts(fixture)
    target = fixture.root / "target"
    prepare_release(
        fixture.native,
        output_root=target,
        source_commit=source,
        version=version,
        source_root=fixture.source_root,
        change_notes="Synthetic D-122 isolated supersession candidate.\n",
    )
    return fixture, target


def role_rows(rows: dict[str, dict]) -> dict[str, dict]:
    return {
        row["Config"]["Labels"]["com.docker.compose.service"]: row
        for row in rows.values()
    }


def state_projection(row: dict) -> dict:
    state = row["State"]
    return {
        "status": state.get("Status"),
        "running": state.get("Running"),
        "pid": state.get("Pid"),
        "paused": state.get("Paused", False),
        "restarting": state.get("Restarting", False),
    }


@unittest.skipUnless(
    os.name == "posix"
    and os.environ.get("REMOTEOPS_TEST_COMPOSE")
    and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-04K"
    and Path("/tool-input/legacy-static").is_dir()
    and Path("/tool-input/f2-source/tools/runtime_release/legacy.py").is_file(),
    "requires the authorized isolated Linux D-122 inputs and fake Compose boundary",
)
class D122SupersessionLinuxTests(unittest.TestCase):
    """Public CLI through config, locks, parent-FD, effects and publication."""

    def test_public_cli_complete_positive_chain(self) -> None:
        full = defaults.FullDefaultReaderLinuxTests(
            "test_default_reader_sample_and_cli_register_on"
        )
        self.addCleanup(full.doCleanups)
        private = tempfile.TemporaryDirectory(prefix='d122-host-inputs-')
        self.addCleanup(private.cleanup)
        host = Path(private.name)
        browser = host / 'browser.conf'
        browser.write_bytes((Path(__file__).parents[2] / 'deploy/p2-003/nginx/remote-ops-p2-003-http.conf.template').read_bytes())
        fixture_key = host / 'internal.key'
        fixture_cert = host / 'internal.crt'
        subprocess.run(['/usr/bin/openssl','req','-x509','-newkey','rsa:2048','-nodes',
            '-keyout',str(fixture_key),'-out',str(fixture_cert),'-days','1','-subj','/CN=synthetic-internal',
            '-addext','subjectAltName=DNS:api,DNS:gateway'],check=True,capture_output=True)
        import test_runtime_release_config as config_fixture
        original_values = config_fixture.actual_values
        def fixture_values(*args, **kwargs):
            values = original_values(*args, **kwargs)
            values['BROWSER_NGINX_CONFIG_FILE'] = str(browser)
            values['APP_CORS_ORIGINS'] = '["http://127.0.0.1"]'
            values['GATEWAY_BROWSER_ALLOWED_ORIGINS'] = '["http://127.0.0.1"]'
            values['GATEWAY_GUACAMOLE_BROWSER_ORIGIN'] = 'http://127.0.0.1'
            return values
        original_stage = defaults.FullDefaultReaderLinuxTests._ensure_rendered_inputs
        original_renderable = defaults.FullDefaultReaderLinuxTests._make_renderable_values
        def renderable(root, values):
            result = original_renderable(root, values)
            result['BROWSER_NGINX_CONFIG_FILE'] = str(browser)
            return result
        def stage(root, values):
            original_stage(root, values)
            for name in ('APP_GATEWAY_KEY_FILE','APP_CONTROL_KEY_FILE','APP_EVENT_KEY_FILE','GATEWAY_EXTENSION_KEY_FILE'):
                key_path = Path(values[name])
                key_path = key_path if key_path.is_absolute() else root / key_path
                key_path.write_bytes(('synthetic-direction-'+name).encode());key_path.chmod(0o600)
            for role in ('API', 'GATEWAY'):
                cert = Path(values[role+'_TLS_CERT_FILE'])
                key = Path(values[role+'_TLS_KEY_FILE'])
                ca = Path(values[role+'_TLS_CA_FILE'])
                cert = cert if cert.is_absolute() else root / cert
                key = key if key.is_absolute() else root / key
                ca = ca if ca.is_absolute() else root / ca
                cert.parent.mkdir(parents=True,exist_ok=True)
                key.parent.mkdir(parents=True,exist_ok=True)
                key.write_bytes(fixture_key.read_bytes());cert.write_bytes(fixture_cert.read_bytes())
                ca.write_bytes(cert.read_bytes());key.chmod(0o600);cert.chmod(0o600);ca.chmod(0o600)
        with patch.dict(os.environ, {"REMOTEOPS_TEST_ISOLATED": "GOV-V2-04C"}), \
             patch.object(config_fixture,'actual_values',fixture_values), \
             patch.object(defaults.FullDefaultReaderLinuxTests,'_make_renderable_values',staticmethod(renderable)), \
             patch.object(defaults.FullDefaultReaderLinuxTests,'_ensure_rendered_inputs',staticmethod(stage)):
            full._run_full(
                mode="ON",
                compatibility_structure=True,
                continuation=self._continue,
                registration_runner=self._register_with_complete_health,
            )

    @staticmethod
    def _register_with_complete_health(argv, out, err, facts):
        # Docker's real inspect health includes FailingStreak. Preserve that
        # shape at the external daemon seam used by the shared old fixture.
        protocol = facts['registry'].parent / 'docker-protocol.json'
        values = json.loads(protocol.read_bytes())
        for row in values['rows'].values():
            health = row['State'].get('Health')
            if isinstance(health, dict):
                if not health:
                    row['State'].pop('Health')
                else:
                    health.setdefault('FailingStreak', 0)
        protocol.write_bytes(canonical_bytes(values))
        return main(argv, stdout=out, stderr=err)

    def _continue(self, facts: dict) -> None:
        old_material, old_staged = make_material(self, legacy.F2_SOURCE, "v0.11.0-rc.4")
        new_material, new_staged = make_material(self, NEW_SOURCE, "v0.11.0-rc.5")
        old_root = Path("/opt/remote-ops-platform/v0.11.0-rc.4")
        new_root = Path("/opt/remote-ops-platform/v0.11.0-rc.5")
        if old_root.exists() or old_root.is_symlink() or new_root.exists() or new_root.is_symlink():
            self.skipTest("private D-122 /opt fixture roots are not empty")
        old_root.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        import shutil
        shutil.copytree(old_staged, old_root)
        shutil.copytree(new_staged, new_root)
        self.addCleanup(lambda: shutil.rmtree(old_root, ignore_errors=True))
        self.addCleanup(lambda: shutil.rmtree(new_root, ignore_errors=True))

        # Keep data image identities unchanged across the new candidate.
        old_manifest = {
            row["image"]: row["image_id"]
            for row in json.loads((old_root / "offline-images" / "MANIFEST.json").read_bytes())
        }
        new_manifest_path = new_root / "offline-images" / "MANIFEST.json"
        new_manifest = json.loads(new_manifest_path.read_bytes())
        retained_images = {
            "mysql:8.4",
            "mysql:8.0",
            "guacamole/guacamole:1.6.0",
            "guacamole/guacd:1.6.0",
        }
        for row in new_manifest:
            if row["image"] in retained_images and row["image"] in old_manifest:
                row["image_id"] = old_manifest[row["image"]]
        new_manifest_raw = (json.dumps(new_manifest, indent=2) + "\n").encode()
        new_manifest_path.write_bytes(new_manifest_raw)
        (new_root / "offline-images" / "MANIFEST.sha256").write_bytes(
            (sha256(new_manifest_raw) + "  MANIFEST.json\n").encode()
        )
        version_path = new_root / "VERSION.json"
        version = json.loads(version_path.read_bytes())
        version["image_manifest"]["sha256"] = sha256(new_manifest_raw)
        version_raw = canonical_bytes(version)
        version_path.write_bytes(version_raw)
        package_manifest = new_root / "MANIFEST-SHA256.txt"
        package_lines = [
            (
                sha256(new_manifest_raw) + "  offline-images/MANIFEST.json"
                if line.endswith("  offline-images/MANIFEST.json")
                else sha256((new_root / "offline-images" / "MANIFEST.sha256").read_bytes())
                + "  offline-images/MANIFEST.sha256"
                if line.endswith("  offline-images/MANIFEST.sha256")
                else sha256(version_raw) + "  VERSION.json"
                if line.endswith("  VERSION.json")
                else line
            )
            for line in package_manifest.read_text(encoding="ascii").splitlines()
        ]
        package_manifest.write_text("\n".join(package_lines) + "\n", encoding="ascii")

        registry = facts["registry"] / "synthetic"
        accepted = json.loads((registry / "legacy-acceptance.json").read_bytes())
        accepted_revision = json.loads(
            (registry / "revisions" / f"legacy-{accepted['operation_id']}.json").read_bytes()
        )
        snapshot = facts["root"] / "d122-old-snapshot.json"
        write_json(
            snapshot,
            {
                "environment": "synthetic",
                "source": accepted_revision["source"],
                "values": accepted["sample"]["values"],
                "role_values": accepted["sample"]["role_values"],
            },
        )

        def cli(*args: str, version_root: Path = old_root):
            out, err = io.StringIO(), io.StringIO()
            code = main(
                [
                    "--registry-root",
                    str(facts["registry"]),
                    "--environment",
                    "synthetic",
                    "--version-directory",
                    str(version_root),
                    *args,
                ],
                stdout=out,
                stderr=err,
            )
            self.assertEqual(code, 0, out.getvalue() + err.getvalue())
            return json.loads(out.getvalue())

        cli("config", "import", "--snapshot", str(snapshot), "--revision", OLD_REVISION)
        cli(
            "config",
            "prepare",
            "--target-revision",
            OLD_REVISION,
            "--operation-id",
            "33333333-3333-3333-3333-333333333333",
        )

        old_values = parse_env((old_root / ".env").read_text(encoding="utf-8"))
        renderer = SubprocessComposeRenderer(os.environ["REMOTEOPS_TEST_COMPOSE"])
        old_rendered = renderer.render_json(
            (old_root / "docker-compose.yml").read_text(encoding="utf-8"),
            old_values,
            project_directory=str(old_root),
        )
        full = defaults.FullDefaultReaderLinuxTests(
            "test_default_reader_sample_and_cli_register_on"
        )
        old_rows_raw, _unused_images, networks, _unused_ids = full._external_objects(
            old_rendered,
            old_root,
            old_values,
            old_root,
            mode="OFF_CREATED",
            role_roots={role: old_root for role in legacy.MIGRATION_ROLES},
            compatibility_structure=True,
        )
        old_rows = role_rows(old_rows_raw)
        for row in old_rows.values():
            row["Config"]["Labels"]["org.opencontainers.image.revision"] = legacy.F2_SOURCE
        for role in legacy.DATA_ROLES:
            old_rows[role]['State']['Health'] = {'Status':'healthy', 'FailingStreak':0}
        for role in ("api", "sync-worker", "gateway"):
            old_rows[role]["State"].update(
                Status="restarting", Running=True, Pid=17, Restarting=True, ExitCode=1, OOMKilled=False
            )
        for role in ("revoke-worker", "gateway-worker"):
            old_rows[role]["State"].update(
                Status="created", Running=False, Pid=0, ExitCode=0, OOMKilled=False
            )
        old_rows["proxmox-refresh-worker"]["State"].update(
            Status="created", Running=False, Pid=0, ExitCode=0, OOMKilled=False
        )

        # Compute the approved new render from the same material/config
        # primitives used by the production high-locked preparation helper.
        planning = RuntimeApplication(registry.parent, "synthetic", version_root=new_root)
        material = planning.material_verifier(new_root, expected_source=NEW_SOURCE)
        previous = planning.store.read_revision(OLD_REVISION)
        generated = planning._material_config_fields(material.version_record, new_root)
        target_source = SourceIdentity(
            str(new_root), NEW_SOURCE, sha256(canonical_bytes(material.version_record))
        )
        target_values = {**previous.values, **generated}
        target_roles = project_generated_material_role_expectations(
            previous.role_values,
            base_values=previous.values,
            target_values=target_values,
            base_source=previous.source,
            target_source=target_source,
        )
        target_revision = ConfigRevision.from_values(
            NEW_REVISION,
            "synthetic",
            target_source,
            target_values,
            parent_revision=previous.revision,
            role_values=target_roles,
            capability_rules=previous.capability_rules,
        )
        planning._ensure_renderer()
        capability = parse_env((old_root / ".env").read_text(encoding="utf-8"))[
            CONTROLLED_CAPABILITY_KEY
        ] == "true"

        class PreparedCapability:
            def resolve(self, **request):
                return CapabilityObservation(
                    CONTROLLED_CAPABILITY_KEY,
                    capability,
                    "inherit_active",
                    True,
                    request["source_commit"],
                    request["config_revision"],
                )

        rendered = build_compose_render(
            (new_root / "templates" / "docker-compose.yml").read_text(encoding="utf-8"),
            target_revision,
            renderer=planning.renderer,
            capability_resolver=PreparedCapability(),
        )
        env_bytes = rendered.env_text.encode("utf-8")
        compose_bytes = rendered.compose_text.encode("utf-8")
        target = {
            "revision": NEW_REVISION,
            "version_root": str(new_root),
            "source_commit": NEW_SOURCE,
            "project": old_values["COMPOSE_PROJECT_NAME"],
            "revision_fingerprint": target_revision.fingerprint,
            "env_sha256": sha256(env_bytes),
            "compose_sha256": sha256(compose_bytes),
            "material_sha256": sha256((new_root / "MANIFEST-SHA256.txt").read_bytes()),
        }
        self.assertFalse((new_root / ".env").exists())
        self.assertFalse((new_root / "config" / "CONFIGURED.json").exists())

        target_rows_raw, target_images, _target_networks, _target_ids = full._external_objects(
            rendered.compose_json,
            new_root,
            parse_env(rendered.env_text),
            new_root,
            mode="ON",
            role_roots={role: new_root for role in legacy.MIGRATION_ROLES},
            compatibility_structure=True,
        )
        target_rows_all = role_rows(target_rows_raw)
        for index, role in enumerate(legacy.MIGRATION_ROLES, start=0x80):
            target_rows_all[role]["Id"] = f"{index:064x}"
            target_rows_all[role]["Config"]["Labels"][
                "org.opencontainers.image.revision"
            ] = NEW_SOURCE
        target_rows = {
            role: target_rows_all[role]
            for role in (*legacy.WRITERS, "proxmox-refresh-worker")
        }
        images = {}
        for entry in json.loads((new_root / "offline-images" / "MANIFEST.json").read_bytes()):
            images[entry["image"]] = {
                "Id": entry["image_id"],
                "Config": {
                    "Env": [],
                    "Labels": {},
                    "Entrypoint": None,
                    "Cmd": None,
                    "User": "",
                },
            }
        images.update(target_images)

        rows = {row["Id"]: row for row in old_rows.values()}
        data_objects = {
            role: legacy.container_identity(old_rows[role]) for role in legacy.DATA_ROLES
        }
        writer_objects = {
            role: legacy.container_identity(old_rows[role]) for role in legacy.WRITERS
        }
        writer_states = {role: state_projection(old_rows[role]) for role in legacy.WRITERS}
        worker_object = legacy.container_identity(old_rows["proxmox-refresh-worker"])
        data_receipt = {
            "objects": data_objects,
            "locations": {
                role: {
                    "cid": old_rows[role]["Id"],
                    "network": next(iter(old_rows[role]["NetworkSettings"]["Networks"])),
                    "network_id": next(
                        iter(old_rows[role]["NetworkSettings"]["Networks"].values())
                    )["NetworkID"],
                    "host": next(
                        iter(old_rows[role]["NetworkSettings"]["Networks"].values())
                    )["IPAddress"],
                    "port": 3306,
                }
                for role in ("app-mysql", "gateway-db")
            },
            "databases": {
                "app-mysql": sha256(b"synthetic\tserver-uuid\n1\n"),
                "gateway-db": sha256(b"synthetic\tserver-uuid\n1\n"),
            },
        }
        old_plan = {
            "version": 1,
            "operation_id": OLD_OPERATION,
            "kind": "deploy",
            "environment": "synthetic",
            "project": old_values["COMPOSE_PROJECT_NAME"],
            "target_revision": OLD_REVISION,
            "version_root": str(old_root),
            "source_commit": legacy.F2_SOURCE,
            "services": list(legacy.MIGRATION_ROLES),
            "need_drain": ["pve"],
            "base_revision": accepted_revision["revision"],
            "active_revision": accepted_revision["revision"],
            "final_state": "preserve",
            "metadata": {
                "profile": "legacy-migrate",
                "previous_version_root": str(facts["runtime_root"]),
                "previous_source_commit": legacy.LEGACY_SOURCE,
                "target_env_sha256": sha256((old_root / ".env").read_bytes()),
                "target_compose_sha256": sha256(
                    (old_root / "docker-compose.yml").read_bytes()
                ),
            },
        }
        start_intent = {"roles": list(legacy.WRITERS), "target": "old-f2"}
        old_effects = {
            "stop-writers": {"state": "CONFIRMED", "receipt": {"preserved": True}},
            "recreate-data": {
                "state": "CONFIRMED",
                "returned": {"status": "UNKNOWN", "code": "SERVICE_ACTION_UNKNOWN"},
            },
            "stage-worker": {
                "state": "CONFIRMED",
                "receipt": {"object": worker_object},
            },
            "start-writers": {
                "state": "UNKNOWN",
                "intent": start_intent,
                "returned": {"status": "UNKNOWN", "code": "SERVICE_ACTION_UNKNOWN"},
            },
        }
        old_context = {
            "version": 1,
            "kind": "deploy",
            "operation_id": OLD_OPERATION,
            "environment": "synthetic",
            "project": old_values["COMPOSE_PROJECT_NAME"],
            "status": "UNKNOWN",
            "phase": "WORKER_STAGED",
            "migration_phase": "WORKER_STAGED",
            "plan": old_plan,
            "migration_effects": old_effects,
            "migration_baseline": copy.deepcopy(facts['sample']),
            "data_receipt": data_receipt,
            "database_gate_receipt": {key:True for key in ('backend_h','gateway_h','guac_auth','guac_schema')},
            "data_receipt_sha256": sha256(canonical_bytes(data_receipt)),
            "worker_staged_receipt": {"object": worker_object},
            "admission_before": True,
            "derivation_snapshot": {"source": legacy.F2_SOURCE, "version_root": str(old_root)},
            "effects_snapshot": copy.deepcopy(old_effects),
        }
        old_path = registry / "journal" / f"{OLD_OPERATION}.json"
        write_json(old_path, old_context)
        old_raw = old_path.read_bytes()

        startup_logs = {}
        startup_log_bindings = {}
        for role in legacy.D122_STARTUP_FAILURE_ROLES:
            log_path = facts["root"] / f"startup-{role}.log"
            log_raw = b"LAYOUT_PARENT_INVALID\n"
            log_path.write_bytes(log_raw)
            log_path.chmod(0o600)
            startup_logs[old_rows[role]["Id"]] = log_raw.decode("utf-8")
            startup_log_bindings[role] = {
                "sha256": sha256(log_raw),
                "identity": file_identity(log_path.lstat()),
                "path": str(log_path),
            }
        startup = {
            "current_conditions": {
                "active_business": False,
                "unfinished_transactions": 0,
                "sync_running": 0,
                "revoke_inflight": 0,
                "undelivered_outbox": 0,
                "pve_off": True,
            },
            "current_objects": {
                role: writer_objects[role] for role in legacy.D122_STARTUP_FAILURE_ROLES
            },
            "roles": {
                role: {
                    "code": "LAYOUT_PARENT_INVALID",
                    "before_service": True,
                    "running": False,
                    "pid": 0,
                    "old_image_id": writer_objects[role]["image_id"],
                    "old_source_commit": legacy.F2_SOURCE,
                    "before_state": writer_states[role],
                    "script_sha256": "3dece946d39d478b224744680900032fc434d759f3146ee8a7e0dfeef1730183",
                    "log_sha256": startup_log_bindings[role]["sha256"],
                    "log_identity": startup_log_bindings[role]["identity"],
                    "log_path": startup_log_bindings[role]["path"],
                }
                for role in legacy.D122_STARTUP_FAILURE_ROLES
            },
        }
        retained = {
            "receipt_sha256": sha256(canonical_bytes(data_receipt)),
            "objects": data_objects,
            "dependencies": {
                role: {
                    key: data_objects[role][key]
                    for key in (
                        "image_id",
                        "config_sha256",
                        "mounts",
                        "networks",
                        "source_commit",
                    )
                }
                for role in legacy.DATA_ROLES
            },
        }
        now = datetime.now(timezone.utc)
        approval = {
            "contract": legacy.SUPERSESSION_CONTRACT,
            "status": "APPROVED",
            "approved_by": "PM",
            "operation_id": OLD_OPERATION,
            "supersession_id": CHILD_OPERATION,
            "environment": "synthetic",
            "project": old_values["COMPOSE_PROJECT_NAME"],
            "old": {
                "plan": old_plan,
                "journal_sha256": sha256(old_raw),
                "journal_identity": file_identity(old_path.lstat()),
                "plan_sha256": sha256(canonical_bytes(old_plan)),
                "effects_sha256": sha256(canonical_bytes(old_effects)),
                "source_commit": legacy.F2_SOURCE,
                "version_root": str(old_root),
                "status": "UNKNOWN",
                "phase": "WORKER_STAGED",
                "start_effect": old_effects["start-writers"],
            },
            "current": {
                "data_receipt_sha256": retained["receipt_sha256"],
                "worker": worker_object,
                "writers": writer_objects,
                "writer_states": writer_states,
            },
            "retained_data": retained,
            "startup_boundary": startup,
            "target": target,
            "maintenance_window": {
                "status": "APPROVED",
                "contract": "GOV04",
                "exclusive": True,
                "environment": "synthetic",
                "project": old_values["COMPOSE_PROJECT_NAME"],
                "operation_id": CHILD_OPERATION,
                "target_source_commit": NEW_SOURCE,
                "target_version_root": str(new_root),
                "opens_at": (now - timedelta(minutes=2)).isoformat(),
                "expires_at": (now - timedelta(seconds=30)).isoformat(),
            },
        }
        approval_path = facts["root"] / "d122-approval.json"
        write_json(approval_path, approval)

        protocol_path = facts["protocol_path"]
        protocol = json.loads(protocol_path.read_bytes())
        protocol["rows"] = rows
        protocol["images"] = images
        protocol["networks"] = networks
        protocol["target_rows"] = target_rows
        protocol["worker_id"] = old_rows["proxmox-refresh-worker"]["Id"]
        protocol['status'] = defaults.FullDefaultReaderLinuxTests._status_output(
            old_rows['proxmox-refresh-worker']['Id'], mode='OFF_CREATED')
        protocol['inspect'] = defaults.FullDefaultReaderLinuxTests._inspect_outputs('OFF_CREATED')
        protocol["status_on"] = defaults.FullDefaultReaderLinuxTests._status_output(
            target_rows["proxmox-refresh-worker"]["Id"], mode="ON"
        )
        protocol["startup_logs"] = startup_logs
        protocol["d122_trace"] = str(facts["root"] / "d122-daemon-trace.jsonl")
        protocol_path.write_bytes(canonical_bytes(protocol))
        self._extend_daemon_wrapper(facts["host_bin"] / "docker")
        self._extend_python_wrapper(
            facts["host_bin"] / "python3", facts["root"] / "python-trace.jsonl"
        )
        # Host command responses are synthetic; script/config validators and
        # certificate parsing remain the actual consumers.
        for command in ('curl','ss','nginx'):
            executable = facts['host_bin'] / command
            executable.write_text('#!/usr/bin/env bash\nexit 0\n',encoding='utf-8')
            executable.chmod(0o700)

        source = Path(__file__).parents[2]
        bootstrap = facts["root"] / "d122-bootstrap.py"
        bootstrap.write_text(
            "import runpy, sys, subprocess\n"
            "from pathlib import Path\n"
            "source=Path(sys.argv[1])\n"
            "sys.path.insert(0,str(source/'tools'))\n"
            "import runtime_release.legacy as legacy\n"
            f"legacy.D122_PLAN_SHA256={sha256(canonical_bytes(old_plan))!r}\n"
            "original_run=subprocess.run\n"
            "def audit_run(argv,*v,**k):\n"
            " result=original_run(argv,*v,**k)\n"
            " if isinstance(argv,(list,tuple)) and any(str(x).endswith('/proxmox-refresh-control.sh') for x in argv):\n"
            "  action=next((str(x) for x in argv if str(x) in {'enable','disable','observation','status'}),'unknown')\n"
            f"  (Path({str(facts['root'])!r})/('control-'+action+'.txt')).write_text(str(result.stdout)+'\\n'+str(result.stderr),encoding='utf-8')\n"
            " return result\n"
            "subprocess.run=audit_run\n"
            "sys.argv=[str(source/'tools/remoteops.py'),*sys.argv[2:]]\n"
            "runpy.run_path(str(source/'tools/remoteops.py'),run_name='__main__')\n",
            encoding="utf-8",
        )
        # Unmodified production authority must reject this synthetic old plan.
        before_registry = {p.relative_to(registry).as_posix():sha256(p.read_bytes())
                           for p in registry.rglob('*') if p.is_file()}
        rejected_out, rejected_err = io.StringIO(), io.StringIO()
        rejected = main(['--registry-root',str(facts['registry']),'--environment','synthetic',
            '--version-directory',str(old_root),'deploy','supersede','--operation-id',OLD_OPERATION,
            '--approval',str(approval_path)],stdout=rejected_out,stderr=rejected_err)
        self.assertEqual(rejected,1)
        self.assertEqual(json.loads(rejected_err.getvalue())['code'],'SUPERSESSION_AUTHORITY_INVALID')
        self.assertEqual(before_registry,{p.relative_to(registry).as_posix():sha256(p.read_bytes())
                                         for p in registry.rglob('*') if p.is_file()})

        # Only the frozen PM expected digest is synthetic; all request and
        # file validation still runs. Invalid inputs must not claim a child.
        for failure in ('old-hash','source','root','config','uuid','data-cid','volume','network'):
            bad = copy.deepcopy(approval)
            if failure=='old-hash': bad['old']['journal_sha256']='0'*64
            if failure=='source': bad['target']['source_commit']=legacy.F2_SOURCE
            if failure=='root': bad['target']['version_root']=str(old_root)
            if failure=='config': bad['target']['env_sha256']='0'*64
            if failure=='uuid': bad['operation_id']='33333333-3333-3333-3333-333333333333'
            if failure=='data-cid': bad['retained_data']['objects']['app-mysql']['id']='f'*64
            if failure=='volume': bad['retained_data']['dependencies']['app-mysql']['mounts']=[]
            if failure=='network': bad['retained_data']['dependencies']['app-mysql']['networks']={}
            bad_path=facts['root']/('bad-'+failure+'.json');write_json(bad_path,bad)
            rejected_out,rejected_err=io.StringIO(),io.StringIO()
            with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))):
                code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                    '--version-directory',str(old_root),'deploy','supersede','--operation-id',OLD_OPERATION,
                    '--approval',str(bad_path)],stdout=rejected_out,stderr=rejected_err)
            self.assertEqual(code,1,failure+rejected_out.getvalue())
            self.assertEqual(old_path.read_bytes(),old_raw)
            self.assertFalse((registry/'journal'/f'{CHILD_OPERATION}.json').exists())
            self.assertFalse((new_root/'.env').exists())
        # Fail after publishing the first actual target file. Same approval
        # must finish its staged bytes/revision, never pick a new UUID.
        from runtime_release import application as application_module
        from runtime_release.core import ReleaseError
        original_atomic = application_module.atomic_write
        def partial_prepare(path, data, **kwargs):
            original_atomic(path,data,**kwargs)
            if Path(path)==new_root/'.env':
                raise ReleaseError('PUBLISH_DIRECTORY_FSYNC_UNKNOWN')
        out,err=io.StringIO(),io.StringIO()
        class BeforeExpiry(datetime):
            @classmethod
            def now(cls, tz=None):
                return now-timedelta(seconds=60)
        with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))), \
             patch.object(legacy,'datetime',BeforeExpiry), \
             patch.object(application_module,'atomic_write',partial_prepare):
            code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                '--version-directory',str(old_root),'deploy','supersede','--operation-id',OLD_OPERATION,
                '--approval',str(approval_path)],stdout=out,stderr=err)
        self.assertEqual(code,1)
        self.assertEqual((new_root/'.env').read_bytes(),env_bytes)
        self.assertFalse((registry/'journal'/f'{CHILD_OPERATION}.json').exists())
        original_approval_raw=approval_path.read_bytes()
        original_approval_identity=file_identity(approval_path.lstat())
        out,err=io.StringIO(),io.StringIO()
        with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))):
            code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                '--version-directory',str(old_root),'deploy','supersede','--operation-id',OLD_OPERATION,
                '--approval',str(approval_path)],stdout=out,stderr=err)
        self.assertEqual(code,1);self.assertEqual(json.loads(err.getvalue())['code'],'SUPERSESSION_WINDOW_INVALID')
        self.assertFalse((registry/'journal'/f'{CHILD_OPERATION}.json').exists())
        binding={'old_operation_id':OLD_OPERATION,'old_journal_sha256':sha256(old_raw),
            'approval_sha256':sha256(original_approval_raw),'approval_identity':original_approval_identity,
            'child_operation_id':CHILD_OPERATION,'environment':'synthetic','project':old_plan['project'],
            **{key:target[key] for key in ('source_commit','version_root','revision','revision_fingerprint',
                                         'env_sha256','compose_sha256','material_sha256')}}
        renewed={**approval['maintenance_window'],'expires_at':(now+timedelta(hours=2)).isoformat()}
        renewal={'contract':'GOV-V2-04K-MAINTENANCE-v1','status':'APPROVED','approved_by':'PM',
                 'binding':binding,'window':renewed}
        renewal_path=facts['root']/'maintenance-renewal.json';write_json(renewal_path,renewal)
        for bad_field in ('approval_sha256','child_operation_id','source_commit','project'):
            bad=copy.deepcopy(renewal);bad['binding'][bad_field]='wrong-binding'
            bad_path=facts['root']/('bad-renewal-'+bad_field+'.json');write_json(bad_path,bad)
            out,err=io.StringIO(),io.StringIO()
            with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))):
                code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                    '--version-directory',str(old_root),'deploy','supersede','--operation-id',OLD_OPERATION,
                    '--approval',str(approval_path),'--maintenance-approval',str(bad_path)],stdout=out,stderr=err)
            self.assertEqual(code,1);self.assertEqual(json.loads(err.getvalue())['code'],'SUPERSESSION_MAINTENANCE_INVALID')
        bad_path.chmod(0o644)
        out,err=io.StringIO(),io.StringIO()
        with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))):
            code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                '--version-directory',str(old_root),'deploy','supersede','--operation-id',OLD_OPERATION,
                '--approval',str(approval_path),'--maintenance-approval',str(bad_path)],stdout=out,stderr=err)
        self.assertEqual(code,1)

        protocol=json.loads(protocol_path.read_bytes());protocol['unknown_start_once']=True
        protocol_path.write_bytes(canonical_bytes(protocol))
        completed = subprocess.run(
            [
                sys.executable, "-I", "-B", str(bootstrap), str(source),
                "--registry-root", str(facts["registry"]),
                "--environment", "synthetic",
                "--version-directory", str(old_root),
                "deploy", "supersede",
                "--operation-id", OLD_OPERATION,
                "--approval", str(approval_path),
                '--maintenance-approval',str(renewal_path),
            ],
            cwd=source,
            env={**os.environ, "REMOTEOPS_TEST_ISOLATED": "GOV-V2-04K"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(json.loads(completed.stdout)['status'],'UNKNOWN',completed.stdout+completed.stderr)
        initial_child=json.loads((registry/'journal'/f'{CHILD_OPERATION}.json').read_bytes())
        self.assertEqual(initial_child['supersession_phase'],'WORKER_STAGED')
        self.assertEqual(initial_child['supersession_effects']['supersession-start-writers']['state'],'UNKNOWN')
        protocol=json.loads(protocol_path.read_bytes())
        for row in protocol['rows'].values():
            if row['Config']['Labels']['com.docker.compose.service']=='api': row['State']['Health']['Status']='healthy'
        protocol_path.write_bytes(canonical_bytes(protocol))
        import runtime_release.config as config_module
        original_config_atomic=config_module.atomic_write
        def partial_current(path,data,**kwargs):
            original_config_atomic(path,data,**kwargs)
            if Path(path)==registry/'current-config.json':
                raise ReleaseError('PUBLISH_DIRECTORY_FSYNC_UNKNOWN')
        out,err=io.StringIO(),io.StringIO()
        with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))), \
             patch.object(config_module,'atomic_write',partial_current):
            code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                '--version-directory',str(old_root),'deploy','resume','--operation-id',OLD_OPERATION,
                '--maintenance-approval',str(renewal_path)],
                # Renewal remains explicit on every call that can issue new effects.
                stdout=out,stderr=err)
        self.assertEqual(code,0,err.getvalue())
        self.assertEqual(json.loads(out.getvalue())['status'],'FINALIZATION_PENDING',out.getvalue())
        self.assertEqual(json.loads((registry/'current-config.json').read_bytes())['revision'],NEW_REVISION)
        completed=subprocess.run([sys.executable,'-I','-B',str(bootstrap),str(source),
            '--registry-root',str(facts['registry']),'--environment','synthetic',
            '--version-directory',str(old_root),'deploy','resume','--operation-id',OLD_OPERATION],
            cwd=source,env=os.environ,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=300)
        self.assertEqual(completed.returncode,0,completed.stdout+completed.stderr)
        if json.loads(completed.stdout)['status'] != 'COMPLETE':
            observed_rows = role_rows(json.loads(protocol_path.read_bytes())['rows'])
            observed_worker = observed_rows['proxmox-refresh-worker']
            print(json.dumps({'old_capability':old_values[CONTROLLED_CAPABILITY_KEY],
                'new_capability':parse_env((new_root/'.env').read_text())[CONTROLLED_CAPABILITY_KEY],
                'worker_capability':[value for value in observed_worker['Config']['Env']
                    if value.startswith(CONTROLLED_CAPABILITY_KEY+'=')]}),file=sys.stderr)
            failed = json.loads((registry / 'journal' / f'{CHILD_OPERATION}.json').read_bytes())
            print(json.dumps({'d122_effect_returns': {key:{'state':value.get('state'),
                'status':value.get('returned',{}).get('status'), 'code':value.get('returned',{}).get('code')}
                for key,value in failed.get('supersession_effects',{}).items()}}),file=sys.stderr)
            capture = facts['root'] / 'ubuntu-preflight-output.txt'
            if capture.exists():
                print(capture.read_text(encoding='utf-8',errors='replace')[-4000:],file=sys.stderr)
            capture = facts['root'] / 'control-enable.txt'
            if capture.exists():
                print(capture.read_text(encoding='utf-8',errors='replace')[-5000:],file=sys.stderr)
            capture = facts['root'] / 'control-observation.txt'
            if capture.exists():
                print(capture.read_text(encoding='utf-8',errors='replace')[-1500:],file=sys.stderr)
            capture = facts['root'] / 'd122-daemon-trace.jsonl'
            if capture.exists():
                print('\n'.join(capture.read_text(encoding='utf-8').splitlines()[-8:]),file=sys.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "COMPLETE", completed.stdout + completed.stderr)

        child = json.loads(
            (registry / "journal" / f"{CHILD_OPERATION}.json").read_bytes()
        )
        self.assertEqual(child["kind"], "deploy")
        self.assertEqual(child["supersession_phase"], "COMPLETE")
        self.assertTrue(child["original_unknown_preserved"])
        self.assertEqual(approval_path.read_bytes(),original_approval_raw)
        for effect in child['supersession_effects'].values():
            self.assertEqual(effect['maintenance_authority']['kind'],'RENEWAL')
            self.assertEqual(effect['maintenance_authority']['sha256'],sha256(renewal_path.read_bytes()))
        self.assertEqual(old_path.read_bytes(), old_raw)
        self.assertEqual(
            json.loads((registry / "active-deployment.json").read_bytes())["operation_id"],
            CHILD_OPERATION,
        )
        self.assertEqual(
            json.loads((registry / "owner" / "current.json").read_bytes())["source_commit"],
            NEW_SOURCE,
        )
        self.assertEqual(
            planning.store.read_revision(json.loads((registry / "current-config.json").read_bytes())["revision"]).source.source_commit,
            NEW_SOURCE,
        )
        self.assertTrue((registry / "journal" / CHILD_OPERATION / "effects.json").is_file())
        self.assertTrue((new_root / "config" / "CONFIGURED.json").is_file())
        self.assertTrue((new_root / ".env").is_file())
        self.assertTrue((new_root / "docker-compose.yml").is_file())
        with patch.object(legacy,'D122_PLAN_SHA256',sha256(canonical_bytes(old_plan))):
            observed = cli('status',version_root=new_root)
            self.assertEqual(observed['supersession']['original_status'],'UNKNOWN')
            self.assertEqual(observed['supersession']['status'],'COMPLETE')
            self.assertEqual(set(observed['supersession']['retained_dependencies']),set(legacy.DATA_ROLES))
            self.assertTrue(all(value['material_source_commit']==legacy.F2_SOURCE
                for value in observed['supersession']['retained_dependencies'].values()))
            finished_app=RuntimeApplication(registry.parent,'synthetic',version_root=new_root)
            finished_app._ensure_runtime()
            finished_app.engine._assert_no_pending()
            out,err=io.StringIO(),io.StringIO()
            code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                '--version-directory',str(new_root),'deploy','resume','--operation-id',OLD_OPERATION],
                stdout=out,stderr=err)
            self.assertEqual(code,0,err.getvalue());self.assertEqual(json.loads(out.getvalue())['status'],'COMPLETE')
            another=copy.deepcopy(approval);another['supersession_id']='44444444-4444-4444-4444-444444444444'
            another_path=facts['root']/'another-approval.json';write_json(another_path,another)
            out,err=io.StringIO(),io.StringIO()
            code=main(['--registry-root',str(facts['registry']),'--environment','synthetic',
                '--version-directory',str(new_root),'deploy','supersede','--operation-id',OLD_OPERATION,
                '--approval',str(another_path)],stdout=out,stderr=err)
            self.assertEqual(code,1);self.assertEqual(json.loads(err.getvalue())['code'],'SUPERSESSION_ALREADY_BOUND')
            # A later real CAS revision must not turn sealed old UNKNOWN into
            # another pending operation. No runtime data/action is changed.
            after = ConfigRevision.from_values('after-supersession','synthetic',target_revision.source,
                target_revision.values,parent_revision=NEW_REVISION,role_values=target_revision.role_values,
                capability_rules=target_revision.capability_rules)
            with finished_app.engine._operation_lock():
                finished_app.store.publish(base_revision=NEW_REVISION,revision=after)
                finished_app.engine._assert_no_pending()
            self.assertEqual(old_path.read_bytes(),old_raw)

        final_rows = role_rows(json.loads(protocol_path.read_bytes())["rows"])
        for role in legacy.DATA_ROLES:
            self.assertEqual(final_rows[role]["Id"], old_rows[role]["Id"])
            self.assertEqual(
                final_rows[role]["Config"]["Labels"]["org.opencontainers.image.revision"],
                legacy.F2_SOURCE,
            )
        for role in (*legacy.WRITERS, "proxmox-refresh-worker"):
            self.assertNotEqual(final_rows[role]["Id"], old_rows[role]["Id"])
            self.assertEqual(
                final_rows[role]["Config"]["Labels"]["org.opencontainers.image.revision"],
                NEW_SOURCE,
            )
            self.assertTrue(final_rows[role]["State"]["Running"])

        protocol_after = json.loads(protocol_path.read_bytes())
        daemon_trace = [
            json.loads(line)
            for line in Path(protocol_after["d122_trace"]).read_text(encoding="utf-8").splitlines()
        ]
        compose_up = [
            argv for argv in daemon_trace if argv[:1] == ["compose"] and "up" in argv
        ]
        self.assertTrue(compose_up)
        self.assertEqual(sum('api' in argv and '-d' in argv for argv in compose_up),1)
        self.assertFalse(
            any(
                role in argv
                for argv in compose_up
                if "--no-start" in argv or "-d" in argv
                for role in legacy.DATA_ROLES
            )
        )
        python_trace = Path(facts["root"] / "python-trace.jsonl").read_text(encoding="utf-8")
        self.assertIn("--parent-fd", python_trace)
        self.assertIn("--parent-journal", python_trace)

        # Retire the historical version after a different completed runtime
        # and its current revision have been selected in this disposable registry.
        successor = new_root.with_name('successor')
        successor.mkdir()
        successor_id = '55555555-5555-4555-a555-555555555555'
        successor_revision = ConfigRevision.from_values(
            'successor', 'synthetic', SourceIdentity(str(successor), '9' * 40), after.values,
            parent_revision=after.revision, role_values=after.role_values,
            capability_rules=after.capability_rules,
        )
        with finished_app.engine._operation_lock():
            finished_app.store.publish(base_revision=after.revision, revision=successor_revision)
        write_json(registry / 'active-deployment.json', {
            'operation_id': successor_id, 'project': child['plan']['project'], 'environment_ref': 'synthetic',
            'version_root': str(successor), 'source_commit': '9' * 40,
            'config_revision_at_selection': successor_revision.revision, 'previous_version_root': str(new_root),
        })
        journal = registry / 'journal'
        write_json(journal / f'{successor_id}.json', {
            'status': 'COMPLETE', 'kind': 'deploy', 'operation_id': successor_id,
            'active_published': True, 'effect_completed': True,
            'plan': {
                'operation_id': successor_id, 'kind': 'deploy', 'environment': 'synthetic',
                'project': child['plan']['project'], 'version_root': str(successor), 'source_commit': '9' * 40,
                'target_revision': successor_revision.revision, 'metadata': {'previous_version_root': str(new_root)},
            },
        })
        new_root.rename(new_root.with_name('retired'))
        with patch.object(legacy, 'D122_PLAN_SHA256', sha256(canonical_bytes(old_plan))):
            finished_app.engine._assert_no_pending()
            with self.assertRaisesRegex(OperationError, 'SUPERSESSION_TARGET_CONFIG_INVALID'):
                validate_supersession_link(journal, OLD_OPERATION)
            new_root.mkdir()
            with self.assertRaisesRegex(OperationError, 'OPERATION_IN_PROGRESS'):
                finished_app.engine._assert_no_pending()
            new_root.rmdir()
            new_root.symlink_to(new_root.with_name('absent'))
            with self.assertRaisesRegex(OperationError, 'OPERATION_IN_PROGRESS'):
                finished_app.engine._assert_no_pending()
            new_root.unlink()
            # Losing the sealed proof once the directory is absent cannot
            # silently turn the earlier operation into confirmed completion.
            env_snapshot = journal / CHILD_OPERATION / 'completion' / 'env.snapshot'
            env_snapshot.write_bytes(env_snapshot.read_bytes() + b'\n')
            with self.assertRaisesRegex(OperationError, 'OPERATION_IN_PROGRESS'):
                finished_app.engine._assert_no_pending()

    @staticmethod
    def _extend_python_wrapper(path: Path, trace_path: Path) -> None:
        raw = path.read_text(encoding="utf-8")
        raw = raw.replace(
            "import runpy, subprocess, sys\n",
            "import json, runpy, subprocess, sys\n",
            1,
        )
        marker = "code=sys.stdin.read()\n"
        insertion = (
            f"with open({str(trace_path)!r},'a',encoding='utf-8') as _trace: "
            "_trace.write(json.dumps({'argv':sys.argv[1:]})+'\\n')\n"
        )
        raw = raw.replace(marker, insertion + "code=sys.stdin.read() if len(sys.argv)>1 and sys.argv[1]=='-' else ''\n", 1)
        # The control script deliberately rebuilds PATH from its real host
        # interpreter. Route its host-preflight process back to the explicitly
        # registered SQL/Docker fixture bin; keep the original script and its
        # file validators executing.
        raw = raw.replace("  return real_popen(argv,*args,**kwargs)",
            "  if isinstance(argv,(list,tuple)) and any(str(v).endswith('/ubuntu-preflight.sh') for v in argv):\n"
            + f"   kwargs['env']={{**kwargs['env'],'PATH':{str(path.parent)!r}+':'+kwargs['env']['PATH']}}\n"
            + "   proc=real_popen(argv,*args,**kwargs);previous_wait=proc.wait\n"
            + "   def captured_wait(*v,**k):\n"
            + "    result=previous_wait(*v,**k);kwargs['stdout'].flush()\n"
            + f"    with open({str(trace_path.parent / 'ubuntu-preflight-output.txt')!r},'wb') as output: output.write(open(kwargs['stdout'].name,'rb').read())\n"
            + "    return result\n"
            + "   proc.wait=captured_wait;return proc\n"
            + "  return real_popen(argv,*args,**kwargs)")
        raw = raw.replace("sys.argv=sys.argv[1:]\n", "sys.argv=sys.argv[1:]\n"
            "if sys.argv and not sys.argv[0].startswith('-'):\n"
            " runpy.run_path(sys.argv[0],run_name='__main__');raise SystemExit(0)\n"
            "if sys.argv and sys.argv[0]=='-c':\n"
            " command=sys.argv[1];sys.argv=['-c',*sys.argv[2:]];exec(compile(command,'<original-command>','exec'),{'__name__':'__main__'});raise SystemExit(0)\n",1)
        path.write_text(raw, encoding="utf-8")
        path.chmod(0o700)

    @staticmethod
    def _extend_daemon_wrapper(path: Path) -> None:
        raw = path.read_text(encoding="utf-8")
        raw = raw.replace("Status='exited',Running=False,Pid=0,ExitCode=0)",
                          "Status='exited',Running=False,Pid=0,ExitCode=0,Restarting=False,Paused=False)")
        raw = raw.replace("if a[:1]==['compose']:\n", "with open(p['d122_trace'],'a',encoding='utf-8') as stream: stream.write(json.dumps(a)+'\\n')\nif a[:1]==['compose']:\n",1)
        raw = raw.replace("ids=[row['Id'] for row in p['rows'].values() if service is None or row.get('Config',{}).get('Labels',{}).get('com.docker.compose.service')==service]",
            "filter_id=next((v.split('=',1)[1] for v in a if v.startswith('id=')),None)\n "
            "ids=[row['Id'] for row in p['rows'].values() if (filter_id is None or row['Id']==filter_id) and (service is None or row.get('Config',{}).get('Labels',{}).get('com.docker.compose.service')==service)]")
        marker = "if a[:1]==['compose']:\n"
        insertion = r"""if a[:1]==['cp']:
 import io,tarfile
 payload=open('/tool-input/f2-source/deploy/p2-003/scripts/fe012-21-contract-preflight.sh','rb').read()
 archive=io.BytesIO()
 with tarfile.open(fileobj=archive,mode='w:') as output:
  member=tarfile.TarInfo('fe012-21-contract-preflight');member.size=len(payload);member.mode=0o555;output.addfile(member,io.BytesIO(payload))
 sys.stdout.buffer.write(archive.getvalue());raise SystemExit(0)
if a[:1]==['events']:
 from datetime import datetime
 cid=next((v.split('=',1)[1] for v in a if v.startswith('container=')), '')
 first=int(datetime.fromisoformat(a[a.index('--since')+1]).timestamp()*10**9)
 last=int(datetime.fromisoformat(a[a.index('--until')+1]).timestamp()*10**9)
 when=(first+last)//2
 out(json.dumps({'Type':'container','Action':'kill','Actor':{'ID':cid,'Attributes':{'signal':'15'}},'timeNano':when,'time':when//10**9})+'\n'+json.dumps({'Type':'container','Action':'die','Actor':{'ID':cid,'Attributes':{'exitCode':'0'}},'timeNano':when+1,'time':(when+1)//10**9})+'\n')
 raise SystemExit(0)
if a[:1]==['compose'] and 'up' in a:
 services=[role for role in p.get('target_rows',{}) if role in a]
 for role in services:
  row=json.loads(json.dumps(p['target_rows'][role]))
  running='-d' in a and '--no-start' not in a
  if role=='proxmox-refresh-worker' and running:
   p['d122_worker_generation']=p.get('d122_worker_generation',0)+1
   row['Id']=format(int(row['Id'],16)+p['d122_worker_generation'],'064x')
  row['State'].update(Status='running' if running else 'created',Running=running,Pid=17 if running else 0,ExitCode=0,StartedAt='2026-10-12T00:00:00Z' if running else '0001-01-01T00:00:00Z')
  if row['State'].get('Health'): row['State']['Health']={'Status':'healthy' if running else '', 'FailingStreak':0}
  else: row['State'].pop('Health',None)
  for network in row.get('NetworkSettings',{}).get('Networks',{}).values():
   if not running: network.update(NetworkID='',IPAddress='',Gateway='',EndpointID='')
  for old_cid, old_row in list(p['rows'].items()):
   if old_row.get('Config',{}).get('Labels',{}).get('com.docker.compose.service')==role: del p['rows'][old_cid]
  p['rows'][row['Id']]=row
 if p.get('unknown_start_once') and running and 'api' in services:
  p['unknown_start_once']=False;p['start_calls']=p.get('start_calls',0)+1
  for value in p['rows'].values():
   if value['Config']['Labels']['com.docker.compose.service']=='api': value['State']['Health']['Status']='starting'
 if 'proxmox-refresh-worker' in services:
  p['worker_id']=next(v['Id'] for v in p['rows'].values() if v['Config']['Labels']['com.docker.compose.service']=='proxmox-refresh-worker')
 with open(p['protocol_path'],'w',encoding='utf-8') as stream: json.dump(p,stream)
 out(''); raise SystemExit(0)
if a[:1]==['compose'] and 'run' in a and 'enable' in a:
 p['status']=p['status_on']
 p['inspect']['drain']='RESULT: PASS\nCODE: DRAIN_SNAPSHOT_OK\nFENCE_STATE: CONFIRMED_TRUE\nDRAIN_STATE: BLOCKED\n'
 with open(p['protocol_path'],'w',encoding='utf-8') as stream: json.dump(p,stream)
 out(p['apply']['enable']);raise SystemExit(0)
"""
        raw = raw.replace(marker, insertion + marker, 1)
        raw = raw.replace(
            "if 'ps' in a: out(p['worker_id']); raise SystemExit(0)",
            "if 'ps' in a:\n"
            "  service=next((v for v in p.get('target_rows',{}) if v in a), 'proxmox-refresh-worker')\n"
            "  row=next((v for v in p['rows'].values() if v.get('Config',{}).get('Labels',{}).get('com.docker.compose.service')==service),None)\n"
            "  out(row['Id'] if row else ''); raise SystemExit(0)",
            1,
        )
        raw = raw.replace(
            "if any('exec mysql' in value for value in a): out('synthetic\\tserver-uuid\\n1\\n' if any('SELECT DATABASE()' in value for value in a) else p['guac']); raise SystemExit(0)",
            "if any('exec mysql' in value for value in a):\n"
            "  query=' '.join(a)\n"
            "  if 'SELECT DATABASE()' in query: out('synthetic\\tserver-uuid\\n1\\n')\n"
            "  elif 'information_schema.innodb_trx' in query:\n"
            "   out('0\\n'*6+'0\\t0\\t0\\n20261003_0024\\n' if 'sync_runs' in query else '0\\n0\\n0003_fe01221_event_contract\\n')\n"
            "  elif 'SELECT enabled,time_block' in query: out('0\\t0\\t1\\t1\\t1\\n')\n"
            "  else: out(p['guac'])\n"
            "  raise SystemExit(0)",
            1,
        )
        path.write_text(raw, encoding="utf-8")
        path.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
