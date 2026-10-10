"""Default actual approval and full-state reader seam tests.

The binding tests execute the production approval reader against real private
temporary files.  State tests inject only the external process replies used by
the production Docker projection; they do not replace ``LegacyRuntimeReader``
or a collector.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.config import (  # noqa: E402
    CONTROLLED_CAPABILITY_KEY,
    RUNTIME_ROLE_NAMES,
    parse_env,
    SubprocessComposeRenderer,
    synthetic_role_snapshots_from_compose,
)
from runtime_release.core import (  # noqa: E402
    ReleaseError,
    canonical_bytes,
    sha256,
)
from runtime_release.legacy import (  # noqa: E402
    LEGACY_SOURCE,
    LegacyRuntimeReader,
    file_identity,
    load_actual_binding,
)
from runtime_release.operations import LegacySubprocessActionAdapter  # noqa: E402
from runtime_release.layout import resolve_layout  # noqa: E402
from runtime_release.cli import main  # noqa: E402


OPERATION = "11111111-1111-1111-1111-111111111111"
APPROVAL = "22222222-2222-2222-2222-222222222222"
WORKER_CID = "a" * 64
IMAGE_ID = "sha256:" + "b" * 64
NETWORK_ID = "c" * 64


class ApprovalFixture:
    def __init__(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.package = self.root / "old"
        self.runtime_root = self.package / "deploy" / "p2-003"
        self.script_root = self.runtime_root / "scripts"
        self.runtime_root.mkdir(parents=True)
        self.script_root.mkdir()
        self.approval_root = self.root / "registry" / "actual-approvals" / "synthetic"
        self.approval_root.mkdir(parents=True, mode=0o700)
        self.standard_root = self.root / "standard-source"
        self.actual_root = self.root / "actual-source"
        self.standard_root.mkdir(mode=0o700)
        self.actual_root.mkdir(mode=0o700)
        self.values_root = self.root / "actual-values"
        self.values_root.mkdir(mode=0o700)
        self.layout = SimpleNamespace(
            root=self.package,
            runtime_root=self.runtime_root,
            script_root=self.script_root,
        )
        self._write_private(
            self.runtime_root / ".env",
            b"COMPOSE_PROJECT_NAME=synthetic\n"
            b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n",
        )
        self._write_source(self.standard_root, "standard_db", "standard-secret")
        self._write_source(self.actual_root, "actual_db", "actual-secret")
        self.standard_values = {
            "COMPOSE_PROJECT_NAME": "synthetic",
            CONTROLLED_CAPABILITY_KEY: "true",
            "APP_MYSQL_DATABASE": "standard_db",
            "APP_MYSQL_USER": "standard_user",
            "APP_DB_PASSWORD_FILE": "standard-secret",
        }
        self.actual_values = {
            **self.standard_values,
            "APP_MYSQL_DATABASE": "actual_db",
            "APP_MYSQL_USER": "actual_user",
            "APP_DB_PASSWORD_FILE": "actual-secret",
            "ACTUAL_ROLE_MARKER": "actual-role-binding",
        }
        self.values_path = self.values_root / "values.json"
        self._write_values()
        self.host_bin = self.root / "host-bin"
        self.host_bin.mkdir(mode=0o700)
        self.host_python = self.host_bin / "python3"
        self._write_private(self.host_python, b"#!/bin/sh\nexit 0\n")
        self.host_python.chmod(0o700)
        self.payload = self._build_payload()
        self._write_approval()

    def _write_private(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)

    def _write_source(self, root: Path, database: str, secret: str) -> None:
        self._write_private(
            root / ".env",
            (
                "COMPOSE_PROJECT_NAME=synthetic\n"
                "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n"
                f"APP_MYSQL_DATABASE={database}\n"
                f"APP_DB_PASSWORD_FILE={secret}\n"
            ).encode(),
        )
        compose = b"services:\n  app-mysql:\n    image: synthetic/app\n"
        compose_path = root / "docker-compose.yml"
        compose_path.write_bytes(compose)
        compose_path.chmod(0o644)

    def _write_values(self) -> None:
        self._write_private(self.values_path, canonical_bytes({"values": self.actual_values}))

    def _descriptor(self, path: Path, *, resolve_root: Path, private: bool) -> dict:
        return {
            "path": str(path),
            "resolve_root": str(resolve_root),
            "sha256": sha256(path.read_bytes()),
            "identity": file_identity(path),
        }

    def _source_descriptor(self, root: Path) -> dict:
        return {
            "env": self._descriptor(root / ".env", resolve_root=root, private=True),
            "compose": self._descriptor(
                root / "docker-compose.yml", resolve_root=root, private=False
            ),
        }

    def _build_payload(self) -> dict:
        now = datetime.now(timezone.utc)
        roles = {
            role: {
                "source": "actual" if role in {"app-mysql", "api"} else "standard",
                "cid": format(index + 1, "064x"),
            }
            for index, role in enumerate(RUNTIME_ROLE_NAMES)
        }
        return {
            "task": "GOV-V2-04A",
            "operation_id": OPERATION,
            "environment": "synthetic",
            "source_commit": LEGACY_SOURCE,
            "version_root": str(self.package),
            "host_runtime": {
                "python": str(self.host_python),
                "path": [str(self.host_bin)],
            },
            "container_ids": {role: binding["cid"] for role, binding in roles.items()},
            "window": {
                "status": "APPROVED",
                "contract": "GOV04",
                "exclusive": True,
                "operation_id": OPERATION,
                "environment": "synthetic",
                "project": "synthetic",
                "source_commit": LEGACY_SOURCE,
                "version_root": str(self.package),
                "opens_at": (now - timedelta(minutes=1)).isoformat(),
                "expires_at": (now + timedelta(hours=1)).isoformat(),
            },
            "actual_binding": {"approval_id": APPROVAL, "approval_sha256": ""},
        }

    def _approval(self) -> dict:
        now = datetime.now(timezone.utc)
        return {
            "contract": "GOV-V2-04A-ACTUAL-v1",
            "status": "APPROVED",
            "approved_by": "PM",
            "pm_task_ref": "GOV-V2-04A-默认读取与停止事实集中修复-20261010",
            "decision_ref": "repair-a01-a04",
            "operation_id": OPERATION,
            "environment": "synthetic",
            "source_commit": LEGACY_SOURCE,
            "version_root": str(self.package),
            "request_sha256": "",
            "sampled_at": (now - timedelta(seconds=10)).isoformat(),
            "expires_at": (now + timedelta(minutes=30)).isoformat(),
            "values": self._descriptor(
                self.values_path, resolve_root=self.values_root, private=True
            ),
            "roles": {
                role: {
                    "source": "actual" if role in {"app-mysql", "api"} else "standard",
                    "cid": self.payload["container_ids"][role],
                }
                for role in RUNTIME_ROLE_NAMES
            },
            "sources": {
                "standard": self._source_descriptor(self.standard_root),
                "actual": self._source_descriptor(self.actual_root),
            },
        }

    def _write_approval(self, approval: dict | None = None) -> None:
        approval = approval or self._approval()
        request = {key: value for key, value in self.payload.items() if key != "actual_binding"}
        approval["request_sha256"] = sha256(canonical_bytes(request))
        raw = canonical_bytes(approval)
        self._write_private(self.approval_root / f"{APPROVAL}.json", raw)
        self.payload["actual_binding"]["approval_sha256"] = sha256(raw)

    def rewrite_approval(self, mutate) -> None:
        approval = json.loads((self.approval_root / f"{APPROVAL}.json").read_bytes())
        mutate(approval)
        self._write_approval(approval)

    def close(self) -> None:
        self.temp.cleanup()


class ActualBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ApprovalFixture()
        self.addCleanup(self.fixture.close)

    def test_approved_actual_binding_is_default_reader_input_and_preserves_control_axis(self) -> None:
        reader = LegacyRuntimeReader(
            self.fixture.payload,
            self.fixture.layout,
            approval_root=self.fixture.approval_root,
        )
        self.assertEqual(reader.approval_root, self.fixture.approval_root)
        binding = load_actual_binding(
            self.fixture.payload, self.fixture.layout, reader.approval_root
        )
        self.assertEqual(binding["values"]["COMPOSE_PROJECT_NAME"], "synthetic")
        self.assertEqual(
            binding["values"]["APP_MYSQL_DATABASE"], "actual_db"
        )
        self.assertNotEqual(
            binding["values"]["APP_MYSQL_DATABASE"],
            self.fixture.standard_values["APP_MYSQL_DATABASE"],
        )
        self.assertEqual(
            binding["values"][CONTROLLED_CAPABILITY_KEY], "true"
        )
        self.assertEqual(set(binding["roles"]), set(RUNTIME_ROLE_NAMES))
        self.assertEqual(set(binding["sources"]), {"standard", "actual"})
        self.assertNotEqual(
            binding["sources"]["standard"]["resolve_root"],
            binding["sources"]["actual"]["resolve_root"],
        )
        self.assertEqual(binding["receipt"]["approval_id"], APPROVAL)

    def test_standard_binding_values_and_approved_actual_differences_are_distinct(self) -> None:
        binding = load_actual_binding(
            self.fixture.payload, self.fixture.layout, self.fixture.approval_root
        )
        standard_source_values = parse_env(
            (self.fixture.standard_root / ".env").read_bytes().decode("utf-8")
        )
        self.assertEqual(
            standard_source_values["APP_MYSQL_DATABASE"], "standard_db"
        )
        self.assertEqual(binding["values"]["APP_MYSQL_DATABASE"], "actual_db")
        self.assertEqual(
            binding["sources"]["actual"]["values"]["APP_MYSQL_DATABASE"],
            "actual_db",
        )

    def test_unapproved_request_drift_is_rejected(self) -> None:
        payload = copy.deepcopy(self.fixture.payload)
        payload["environment"] = "other"
        with self.assertRaisesRegex(ReleaseError, "LEGACY_ACTUAL_APPROVAL_INVALID"):
            load_actual_binding(payload, self.fixture.layout, self.fixture.approval_root)

    def test_approval_selector_digest_and_source_replacement_are_rejected(self) -> None:
        payload = copy.deepcopy(self.fixture.payload)
        payload["actual_binding"]["approval_sha256"] = "0" * 64
        with self.assertRaisesRegex(ReleaseError, "LEGACY_ACTUAL_APPROVAL_DRIFT"):
            load_actual_binding(payload, self.fixture.layout, self.fixture.approval_root)

        self.fixture.actual_root.joinpath(".env").write_bytes(
            b"COMPOSE_PROJECT_NAME=synthetic\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n"
        )
        with self.assertRaisesRegex(ReleaseError, "LEGACY_ACTUAL_SOURCE_DRIFT"):
            load_actual_binding(self.fixture.payload, self.fixture.layout, self.fixture.approval_root)

    def test_stale_approval_and_cross_source_root_are_rejected(self) -> None:
        self.fixture.rewrite_approval(
            lambda approval: approval.update(
                {
                    "sampled_at": "2020-01-01T00:00:00+00:00",
                    "expires_at": "2020-01-01T00:01:00+00:00",
                }
            )
        )
        with self.assertRaisesRegex(ReleaseError, "LEGACY_ACTUAL_APPROVAL_INVALID"):
            load_actual_binding(self.fixture.payload, self.fixture.layout, self.fixture.approval_root)

        self.fixture = ApprovalFixture()
        self.addCleanup(self.fixture.close)
        self.fixture.rewrite_approval(
            lambda approval: approval["sources"]["actual"]["compose"].update(
                {"resolve_root": str(self.fixture.standard_root)}
            )
        )
        with self.assertRaisesRegex(ReleaseError, "LEGACY_ACTUAL_SOURCE_INVALID"):
            load_actual_binding(self.fixture.payload, self.fixture.layout, self.fixture.approval_root)

    @unittest.skipUnless(os.name == "posix", "private-mode gate requires POSIX")
    def test_approval_permissions_are_private(self) -> None:
        path = self.fixture.approval_root / f"{APPROVAL}.json"
        path.chmod(0o644)
        with self.assertRaisesRegex(ReleaseError, "UNSAFE_PRIVATE_MODE"):
            load_actual_binding(self.fixture.payload, self.fixture.layout, self.fixture.approval_root)

    def test_values_inode_replacement_is_rejected(self) -> None:
        replacement = self.fixture.values_root / "replacement.json"
        replacement.write_bytes(self.fixture.values_path.read_bytes())
        replacement.chmod(0o600)
        os.replace(replacement, self.fixture.values_path)
        with self.assertRaisesRegex(ReleaseError, "LEGACY_ACTUAL_SOURCE_DRIFT"):
            load_actual_binding(self.fixture.payload, self.fixture.layout, self.fixture.approval_root)


class DefaultStateProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.control = self.root / "proxmox-refresh-control.sh"
        self.control.write_text("#!/bin/sh\n", encoding="utf-8")
        self.control.chmod(0o755)
        self.adapter = LegacySubprocessActionAdapter(
            root=self.root,
            project="synthetic",
            control_script=self.control,
        )
        self.addCleanup(self.temp.cleanup)

    @staticmethod
    def _row(state: str, *, paused: bool = False, restarting: bool = False) -> dict:
        running = state == "running"
        return {
            "Id": WORKER_CID,
            "Image": IMAGE_ID,
            "Config": {
                "Image": "synthetic/worker:old",
                "Labels": {
                    "com.docker.compose.project": "synthetic",
                    "com.docker.compose.service": "proxmox-refresh-worker",
                    "org.opencontainers.image.revision": LEGACY_SOURCE,
                },
                "Cmd": ["python", "-m", "app.tasks.proxmox_refresh_scheduler"],
                "Env": ["APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true"],
            },
            "State": {
                "Status": state,
                "Running": running,
                "Paused": paused,
                "Restarting": restarting,
                "Pid": 12 if running else 0,
                "Health": {"Status": "healthy"},
            },
        }

    def _project(self, state: str, *, multiple: bool = False, failed: bool = False):
        calls = []
        row = self._row(
            state,
            paused=state == "paused",
            restarting=state == "restarting",
        )

        def external(argv, **kwargs):
            del kwargs
            calls.append(argv)
            if argv[1] == "ps":
                if failed:
                    return CompletedProcess(argv, 1, stdout="", stderr="")
                output = "" if state == "NONE" else WORKER_CID + "\n"
                if multiple:
                    output += "d" * 64 + "\n"
                return CompletedProcess(argv, 0, stdout=output, stderr="")
            return CompletedProcess(argv, 0, stdout=json.dumps([row]), stderr="")

        with patch("runtime_release.operations.subprocess.run", side_effect=external):
            return self.adapter._docker_worker_projection(self.root, "synthetic"), calls

    def test_default_projection_distinguishes_all_worker_states_and_query_failures(self) -> None:
        expected = {
            "running": "RUNNING",
            "exited": "STOPPED",
            "created": "STOPPED",
            "NONE": "NONE",
            "paused": None,
            "restarting": None,
            "dead": None,
        }
        for state, value in expected.items():
            with self.subTest(state=state):
                projection, calls = self._project(state)
                self.assertEqual(projection, value)
                self.assertIn("-a", calls[0])
                self.assertIn("--no-trunc", calls[0])
        self.assertIsNone(self._project("exited", multiple=True)[0])
        self.assertIsNone(self._project("exited", failed=True)[0])


@unittest.skipUnless(
    os.name == "posix"
    and os.environ.get("REMOTEOPS_TEST_COMPOSE")
    and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-04A"
    and Path("/tool-input/legacy-static").is_dir(),
    "requires the authorized Linux Compose and exact old 1ff source inputs",
)
class FullDefaultReaderLinuxTests(unittest.TestCase):
    """Run the default reader and normal register path with real consumers.

    Docker answers are supplied at the external process seam.  The original
    control and H scripts remain the executed source; the python wrapper only
    supplies the existing SQLAlchemy fixture when those scripts read SQL.
    """

    def _run_full(
        self,
        *,
        mode: str = "ON",
        same: bool = False,
        failure: str | None = None,
        continuation=None,
        registration_runner=None,
        compatibility_structure: bool = False,
    ) -> None:
        required_scope = "GOV-V2-04C" if compatibility_structure else "GOV-V2-04A"
        if (
            os.name != "posix"
            or os.environ.get("REMOTEOPS_TEST_ISOLATED") != required_scope
            or not os.environ.get("REMOTEOPS_TEST_COMPOSE")
            or not Path("/tool-input/legacy-static").is_dir()
        ):
            self.skipTest(
                "full default compatibility chain requires authorized fixed-commit "
                + required_scope
                + " Linux inputs"
            )
        with tempfile.TemporaryDirectory(prefix="remoteops-default-reader-") as name:
            root = Path(name)
            package = root / "old"
            source = Path("/tool-input/legacy-static")
            if (source / "deploy" / "p2-003").is_dir():
                shutil.copytree(source, package)
            elif source.name == "p2-003":
                (package / "deploy").mkdir(parents=True)
                shutil.copytree(source, package / "deploy" / "p2-003")
            else:
                self.skipTest("exact old source has no deploy/p2-003 layout")
            runtime_root = package / "deploy" / "p2-003"
            Path('/run/lock').mkdir(mode=0o755,parents=True,exist_ok=True)
            for script in (runtime_root/'scripts').glob('*.sh'):
                script.chmod(0o600 if compatibility_structure else 0o700)
            required = (
                runtime_root / "docker-compose.yml",
                runtime_root / "scripts" / "proxmox-refresh-control.sh",
                runtime_root / "scripts" / "fe012-21-contract-preflight.sh",
            )
            if not all(path.is_file() for path in required):
                self.skipTest("exact old source lacks required immutable reader inputs")
            self._write_synthetic_legacy_metadata(
                package,
                runtime_root,
                exclude_generated_compose=compatibility_structure,
            )
            if compatibility_structure:
                # The deployed generated file adds this finite consumer key;
                # keep original tracked 1ff static/script bytes unchanged.
                compose_path = runtime_root / 'docker-compose.yml'
                lines = compose_path.read_text().splitlines(keepends=True)
                role = None
                result = []
                for line in lines:
                    if line.startswith('  ') and not line.startswith('   ') and line.rstrip().endswith(':'):
                        role = line.strip()[:-1]
                    result.append(line)
                    if line.strip() == 'environment:' and role in {
                        'api','gateway','gateway-worker','proxmox-refresh-worker','revoke-worker','sync-worker'}:
                        result.append('      FE012_21_PREFLIGHT_MODE: SERVICE\n')
                compose_path.write_text(''.join(result))
            if compatibility_structure:
                manifest_lines = (package / "MANIFEST-SHA256.txt").read_text(
                    encoding="ascii"
                ).splitlines()
                self.assertEqual(len(manifest_lines), 102)
                self.assertNotIn(
                    "deploy/p2-003/docker-compose.yml",
                    "\n".join(manifest_lines),
                )

            if (runtime_root / ".env").is_file():
                standard_values = parse_env(
                    (runtime_root / ".env").read_text(encoding="utf-8")
                )
            else:
                from test_runtime_release_config import actual_values

                standard_values = actual_values()
            standard_values = self._make_renderable_values(runtime_root, standard_values)
            standard_values["OFFLINE_IMAGE_DIR"] = "offline-images"
            standard_values.update(FE012_21_IMAGE_REVISION=LEGACY_SOURCE,
                API_IMAGE='remote-ops/api:synthetic',GATEWAY_IMAGE='remote-ops/gateway:synthetic',
                FRONTEND_IMAGE='remote-ops/frontend:synthetic')
            actual_values = dict(standard_values)
            if not same:
                actual_values["APP_MYSQL_DATABASE"] = (
                    standard_values.get("APP_MYSQL_DATABASE", "app") + "_actual"
                )
                actual_values["APP_MYSQL_USER"] = (
                    standard_values.get("APP_MYSQL_USER", "app") + "_actual"
                )
                actual_values["APP_DB_PASSWORD_FILE"] = "runtime/secrets/actual-app-db"
            # Original H uses its separately configured actual host clients.
            for field,database,host in (
                ('FE012_21_HOST_BACKEND_DATABASE_URL','APP_MYSQL_DATABASE','192.0.2.10'),
                ('FE012_21_HOST_GATEWAY_DATABASE_URL','GATEWAY_MYSQL_DATABASE','192.0.2.20')):
                url='mysql+pymysql://synthetic:synthetic@'+host+':3306/'+actual_values[database]
                standard_values[field]=url;actual_values[field]=url
            self._write_env(runtime_root, standard_values)

            actual_root = root / "actual-source"
            shutil.copytree(runtime_root, actual_root)
            # Shared approved physical paths survive a different Compose root.
            from runtime_release.config import SECRET_BINDINGS,MATERIAL_ROLE_PATH_FIELDS
            for values in (standard_values,actual_values):
                for key in {item.source_key for item in SECRET_BINDINGS}|MATERIAL_ROLE_PATH_FIELDS:
                    value=values.get(key)
                    if value and not Path(value).is_absolute():values[key]=str(actual_root/value)
            self._write_env(runtime_root,standard_values)
            self._make_renderable_values(actual_root, actual_values)
            self._write_env(actual_root, actual_values)
            self._ensure_rendered_inputs(actual_root, actual_values)
            self._ensure_rendered_inputs(runtime_root, standard_values)
            source_roots = (
                self._prepare_compatibility_sources(root, actual_root, actual_values)
                if compatibility_structure
                else {"actual": actual_root}
            )
            if compatibility_structure:
                self.assertEqual(
                    set(source_roots),
                    {"pve-canonical", "app-group5", "web-group2", "data-group4"},
                )
                control_compose = runtime_root / "docker-compose.yml"
                guac_compose = source_roots["data-group4"] / "docker-compose.yml"
                self.assertNotEqual(control_compose, guac_compose)
                self.assertEqual(control_compose.read_bytes(), guac_compose.read_bytes())

            host_bin = root / "host-bin"
            host_bin.mkdir(mode=0o700)
            sql_config = root / "sql-config.json"
            sql_trace = root / "sql-trace.jsonl"
            sql_config.write_bytes(canonical_bytes({'trace':str(sql_trace)}))
            self._write_host_wrappers(
                host_bin,
                sql_config=sql_config,
                sql_fixture=Path(__file__).with_name("test_runtime_release_sql_fixture.py"),
                protocol_path=root / "docker-protocol.json",
                trace_path=root / "docker-trace.jsonl",
            )

            compose = os.environ["REMOTEOPS_TEST_COMPOSE"]
            renderer = SubprocessComposeRenderer(
                executable=str(host_bin / "docker"),
                command_path=(str(host_bin), "/usr/local/bin", "/usr/bin"),
            )
            actual_rendered = renderer.render_json(
                (actual_root / "docker-compose.yml").read_text(encoding="utf-8"),
                actual_values,
                project_directory=str(actual_root),
            )
            if compatibility_structure:
                null_inherit_roles = [
                    role
                    for role in RUNTIME_ROLE_NAMES
                    if role != "guacamole"
                    and actual_rendered["services"][role].get("entrypoint") is None
                    and actual_rendered["services"][role].get("command") is None
                ]
                self.assertEqual(set(null_inherit_roles), {'frontend', 'guacd'})
                self.assertEqual(sum(service.get('entrypoint') is None for role, service
                    in actual_rendered['services'].items() if role in RUNTIME_ROLE_NAMES), 11)
                guacamole_service = actual_rendered["services"]["guacamole"]
                self.assertEqual(
                    guacamole_service.get("entrypoint"),
                    ["/bin/bash", "/run/remote-ops/guacamole-entrypoint.sh"],
                )
                self.assertIsNone(guacamole_service.get("command"))
            synthetic_role_snapshots_from_compose(
                actual_rendered,
                actual_values,
                required_roles=RUNTIME_ROLE_NAMES,
            )
            self._write_synthetic_image_manifest(package, actual_rendered)
            shutil.copytree(package/'offline-images',runtime_root/'offline-images',dirs_exist_ok=True)
            provenance_value = Path(standard_values['FE012_21_PACKAGE_PROVENANCE_FILE'])
            provenance = provenance_value if provenance_value.is_absolute() else runtime_root / provenance_value
            if provenance.is_absolute() and not provenance.is_relative_to(root):
                provenance = root / "runtime-results" / "FE012-21-PROVENANCE.txt"
            provenance.parent.mkdir(parents=True, exist_ok=True)
            provenance.write_text('source_commit='+LEGACY_SOURCE+'\n',encoding='ascii')

            rows, images, networks, ids = self._external_objects(
                actual_rendered,
                actual_root,
                actual_values,
                package,
                mode=mode,
                role_roots=(
                    self._compatibility_role_roots(source_roots)
                    if compatibility_structure
                    else {
                        role: (runtime_root if role == "frontend" else actual_root)
                        for role in RUNTIME_ROLE_NAMES
                    }
                ),
                compatibility_structure=compatibility_structure,
            )
            if mode == "NONE":
                ids["proxmox-refresh-worker"] = None
            protocol_path = root / "docker-protocol.json"
            protocol_path.write_bytes(
                canonical_bytes(
                    {
                        "compose": compose,
                        "protocol_path": str(protocol_path),
                        "worker_id": ids["proxmox-refresh-worker"] or "",
                        "rows": rows,
                        "images": images,
                        "networks": networks,
                        "status": self._status_output(ids["proxmox-refresh-worker"], mode=mode),
                        "inspect": self._inspect_outputs(mode),
                        "apply": self._apply_outputs(mode),
                        "settle": '{"mode":"SETTLED_ONLY","claim_lease_seconds":30}\n',
                        "guac": "guacamole_synthetic\tcolumns\n",
                    }
                )
            )
            self._write_host_wrappers(
                host_bin,
                sql_config=sql_config,
                sql_fixture=Path(__file__).with_name("test_runtime_release_sql_fixture.py"),
                protocol_path=protocol_path,
                trace_path=root / "docker-trace.jsonl",
            )

            layout = resolve_layout(
                runtime_root,
                allow_legacy=True,
                expected_source=LEGACY_SOURCE,
            )
            registry = root / "registry"
            approval_root = registry / "actual-approvals" / "synthetic"
            approval_root.mkdir(parents=True, mode=0o700)
            values_path = root / "actual-values.json"
            values_path.write_bytes(canonical_bytes({"values": actual_values}))
            values_path.chmod(0o600)
            payload = self._reader_payload(
                package,
                runtime_root,
                actual_root,
                actual_values,
                values_path,
                approval_root,
                host_bin,
                ids,
            )
            self._write_actual_approval(
                payload,
                actual_root,
                runtime_root,
                values_path,
                approval_root,
                standard_roles={"frontend"},
                compatibility_structure=compatibility_structure,
                source_roots=source_roots,
            )
            input_path = root / "register-input.json"
            input_path.write_bytes(canonical_bytes(payload))
            input_path.chmod(0o600)

            if failure is not None:
                approval_path = approval_root / f"{APPROVAL}.json"
                if failure == "missing":
                    approval_path.unlink()
                elif failure == "source_changed":
                    source_env = (source_roots['app-group5'] if compatibility_structure else actual_root) / '.env'
                    with source_env.open("ab") as stream:
                        stream.write(b"APP_ACTUAL_DRIFT=true\n")
                elif failure == "stale":
                    approval = json.loads(approval_path.read_bytes())
                    approval["expires_at"] = "2020-01-01T00:01:00+00:00"
                    raw = canonical_bytes(approval)
                    approval_path.write_bytes(raw)
                    approval_path.chmod(0o600)
                    payload["actual_binding"]["approval_sha256"] = sha256(raw)
                    input_path.write_bytes(canonical_bytes(payload))
                elif failure == "modewrong":
                    approval_path.chmod(0o644)
                elif failure in {'source_swapped','paused','restarting','multiple','query_failed'}:
                    protocol=json.loads(protocol_path.read_bytes())
                    if failure=='source_swapped':
                        protocol['rows'][ids['api']]['Config']['Labels'].update({
                            'com.docker.compose.project.working_dir':str(runtime_root),
                            'com.docker.compose.project.config_files':str(runtime_root/'docker-compose.yml')})
                    elif failure=='paused':
                        protocol['rows'][ids['api']]['State'].update(Status='paused',Paused=True)
                    elif failure=='restarting':
                        protocol['rows'][ids['api']]['State'].update(Status='restarting',Restarting=True)
                    elif failure=='multiple':
                        duplicate=copy.deepcopy(protocol['rows'][ids['proxmox-refresh-worker']])
                        duplicate['Id']='f'*64;protocol['rows'][duplicate['Id']]=duplicate
                    else:protocol['query_failed']=True
                    protocol_path.write_bytes(canonical_bytes(protocol))
                else:
                    raise AssertionError(f"unknown failure case {failure}")
                out, err = __import__("io").StringIO(), __import__("io").StringIO()
                result = main(
                    [
                        "--registry-root", str(registry), "--environment", "synthetic",
                        "legacy", "register", "--input", str(input_path),
                        "--operation-id", payload["operation_id"],
                    ],
                    stdout=out,
                    stderr=err,
                )
                self.assertNotEqual(result, 0, out.getvalue() + err.getvalue())
                expected={'missing':'VERSION_ROOT_INVALID','source_changed':'LEGACY_ACTUAL_SOURCE_DRIFT',
                          'stale':'LEGACY_ACTUAL_APPROVAL_INVALID','modewrong':'UNSAFE_PRIVATE_MODE',
                          'source_swapped':'LEGACY_ACTUAL_CREATION_SOURCE_DRIFT',
                          'paused':'LEGACY_OBJECT_STATE_INVALID','restarting':'LEGACY_OBJECT_STATE_INVALID',
                          'multiple':'LEGACY_OBJECT_IDENTITY_INVALID',
                          'query_failed':'LEGACY_EXTERNAL_READ_UNKNOWN'}
                self.assertEqual(json.loads(err.getvalue())['code'],expected[failure])
                self.assertFalse((registry / "synthetic" / "config" / "current.json").exists())
                return

            reader = LegacyRuntimeReader(payload, layout, approval_root=approval_root)
            probe = LegacySubprocessActionAdapter(
                root=runtime_root,
                project=actual_values["COMPOSE_PROJECT_NAME"],
                control_script=runtime_root / "scripts" / "proxmox-refresh-control.sh",
                host_path=(str(host_bin), "/usr/local/bin", "/usr/bin"),
                admission_reader=lambda fields:{'CONFIRMED_TRUE':True,'CONFIRMED_FALSE':False}.get(fields.get('FENCE_STATE')),
            )
            observed = probe.observe()
            self.assertEqual(observed.db_enabled, mode == "ON",probe._control('status',reason='STATUS').fields)
            self.assertEqual(observed.admission, mode == "ON")
            self.assertEqual(
                observed.worker_state,
                "RUNNING" if mode == "ON" else "NONE" if mode == "NONE" else "STOPPED",
            )
            for role in ('backend','gateway'):
                gate_argv = [str(runtime_root/'scripts/fe012-21-contract-preflight.sh'),'SERVICE','--host-preflight']
                if compatibility_structure:
                    from runtime_release.operations import legacy_script_argv
                    gate_argv = legacy_script_argv(Path(gate_argv[0]), *gate_argv[1:])
                gate=subprocess.run(gate_argv,
                    env=probe._h_env(role),capture_output=True,text=True,timeout=90)
                self.assertEqual(gate.returncode,0,gate.stdout+gate.stderr)
            control_before=(runtime_root/'.env').read_bytes()
            protected_before={path:sha256(path.read_bytes()) for path in (runtime_root/'scripts').glob('*') if path.is_file()}
            sample = reader.sample(payload, layout)
            self.assertEqual(sample["values"]["APP_MYSQL_DATABASE"], actual_values["APP_MYSQL_DATABASE"])
            self.assertEqual(
                sample["observation"]["worker_state"],
                "RUNNING" if mode == "ON" else "NONE" if mode == "NONE" else "STOPPED",
            )
            self.assertEqual(set(sample["role_values"]), set(RUNTIME_ROLE_NAMES))
            self.assertEqual(set(sample["objects"]), set(RUNTIME_ROLE_NAMES))

            out, err = __import__("io").StringIO(), __import__("io").StringIO()
            registration_args = [
                    "--registry-root",
                    str(registry),
                    "--environment",
                    "synthetic",
                    "legacy",
                    "register",
                    "--input",
                    str(input_path),
                    "--operation-id",
                    payload["operation_id"],
                ]
            result = (main(registration_args, stdout=out, stderr=err)
                      if registration_runner is None else registration_runner(
                          registration_args, out, err, {'registry':registry,
                          'runtime_root':runtime_root,'payload':payload}))
            self.assertEqual(result, 0, out.getvalue() + err.getvalue())
            self.assertEqual(json.loads(out.getvalue())["status"], "REGISTERED")
            owned=json.loads((registry/'synthetic/owner/current.json').read_bytes())
            self.assertEqual(bytes.fromhex(owned['raw_hex']),control_before)
            self.assertEqual((runtime_root/'.env').read_bytes(),control_before)
            self.assertTrue(all(sha256(path.read_bytes())==digest for path,digest in protected_before.items()))
            self.assertEqual(sample['control_env_sha256'],sha256(control_before))
            sql_rows=[json.loads(line) for line in sql_trace.read_text().splitlines()]
            self.assertTrue(any(row['role']=='backend' and row['url'].endswith('/'+actual_values['APP_MYSQL_DATABASE'])
                for row in sql_rows))
            self.assertEqual(len({binding['source'] for binding in json.loads(
                (approval_root/f'{APPROVAL}.json').read_bytes())['roles'].values()}),
                4 if compatibility_structure else 2)
            print(json.dumps({'default_register':mode,'same':same,'roles':len(sample['objects']),
                'control_bytes_preserved':True,
                'source_count':4 if compatibility_structure else 2,
                'generated_compose_bound':compatibility_structure,
                'host_python_is_test_wrapper':True,
                'collector_replaced':False}))
            if continuation is not None:
                continuation({'root':root,'package':package,'runtime_root':runtime_root,
                    'registry':registry,'host_bin':host_bin,'protocol_path':protocol_path,
                    'payload':payload,'sample':sample,'probe':probe,'ids':ids})

    def test_default_reader_sample_and_cli_register_on(self) -> None:
        self._run_full(mode="ON", same=False)

    def test_default_reader_sample_and_cli_register_standard_same(self) -> None:
        self._run_full(mode="ON", same=True)

    def test_default_reader_sample_and_cli_register_off_exited(self) -> None:
        self._run_full(mode="OFF_EXITED", same=False)

    def test_default_reader_sample_and_cli_register_off_created(self) -> None:
        self._run_full(mode="OFF_CREATED", same=False)

    def test_default_reader_sample_and_cli_register_none(self) -> None:
        self._run_full(mode="NONE", same=False)

    def test_default_register_rejects_missing_approval(self) -> None:
        self._run_full(failure="missing")

    def test_default_register_rejects_source_replacement(self) -> None:
        self._run_full(failure="source_changed")

    def test_default_register_rejects_stale_approval(self) -> None:
        self._run_full(failure="stale")

    def test_default_register_rejects_wrong_approval_mode(self) -> None:
        self._run_full(failure="modewrong")

    def test_default_register_rejects_actual_creation_source_swap(self) -> None:
        self._run_full(failure='source_swapped')

    def test_default_register_rejects_paused_role(self) -> None:
        self._run_full(failure='paused')

    def test_default_register_rejects_restarting_role(self) -> None:
        self._run_full(failure='restarting')

    def test_default_register_rejects_multiple_worker_objects(self) -> None:
        self._run_full(failure='multiple')

    def test_default_register_rejects_failed_all_state_query(self) -> None:
        self._run_full(failure='query_failed')

    @staticmethod
    def _compatibility_role_sources() -> dict[str, str]:
        """Keep the four approved actual source groups explicit and auditable."""
        return {
            "proxmox-refresh-worker": "pve-canonical",
            "app-mysql": "app-group5",
            "api": "app-group5",
            "sync-worker": "app-group5",
            "revoke-worker": "app-group5",
            "gateway-worker": "app-group5",
            "frontend": "web-group2",
            "gateway": "web-group2",
            "gateway-db": "data-group4",
            "guac-db": "data-group4",
            "guacd": "data-group4",
            "guacamole": "data-group4",
        }

    @classmethod
    def _prepare_compatibility_sources(
        cls, root: Path, actual_root: Path, values: dict[str, str]
    ) -> dict[str, Path]:
        source_root = root / "actual-sources"
        source_root.mkdir(mode=0o700)
        result: dict[str, Path] = {}
        for name in ("pve-canonical", "app-group5", "web-group2", "data-group4"):
            destination = source_root / name
            shutil.copytree(actual_root, destination)
            cls._ensure_rendered_inputs(destination, dict(values))
            result[name] = destination
        return result

    @classmethod
    def _compatibility_role_roots(
        cls, source_roots: dict[str, Path]
    ) -> dict[str, Path]:
        role_sources = cls._compatibility_role_sources()
        return {role: source_roots[source] for role, source in role_sources.items()}

    @staticmethod
    def _write_env(root: Path, values: dict[str, str]) -> None:
        path = root / ".env"
        path.write_text(
            "".join(f"{key}={values[key]}\n" for key in sorted(values)),
            encoding="utf-8",
        )
        path.chmod(0o600)

    @staticmethod
    def _make_renderable_values(root: Path, values: dict[str, str]) -> dict[str, str]:
        values = dict(values)
        for key, value in list(values.items()):
            if not isinstance(value, str) or not (
                key.endswith("_FILE")
                or key.endswith("_PATH")
                or key.endswith("_HOST_PATH")
                or "HOST_PATH" in key
                or "CATALOG" in key
                or key.endswith("_EVIDENCE_FILE")
            ):
                continue
            candidate = Path(value)
            if candidate.is_absolute():
                values[key] = f"runtime/generated/{key.lower()}"
        return values

    @staticmethod
    def _ensure_rendered_inputs(root: Path, values: dict[str, str]) -> None:
        from test_runtime_release_legacy_compat_ca import SYNTHETIC_CA_BUNDLE

        for key, value in values.items():
            if not isinstance(value, str) or not (
                key.endswith("_FILE")
                or key.endswith("_PATH")
                or key.endswith("_HOST_PATH")
                or "HOST_PATH" in key
                or "CATALOG" in key
                or key.endswith("_EVIDENCE_FILE")
            ):
                continue
            candidate = Path(value)
            path = root / candidate
            if path.suffix in {".crt", ".key", ".properties", ".env", ".txt", ".json"} or key.endswith(("_FILE","_PATH")):
                path.parent.mkdir(parents=True, exist_ok=True)
                is_proxmox_ca = key == "PROXMOX_CA_CERT_HOST_PATH" or path.name == "proxmox_ca_bundle.crt"
                if is_proxmox_ca:
                    path.write_bytes(SYNTHETIC_CA_BUNDLE)
                    path.chmod(0o644)
                elif not path.exists():
                    path.write_bytes(b"synthetic-reader-input\n")
                    path.chmod(0o600)

    @staticmethod
    def _write_host_wrappers(
        host_bin: Path,
        *,
        sql_config: Path,
        sql_fixture: Path,
        protocol_path: Path,
        trace_path: Path | None = None,
    ) -> None:
        real_python = sys.executable
        python = host_bin / "python3"
        python.write_text(
            f"#!{real_python}\n"
            "import runpy, subprocess, sys\n"
            "code=sys.stdin.read()\n"
            "sys.argv=sys.argv[1:]\n"
            f"if 'from sqlalchemy import' in code:\n runpy.run_path({str(sql_fixture)!r})['install']({str(sql_config)!r})\n exec(compile(code,'<original-h>','exec'),{{'__name__':'__main__'}})\n"
            "else:\n"
            f" real_popen=subprocess.Popen\n docker={str(host_bin / 'docker')!r}\n"
            " def redirect(argv,*args,**kwargs):\n"
            "  if isinstance(argv,(list,tuple)) and argv and str(argv[0])=='docker': argv=[docker,*argv[1:]]\n"
            "  return real_popen(argv,*args,**kwargs)\n"
            " subprocess.Popen=redirect\n"
            " exec(compile(code,'<original-host-python>','exec'),{'__name__':'__main__'})\n",
            encoding="utf-8",
        )
        python.chmod(0o700)
        docker = host_bin / "docker"
        docker.write_text(
            f"#!{real_python}\n"
            "import json, subprocess, sys\n"
            "a=sys.argv[1:]\n"
            f"trace={str(trace_path)!r}\n"
            "if trace:\n"
            " with open(trace,'a',encoding='utf-8') as stream: stream.write(json.dumps(a)+'\\n')\n"
            "def out(value=''): print(value,end='' if not value or str(value).endswith('\\n') else '\\n')\n"
            f"if a[:1]==['compose'] and ('config' in a or 'version' in a): raise SystemExit(subprocess.run([{os.environ.get('REMOTEOPS_TEST_COMPOSE','docker-compose')!r},*a]).returncode)\n"
            f"p=json.loads(open({str(protocol_path)!r},encoding='utf-8').read())\n"
            "if a[:1]==['compose']:\n"
            " if 'ps' in a: out(p['worker_id']); raise SystemExit(0)\n"
            " if 'run' in a:\n"
            "  if 'scheduler' in a: out(p['settle']); raise SystemExit(0)\n"
            "  if 'status' in a: out(p['status']); raise SystemExit(0)\n"
            "  if 'inspect' in a:\n"
            "   mode=a[a.index('--mode')+1] if '--mode' in a else 'schema'; out(p['inspect'][mode]); raise SystemExit(0)\n"
            "  action='enable' if 'enable' in a else 'disable' if 'disable' in a else 'status'; out(p['apply'].get(action,p['status'])); raise SystemExit(0)\n"
            " out(''); raise SystemExit(0)\n"
            "if a[:2]==['image','inspect']:\n"
            " image=a[-1]; item=p['images'][image]\n"
            " if '--format' in a:\n"
            "  fmt=a[a.index('--format')+1]\n"
            "  out(item['Id'] if '{{.Id}}' in fmt else item['Config']['Labels'].get('org.opencontainers.image.revision',''))\n"
            " else: out(json.dumps([item]))\n"
            " raise SystemExit(0)\n"
            "if a[:1]==['inspect']:\n"
            " row=p['rows'][a[-1]]\n"
            " if '--format' in a:\n"
            "  s=row['State'];labels=row['Config']['Labels'];out(json.dumps({'id':row['Id'],'image':row['Image'],'state':s['Status'],'running':s['Running'],'paused':s['Paused'],'restarting':s['Restarting'],'pid':s['Pid'],'health':s.get('Health',{}).get('Status','none'),'project':labels['com.docker.compose.project'],'service':labels['com.docker.compose.service']}))\n"
            " else: out(json.dumps([row]))\n"
            " raise SystemExit(0)\n"
            "if a[:2]==['network','inspect']:\n out(json.dumps([p['networks'][a[2]]])); raise SystemExit(0)\n"
            "if a[:2]==['volume','inspect']:\n out(a[-1] if '--format' in a else json.dumps([{'Name':a[2]}])); raise SystemExit(0)\n"
            "if a[:1]==['exec']:\n"
            " if 'id' in a and '-u' in a: out('0'); raise SystemExit(0)\n"
            " if any('exec mysql' in value for value in a): out('synthetic\\tserver-uuid\\n1\\n' if any('SELECT DATABASE()' in value for value in a) else p['guac']); raise SystemExit(0)\n"
            " out(''); raise SystemExit(0)\n"
            "if a[:1]==['stop']:\n"
            " for cid in a[1:]:\n"
            "  if cid.startswith('--'): continue\n"
            "  if cid in p['rows']:\n"
            "   p['rows'][cid]['State'].update(Status='exited',Running=False,Pid=0,ExitCode=0)\n"
            "   for network in p['rows'][cid].get('NetworkSettings',{}).get('Networks',{}).values(): network.update(NetworkID='',IPAddress='',Gateway='',EndpointID='')\n"
            " with open(p['protocol_path'],'w',encoding='utf-8') as stream: json.dump(p,stream)\n"
            " raise SystemExit(0)\n"
            "if a[:1]==['ps']:\n"
            " if p.get('query_failed'): raise SystemExit(1)\n"
            " service=next((value.split('=',2)[2] for value in a if value.startswith('label=com.docker.compose.service=')),None)\n"
            " ids=[row['Id'] for row in p['rows'].values() if service is None or row.get('Config',{}).get('Labels',{}).get('com.docker.compose.service')==service]\n"
            " out('\\n'.join(ids)+('\\n' if ids else '')); raise SystemExit(0)\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        docker.chmod(0o700)

    @staticmethod
    def _external_objects(
        rendered: dict,
        root: Path,
        values: dict[str, str],
        package: Path,
        *,
        mode: str = "ON",
        role_roots: dict[str, Path] | None = None,
        compatibility_structure: bool = False,
    ):
        from runtime_release.config import decode_compose_serialized_value

        ids = {role: format(index + 1, "064x") for index, role in enumerate(RUNTIME_ROLE_NAMES)}
        networks = {}
        for item in rendered["networks"].values():
            networks[item["name"]] = {"Name": item["name"], "Id": sha256(item["name"].encode())}
        manifest = package / "offline-images" / "MANIFEST.json"
        image_ids = {}
        if manifest.is_file():
            for item in json.loads(manifest.read_bytes()):
                if isinstance(item, dict) and isinstance(item.get("image"), str):
                    image_ids[item["image"]] = item.get("image_id")

        def image_defaults(role: str) -> tuple[list[str] | None, list[str] | None]:
            if role == "frontend":
                return ["/docker-entrypoint.sh"], ["nginx", "-g", "daemon off;"]
            if role == "guacamole":
                return None, ["/opt/guacamole/bin/entrypoint.sh"]
            if role == "guacd":
                return None, ["/opt/guacamole/bin/guacd"]
            if role in {"api", "sync-worker", "revoke-worker", "proxmox-refresh-worker"}:
                return None, ["/usr/local/bin/remote-ops-api"]
            if role in {"gateway", "gateway-worker"}:
                return None, ["/usr/local/bin/remote-ops-gateway"]
            return None, ["/usr/local/bin/synthetic-db"]

        def effective_commands(role: str, service: dict) -> tuple[list[str] | None, list[str] | None]:
            image_entrypoint, image_command = image_defaults(role)
            declared_entrypoint = service.get("entrypoint")
            declared_command = service.get("command")
            if declared_entrypoint is None:
                entrypoint = image_entrypoint
                command = declared_command if declared_command else image_command
            elif declared_entrypoint == []:
                entrypoint = []
                command = declared_command if declared_command else image_command
            else:
                entrypoint = declared_entrypoint
                command = None if declared_command is None else declared_command
            return entrypoint, command

        def row(role: str, service: dict) -> dict:
            image = service["image"]
            image_id = image_ids.get(image) or "sha256:" + sha256(image.encode())
            if compatibility_structure:
                expected_entrypoint, expected_command = effective_commands(role, service)
                image_entrypoint, image_command = image_defaults(role)
            else:
                expected_entrypoint, expected_command = service.get("entrypoint"), service.get("command")
                image_entrypoint, image_command = None, service.get("command")
            source_root = (role_roots or {}).get(role, root)
            labels = {
                "com.docker.compose.project": values["COMPOSE_PROJECT_NAME"],
                "com.docker.compose.service": role,
                "org.opencontainers.image.revision": LEGACY_SOURCE,
                "com.docker.compose.project.working_dir": str(source_root),
                "com.docker.compose.project.config_files": str(source_root / "docker-compose.yml"),
            }
            environment = service.get("environment", {})
            if isinstance(environment, dict):
                env = [f"{key}={decode_compose_serialized_value(str(value))}" for key, value in environment.items()]
            else:
                env = list(environment or [])
            mounts = []
            for item in service.get("volumes", []):
                name = item["source"]
                if item.get("type") == "volume":
                    name = rendered["volumes"][name]["name"]
                mounts.append({"Type": item.get("type", "bind"), "Name": name, "Source": name,
                               "Destination": item["target"], "RW": not item.get("read_only", False)})
            for item in service.get("secrets", []):
                name = item["source"] if isinstance(item, dict) else item
                target = item.get("target", name) if isinstance(item, dict) else name
                if not target.startswith("/"):
                    target = "/run/secrets/" + target
                mounts.append({"Type": "bind", "Source": rendered["secrets"][name]["file"],
                               "Destination": target, "RW": False})
            service_networks = service.get("networks", {})
            if isinstance(service_networks, list):
                service_networks = {name: {} for name in service_networks}
            worker = role == "proxmox-refresh-worker"
            absent = worker and mode == "NONE"
            running = not absent and (not worker or mode == "ON")
            network_rows = {
                rendered["networks"][name]["name"]: {
                    "NetworkID": networks[rendered["networks"][name]["name"]]["Id"],
                    "IPAddress": f"192.0.2.{10 + list(RUNTIME_ROLE_NAMES).index(role)}" if running else "",
                }
                for name in service_networks
            }
            ports = {}
            for item in service.get("ports", []):
                key = f"{item['target']}/{item.get('protocol', 'tcp')}"
                ports.setdefault(key, []).append({"HostIp": item.get("host_ip", ""),
                                                   "HostPort": str(item["published"])})
            status = "running" if running else "created" if mode == "OFF_CREATED" else "exited"
            row = {
                "Id": ids[role], "Image": image_id, "RestartCount": 0,
                "Config": {"Image": image, "Labels": labels, "Cmd": expected_command,
                           "Entrypoint": expected_entrypoint, "User": service.get("user") or "",
                           "Env": env},
                "State": {"Status": status, "Running": running, "Pid": 12 if running else 0,
                          "Paused": False, "Restarting": False,
                          "StartedAt": "2026-10-11T00:00:00Z" if running else "0001-01-01T00:00:00Z",
                          "ExitCode": 0, "OOMKilled": False,
                          "Health": {"Status": "healthy" if running else ""} if service.get('healthcheck') else {}},
                "Mounts": mounts, "NetworkSettings": {"Networks": network_rows},
                "HostConfig": {"PortBindings": ports},
            }
            return row, {"Id": image_id, "Config": {"Env": [], "Labels": labels,
                                                       "Entrypoint": image_entrypoint,
                                                       "Cmd": image_command,
                                                       "User": service.get("user") or "",
                                                       "Volumes": None}}

        rows, images = {}, {}
        for role, service in rendered["services"].items():
            if role in RUNTIME_ROLE_NAMES:
                if mode == "NONE" and role == "proxmox-refresh-worker":
                    continue
                rows[ids[role]], image = row(role, service)
                images[service["image"]] = image
        return rows, images, networks, ids

    @staticmethod
    def _write_synthetic_legacy_metadata(
        package: Path,
        runtime_root: Path,
        *,
        exclude_generated_compose: bool = False,
    ) -> None:
        """Bind copied exact deploy bytes to a minimal test-only legacy package."""
        source_marker = package / "SOURCE-COMMIT.txt"
        source_marker.write_text(LEGACY_SOURCE + "\n", encoding="ascii")
        source_marker.chmod(0o644)
        entries = [(source_marker.relative_to(package).as_posix(), source_marker)]
        for path in sorted(runtime_root.rglob("*")):
            if not path.is_file() or path.name == ".env":
                continue
            if exclude_generated_compose and path == runtime_root / "docker-compose.yml":
                continue
            entries.append((path.relative_to(package).as_posix(), path))
        if exclude_generated_compose:
            # Synthetic non-runtime material preserves the accepted package
            # count; only deploy source bytes are claimed to be original 1ff.
            for index in range(102 - len(entries)):
                path = package / 'synthetic-package-static' / f'{index:03}.txt'
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b'synthetic non-runtime package material\n')
                entries.append((path.relative_to(package).as_posix(), path))
        manifest = package / "MANIFEST-SHA256.txt"
        manifest.write_text(
            "".join(f"{sha256(path.read_bytes())}  {relative}\n" for relative, path in entries),
            encoding="ascii",
        )
        manifest.chmod(0o644)

    @staticmethod
    def _write_synthetic_image_manifest(package: Path, rendered: dict) -> None:
        offline = package / "offline-images"
        offline.mkdir(parents=True, exist_ok=True)
        images = sorted({
            service.get("image")
            for service in rendered.get("services", {}).values()
            if isinstance(service, dict) and isinstance(service.get("image"), str)
        } | {'nginx:1.27-alpine'})
        entries = [
            {
                "image": image,
                "image_id": "sha256:" + sha256(image.encode("utf-8")),
                "platform": "linux/amd64",
                "source_commit": LEGACY_SOURCE,
                "archive": image.replace("/", "_").replace(":", "_") + ".tar",
                "sha256":'d'*64,"repo_digest":image+'@sha256:'+'e'*64,
                "build_mode":'online' if image.startswith('remote-ops/') else 'official',
                "baseline_image_id":"","baseline_original_revision":"","baseline_reference":"",
            }
            for image in images
        ]
        manifest = (json.dumps(entries,indent=2)+'\n').encode()
        (offline / "MANIFEST.json").write_bytes(manifest)
        (offline / "MANIFEST.sha256").write_text(
            f"{sha256(manifest)}  MANIFEST.json\n", encoding="ascii"
        )
        (offline / "SOURCE-COMMIT.txt").write_text(LEGACY_SOURCE + "\n", encoding="ascii")

    @staticmethod
    def _status_output(worker_id: str, *, mode: str = "ON") -> str:
        enabled = mode == "ON"
        worker_state = "RUNNING" if enabled else "NONE" if mode == "NONE" else "STOPPED"
        return "\n".join([
            "RESULT: PASS", "CODE: STATUS_OK",
            "FENCE_STATE: CONFIRMED_TRUE" if enabled else "FENCE_STATE: CONFIRMED_FALSE",
            "DRAIN_STATE: NOT_ATTEMPTED", "SCHEMA_OK: true", "DB_TIME_OK: true",
            f"ENABLED: {'true' if enabled else 'false'}", "TIME_BLOCK: false", "OWNER_PRESENT: false",
            "CLAIM_ACTIVE: false", "PENDING_PRESENT: false", "CIRCUIT_ACTIVE: false",
            "CONSECUTIVE_FAILURES: 0", "HEARTBEAT_AGE_SECONDS: NONE",
            "PENDING_DEADLINE_AGE_SECONDS: NONE", "LAST_CONTROL_RESULT: NONE",
            "LAST_CONTROL_REASON: NONE", "",
        ])

    @staticmethod
    def _inspect_outputs(mode: str) -> dict[str, str]:
        enabled = mode == "ON"
        fence = "CONFIRMED_TRUE" if enabled else "CONFIRMED_FALSE"
        return {
            "schema": "RESULT: PASS\nCODE: CONTROL_SCHEMA_OK\nFENCE_STATE: UNKNOWN\nDRAIN_STATE: NOT_ATTEMPTED\n",
            "preflight": f"RESULT: PASS\nCODE: ACTIVATION_PREFLIGHT_OK\nFENCE_STATE: {fence}\nDRAIN_STATE: NOT_ATTEMPTED\n",
            "fence": f"RESULT: PASS\nCODE: FENCE_READ_OK\nFENCE_STATE: {fence}\nDRAIN_STATE: NOT_ATTEMPTED\n",
            "drain": "RESULT: PASS\nCODE: DRAIN_SNAPSHOT_OK\nFENCE_STATE: CONFIRMED_FALSE\nDRAIN_STATE: CONFIRMED\n",
        }

    @staticmethod
    def _apply_outputs(mode: str) -> dict[str, str]:
        return {
            "disable": "RESULT: PASS\nCODE: CONTROL_CHANGED\nFENCE_STATE: CONFIRMED_FALSE\nDRAIN_STATE: NOT_ATTEMPTED\n",
            "enable": "RESULT: PASS\nCODE: CONTROL_CHANGED\nFENCE_STATE: CONFIRMED_TRUE\nDRAIN_STATE: NOT_ATTEMPTED\n",
        }

    @staticmethod
    def _reader_payload(package, runtime_root, actual_root, values, values_path, approval_root, host_bin, ids):
        now = datetime.now(timezone.utc)
        return {
            "task": "GOV-V2-04A", "operation_id": OPERATION, "environment": "synthetic",
            "source_commit": LEGACY_SOURCE, "version_root": str(package),
            "manifest_sha256": sha256((package / "MANIFEST-SHA256.txt").read_bytes()),
            "container_ids": ids, "host_runtime": {"python": str(host_bin / "python3"), "path": [str(host_bin), "/usr/local/bin", "/usr/bin"]},
            "window": {"status": "APPROVED", "contract": "GOV04", "exclusive": True,
                       "operation_id": OPERATION, "environment": "synthetic",
                       "project": values["COMPOSE_PROJECT_NAME"],
                       "source_commit": LEGACY_SOURCE, "version_root": str(package),
                       "opens_at": (now - timedelta(minutes=1)).isoformat(),
                       "expires_at": (now + timedelta(hours=1)).isoformat()},
            "actual_binding": {"approval_id": APPROVAL, "approval_sha256": ""},
        }

    @staticmethod
    def _write_actual_approval(
        payload,
        actual_root,
        standard_root,
        values_path,
        approval_root,
        *,
        standard_roles: set[str] = frozenset(),
        compatibility_structure: bool = False,
        source_roots: dict[str, Path] | None = None,
    ):
        def descriptor(path, root, private):
            return {"path": str(path), "resolve_root": str(root), "sha256": sha256(path.read_bytes()),
                    "identity": file_identity(path)}
        now = datetime.now(timezone.utc)
        if compatibility_structure:
            if source_roots is None:
                raise AssertionError("compatibility source roots are required")
            role_sources = FullDefaultReaderLinuxTests._compatibility_role_sources()
            sources = {
                name: {
                    "env": descriptor(source / ".env", source, True),
                    "compose": descriptor(source / "docker-compose.yml", source, False),
                }
                for name, source in source_roots.items()
            }
            generated_compose = {
                "contract": "GOV-V2-04C-GENERATED-COMPOSE-v1",
                "operation_id": payload["operation_id"],
                "environment": payload["environment"],
                "project": payload["window"]["project"],
                "source_commit": LEGACY_SOURCE,
                "version_root": payload["version_root"],
                "manifest_sha256": payload["manifest_sha256"],
                "relative_path": "deploy/p2-003/docker-compose.yml",
                "file": descriptor(
                    Path(payload["version_root"]) / "deploy" / "p2-003" / "docker-compose.yml",
                    Path(payload["version_root"]) / "deploy" / "p2-003",
                    False,
                ),
            }
            roles = {
                role: {"source": role_sources[role], "cid": cid}
                for role, cid in payload["container_ids"].items()
            }
        else:
            roles = {
                role: {"source": "standard" if role in standard_roles else "actual", "cid": cid}
                for role, cid in payload["container_ids"].items()
            }
            sources = {
                "actual": {
                    "env": descriptor(actual_root / ".env", actual_root, True),
                    "compose": descriptor(actual_root / "docker-compose.yml", actual_root, False),
                },
                "standard": {
                    "env": descriptor(standard_root / ".env", standard_root, True),
                    "compose": descriptor(standard_root / "docker-compose.yml", standard_root, False),
                },
            }
            generated_compose = None
        approval = {
            "contract": "GOV-V2-04A-ACTUAL-v1", "status": "APPROVED", "approved_by": "PM",
            "pm_task_ref": "GOV-V2-04A-默认读取与停止事实集中修复-20261010", "decision_ref": "repair-a01-a04",
            "operation_id": OPERATION, "environment": "synthetic", "source_commit": LEGACY_SOURCE,
            "version_root": payload["version_root"], "sampled_at": (now - timedelta(seconds=10)).isoformat(),
            "expires_at": (now + timedelta(minutes=30)).isoformat(),
            "values": descriptor(values_path, actual_root, True),
            "roles": roles,
            "sources": sources,
        }
        if generated_compose is not None:
            approval["generated_compose"] = generated_compose
        request = {key: value for key, value in payload.items() if key != "actual_binding"}
        approval["request_sha256"] = sha256(canonical_bytes(request))
        raw = canonical_bytes(approval)
        path = approval_root / f"{APPROVAL}.json"
        path.write_bytes(raw); path.chmod(0o600)
        payload["actual_binding"]["approval_sha256"] = sha256(raw)


if __name__ == "__main__":
    unittest.main()
