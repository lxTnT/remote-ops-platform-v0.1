from __future__ import annotations

import io
import json
import os
import sys
import tarfile
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

TOOLS = Path(__file__).parents[1]
TESTS = Path(__file__).parent
for entry in (str(TOOLS), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release import application as application_module  # noqa: E402
from runtime_release import material as material_module  # noqa: E402
from runtime_release.cli import main  # noqa: E402
from runtime_release.config import (  # noqa: E402
    CurrentConfigStore,
    parse_env,
    SourceIdentity,
    SubprocessComposeRenderer,
    synthetic_role_snapshots_from_compose,
)
from runtime_release.layout import resolve_layout  # noqa: E402
from runtime_release.material import prepare_release, verify_release  # noqa: E402
from runtime_release.operations import FakeActionAdapter  # noqa: E402
from test_runtime_release_config import (  # noqa: E402
    Resolver,
    actual_env_text,
    actual_values,
    render_env,
    role_snapshots,
)
import test_runtime_release_material as material_tests  # noqa: E402


def _layout_verifier(
    root: Path, *, expected_source: str | None = None
) -> SimpleNamespace:
    layout = resolve_layout(root, expected_source=expected_source)
    return SimpleNamespace(root=layout.root, layout=layout)


class FakeRenderer:
    def render_json(
        self,
        compose_text: str,
        env: dict[str, str],
        *,
        project_directory: str | None = None,
    ) -> dict[str, object]:
        del compose_text
        services: dict[str, object] = {}
        secrets = {}
        for role, snapshot in _integration_roles().items():
            environment = dict(snapshot.environment)
            if role == "api":
                environment["APP_CORS_ORIGINS"] = env.get("APP_CORS_ORIGINS", "")
            service: dict[str, object] = {'environment': environment, 'command': list(snapshot.command),
                'user': snapshot.user, 'ports': [item.to_mapping() for item in snapshot.ports],
                'networks': {item.name: {key: value for key, value in item.to_mapping().items() if key != 'name'}
                             for item in snapshot.networks},
                'volumes': [item.to_mapping() for item in snapshot.volumes]}
            if snapshot.image:
                service['image'] = snapshot.image
            for volume in service['volumes']:
                if volume.get('type') == 'bind' and project_directory and not os.path.isabs(volume['source']):
                    volume['source'] = os.path.normpath(os.path.join(project_directory, volume['source']))
            if snapshot.secret_refs:
                service["secrets"] = [
                    {'source': item.compose_name, 'target': item.target or item.compose_name} for item in snapshot.secret_refs
                ]
                for item in snapshot.secret_refs:
                    source = env[item.source_key]
                    if project_directory and not os.path.isabs(source):
                        source = os.path.join(project_directory, source)
                    secrets[item.compose_name] = {'file': source}
            if snapshot.bind_refs and not snapshot.volumes:
                service["volumes"] = list(snapshot.bind_refs)
            services[role] = service
        return {'services': services, 'secrets': secrets}


def _integration_roles():
    roles = role_snapshots(actual=True)
    roles['api'] = replace(roles['api'], environment={**roles['api'].environment,
                            'APP_CORS_ORIGINS': actual_values()['APP_CORS_ORIGINS']})
    return roles


class IntegrationApplication(RuntimeApplication):
    last_adapter: FakeActionAdapter | None = None

    def __init__(self, registry_root, environment, version_root=None):
        adapter = FakeActionAdapter(db_enabled=False, env_enabled=True)
        type(self).last_adapter = adapter
        super().__init__(
            registry_root,
            environment,
            version_root,
            renderer=FakeRenderer(),
            adapter=adapter,
            material_verifier=_layout_verifier,
        )


@unittest.skipUnless(
    os.name == "posix",
    "real private registry and atomic publication gate is POSIX-only",
)
class RuntimeReleaseIntegrationTests(unittest.TestCase):
    def _use_repository_compose_material(
        self, material: material_tests.MaterialTests
    ) -> Path:
        """Rebind the complete synthetic material fixture to the real template.

        ``MaterialTests`` deliberately starts with a tiny Compose file.  The
        facade integration case needs the actual role graph, so update every
        source and native receipt that participates in ``verify_release``
        before preparing the candidate.  This keeps the material verifier on
        its normal path instead of injecting a layout-only verifier.
        """
        source_compose = (
            Path(__file__).parents[2] / "deploy" / "p2-003" / "docker-compose.yml"
        )
        target_compose = (
            material.source_root / "deploy" / "p2-003" / "docker-compose.yml"
        )
        target_compose.write_bytes(source_compose.read_bytes())

        source_entries = [
            (Path(relative), path)
            for relative, path in material_module._source_consumed_paths(
                material.source_root
            )
        ]
        source_manifest = "".join(
            f"{sha256(path.read_bytes()).hexdigest()}  {relative.as_posix()}\n"
            for relative, path in sorted(source_entries)
        )
        (material.source_root / "SOURCE-MANIFEST-SHA256.txt").write_bytes(
            source_manifest.encode("ascii")
        )
        source_modes = {
            relative.as_posix(): 0o644 for relative, _path in source_entries
        }
        with tarfile.open(material.source_archive, "w:") as archive:
            for relative, path in source_entries:
                payload = path.read_bytes()
                info = tarfile.TarInfo(relative.as_posix())
                info.mode = 0o644
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        material.source_digest = material_tests._source_tree_digest(
            material.source_root,
            tuple(sorted(source_modes)),
            source_modes,
        )
        material.archive_digest = sha256(
            material.source_archive.read_bytes()
        ).hexdigest()
        native_result_path = material.native / "result.json"
        native_result = json.loads(native_result_path.read_text(encoding="utf-8"))
        source_receipt = native_result["phase_results"]["SOURCE"]["source"]
        source_receipt["source_digest"] = material.source_digest
        source_receipt["archive_digest"] = material.archive_digest
        native_result_path.write_text(json.dumps(native_result), encoding="utf-8")
        return source_compose

    def _fixture(self, root: Path) -> tuple[Path, Path, SourceIdentity]:
        base = root / "registry"
        registry = base / "synthetic"
        version = root / "version"
        base.mkdir(mode=0o755)
        registry.mkdir(mode=0o700)
        version.mkdir(mode=0o755)
        (version / "scripts").mkdir(mode=0o755)
        (version / "templates").mkdir(mode=0o755)
        source_commit = "a" * 40
        source = SourceIdentity(version_root=str(version), source_commit=source_commit)
        marker = version / "scripts" / "marker.txt"
        marker.write_bytes(b"synthetic\n")
        (version / "SOURCE-COMMIT.txt").write_bytes(
            (source_commit + "\n").encode("ascii")
        )
        (version / "VERSION.json").write_bytes(
            (
                json.dumps(
                    {
                        "schema_version": 2,
                        "layout": "flat-v2",
                        "product_version": "v2",
                        "source_commit": source_commit,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        template = version / "templates" / "docker-compose.yml"
        template.write_bytes(b"services: {}\n")
        manifest = {
            "SOURCE-COMMIT.txt": sha256(
                (version / "SOURCE-COMMIT.txt").read_bytes()
            ).hexdigest(),
            "VERSION.json": sha256((version / "VERSION.json").read_bytes()).hexdigest(),
            "scripts/marker.txt": sha256(marker.read_bytes()).hexdigest(),
            "templates/docker-compose.yml": sha256(template.read_bytes()).hexdigest(),
        }
        (version / "MANIFEST-SHA256.txt").write_bytes(
            "".join(f"{digest}  {name}\n" for name, digest in manifest.items()).encode(
                "ascii"
            )
        )
        env_path = version / ".env"
        env_path.write_bytes(actual_env_text().encode("utf-8"))
        env_path.chmod(0o600)
        (version / "docker-compose.yml").write_bytes(b"services: {}\n")
        return base, version, source

    def _snapshot(
        self, path: Path, source: SourceIdentity, values: dict[str, str], revision: str, roles=None
    ) -> None:
        payload = {
            "environment": "synthetic",
            "source": source.to_mapping(),
            "values": values,
            "role_values": {
                role: snapshot.to_mapping()
                for role, snapshot in (roles or _integration_roles()).items()
            },
            "sampled_at": "synthetic",
        }
        path.write_bytes(json.dumps(payload, sort_keys=True).encode("utf-8"))
        path.chmod(0o600)

    def _run(self, base: Path, version: Path, *args: str) -> dict[str, object]:
        output = io.StringIO()
        error = io.StringIO()
        code = main(
            [
                "--registry-root",
                str(base),
                "--environment",
                "synthetic",
                "--version-directory",
                str(version),
                *args,
            ],
            application_factory=IntegrationApplication,
            stdout=output,
            stderr=error,
        )
        self.assertEqual(code, 0, error.getvalue())
        return json.loads(output.getvalue())

    def _run_failure(self, base: Path, version: Path, *args: str) -> dict[str, object]:
        output = io.StringIO()
        error = io.StringIO()
        code = main(
            [
                "--registry-root",
                str(base),
                "--environment",
                "synthetic",
                "--version-directory",
                str(version),
                *args,
            ],
            application_factory=IntegrationApplication,
            stdout=output,
            stderr=error,
        )
        self.assertEqual(code, 1, output.getvalue())
        return json.loads(error.getvalue())

    def test_cli_import_plan_apply_uses_real_store_and_paired_files_without_pve(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base, version, source = self._fixture(root)
            snapshots = base / "synthetic" / "snapshots"
            snapshots.mkdir(mode=0o700)
            values = actual_values()
            r1_snapshot = snapshots / "r1.json"
            self._snapshot(r1_snapshot, source, values, "r1")
            imported = self._run(
                base,
                version,
                "config",
                "import",
                "--snapshot",
                str(r1_snapshot),
                "--revision",
                "r1",
            )
            self.assertEqual(imported["status"], "IMPORTED")
            store = CurrentConfigStore(base / "synthetic", environment="synthetic")
            r1 = store.read_revision("r1")
            store.bootstrap(r1)
            self.assertEqual(Path(r1.source.version_root).resolve(), version.resolve())
            status = self._run(base, version, "status")
            self.assertEqual(status["status"], "OK")
            self.assertEqual(status["current_config"]["revision"], "r1")
            self.assertEqual(
                status["current_config"]["source_commit"], source.source_commit
            )
            self.assertTrue(status["actual"]["env_enabled"])
            logs = self._run(base, version, "logs", "--services", "api")
            self.assertEqual(logs["status"], "OK")
            self.assertEqual(logs["affected_services"], ["api"])
            self.assertEqual(logs["log_lines_examined"], 0)
            self.assertEqual(logs["reason_counts"], {})
            owner = base / "synthetic" / "owner"
            owner.mkdir(mode=0o700)
            owner_payload = {
                "key": "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
                "value": True,
                "raw_hex": (version / ".env").read_bytes().hex(),
                "version_root": str(version),
                "source_commit": source.source_commit,
                "config_revision": "r1",
                "trusted": True,
                "completed": True,
                "producer": "initial_import",
                "accepted": True,
                "owner_uid": 0,
            }
            owner_file = owner / "current.json"
            owner_file.write_bytes(
                json.dumps(owner_payload, sort_keys=True).encode("utf-8")
            )
            owner_file.chmod(0o600)
            target_values = dict(values)
            target_values["APP_CORS_ORIGINS"] = '["https://target.invalid/"]'
            r2_snapshot = snapshots / "r2.json"
            self._snapshot(r2_snapshot, source, target_values, "r2")
            self._run(
                base,
                version,
                "config",
                "import",
                "--snapshot",
                str(r2_snapshot),
                "--revision",
                "r2",
            )
            self.assertEqual(
                Path(store.read_revision("r2").source.version_root).resolve(),
                version.resolve(),
            )
            plan_file = base / "synthetic" / "journal" / "config-plan.json"
            plan_file.parent.mkdir(mode=0o700)
            planned = self._run(
                base,
                version,
                "config",
                "plan",
                "--base-revision",
                "r1",
                "--target-revision",
                "r2",
                "--fields",
                "APP_CORS_ORIGINS",
                "--output",
                str(plan_file),
            )
            self.assertEqual(planned["status"], "PLANNED")
            applied = self._run(
                base, version, "config", "apply", "--plan", str(plan_file)
            )
            self.assertEqual(applied["status"], "COMMITTED")
            self.assertEqual(store.current().revision, "r2")
            self.assertIn(b"target.invalid", (version / ".env").read_bytes())
            operation_id = applied["operation_id"]
            metadata = json.loads(
                (
                    base
                    / "synthetic"
                    / "journal"
                    / operation_id
                    / "files"
                    / "metadata.json"
                ).read_text()
            )
            self.assertEqual(metadata["status"], "PUBLISHED")
            self.assertTrue(metadata["env_published"])
            self.assertTrue(metadata["compose_published"])
            self.assertIn("up", IntegrationApplication.last_adapter.calls)
            self.assertNotIn("disable", IntegrationApplication.last_adapter.calls)
            self.assertNotIn("enable", IntegrationApplication.last_adapter.calls)
            self.assertNotIn("observe", IntegrationApplication.last_adapter.calls)
            self.assertEqual(
                IntegrationApplication.last_adapter.service_argv[-1], "api"
            )

    def test_cli_full_material_import_plan_apply_uses_real_compose_renderer(self):
        compose_executable = os.environ.get("REMOTEOPS_TEST_COMPOSE")
        if not compose_executable:
            self.skipTest("REMOTEOPS_TEST_COMPOSE is unavailable")
        material = material_tests.MaterialTests()
        material.setUp()
        self.addCleanup(material.doCleanups)
        compose_source = self._use_repository_compose_material(material)
        output = material.root / "releases" / "v2-candidate-1"
        result = prepare_release(
            material.native,
            output_root=output,
            source_commit="a" * 40,
            version="v2.0.0-rc.1",
            source_root=material.source_root,
            change_notes="integration\n",
        )
        self.assertEqual(result.status, "MATERIAL_READY")
        self.assertEqual(
            verify_release(
                output, expected_source="a" * 40, expected_version="v2.0.0-rc.1"
            ).status,
            "MATERIAL_READY",
        )
        (output / "docker-compose.yml").write_bytes(compose_source.read_bytes())
        output_env = output / ".env"
        output_env.write_bytes(actual_env_text().encode("utf-8"))
        output_env.chmod(0o600)
        base = material.root / "registry"
        registry = base / "synthetic"
        base.mkdir(mode=0o755)
        registry.mkdir(mode=0o700)
        owner = registry / "owner"
        owner.mkdir(mode=0o700)
        source = SourceIdentity(version_root=str(output), source_commit="a" * 40)
        snapshot = registry / "snapshot.json"
        actual_model = SubprocessComposeRenderer(executable=compose_executable).render_json(
            compose_source.read_text(), actual_values(), project_directory=str(output))
        complete_roles = synthetic_role_snapshots_from_compose(actual_model, actual_values())
        self._snapshot(snapshot, source, actual_values(), "r1", roles=complete_roles)

        class RecordingComposeRenderer(SubprocessComposeRenderer):
            renders: list[dict[str, object]] = []

            def render_json(self, compose_text, env, *, project_directory=None):
                rendered = super().render_json(
                    compose_text,
                    env,
                    project_directory=project_directory,
                )
                type(self).renders.append(rendered)
                return rendered

        RecordingComposeRenderer.renders = []

        class ComposeApplication(RuntimeApplication):
            last_adapter: FakeActionAdapter | None = None

            def __init__(self, registry_root, environment, version_root=None):
                adapter = FakeActionAdapter(db_enabled=False, env_enabled=True)
                type(self).last_adapter = adapter
                super().__init__(
                    registry_root,
                    environment,
                    version_root,
                    renderer=RecordingComposeRenderer(executable=compose_executable),
                    adapter=adapter,
                )

        def run(*args: str) -> dict[str, object]:
            out, err = io.StringIO(), io.StringIO()
            code = main(
                [
                    "--registry-root",
                    str(base),
                    "--environment",
                    "synthetic",
                    "--version-directory",
                    str(output),
                    *args,
                ],
                application_factory=ComposeApplication,
                stdout=out,
                stderr=err,
            )
            self.assertEqual(code, 0, err.getvalue())
            return json.loads(out.getvalue())

        imported = run(
            "config", "import", "--snapshot", str(snapshot), "--revision", "r1"
        )
        self.assertEqual(imported["status"], "IMPORTED")
        store = CurrentConfigStore(registry, environment="synthetic")
        r1 = store.read_revision("r1")
        generated_env = render_env(r1, capability_resolver=Resolver(value=True))
        output_env.write_bytes(generated_env.encode("utf-8"))
        output_env.chmod(0o600)
        store.bootstrap(r1)
        native_tag = result.version_record["image_tag"]
        self.assertEqual(r1.values["API_IMAGE"], f"remote-ops/api:{native_tag}")
        self.assertEqual(r1.values["GATEWAY_IMAGE"], f"remote-ops/gateway:{native_tag}")
        self.assertEqual(r1.values["FRONTEND_IMAGE"], f"remote-ops/frontend:{native_tag}")
        self.assertEqual(r1.values["FE012_21_IMAGE_REVISION"], "a" * 40)
        self.assertEqual(
            r1.values["GUACAMOLE_EXTENSION_JAR_HOST_PATH"],
            str(output / "extensions" / "remote-ops-guacamole.jar"),
        )
        self.assertEqual(
            r1.values["GUACAMOLE_EXTENSION_JAR_SHA256"],
            result.version_record["jar"]["sha256"],
        )
        self.assertEqual(r1.values["OFFLINE_IMAGE_DIR"], str(output / "offline-images"))
        owner_payload = {
            "key": "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
            "value": True,
            "raw_hex": (output / ".env").read_bytes().hex(),
            "version_root": str(output),
            "source_commit": "a" * 40,
            "config_revision": "r1",
            "trusted": True,
            "completed": True,
            "producer": "initial_import",
            "accepted": True,
            "owner_uid": 0,
        }
        owner_file = owner / "current.json"
        owner_file.write_bytes(json.dumps(owner_payload, sort_keys=True).encode())
        owner_file.chmod(0o600)
        values = actual_values()
        values["APP_CORS_ORIGINS"] = '["https://integration.invalid/"]'
        target_snapshot = registry / "snapshot-r2.json"
        self._snapshot(target_snapshot, source, values, "r2", roles=complete_roles)
        run("config", "import", "--snapshot", str(target_snapshot), "--revision", "r2")
        plan_file = registry / "journal" / "config-plan.json"
        plan_file.parent.mkdir(mode=0o700)
        planned = run(
            "config",
            "plan",
            "--base-revision",
            "r1",
            "--target-revision",
            "r2",
            "--fields",
            "APP_CORS_ORIGINS",
            "--output",
            str(plan_file),
        )
        self.assertEqual(planned["status"], "PLANNED")
        applied = run("config", "apply", "--plan", str(plan_file))
        self.assertEqual(applied["status"], "COMMITTED")
        self.assertEqual(store.current().revision, "r2")
        self.assertIn("up", ComposeApplication.last_adapter.calls)
        self.assertNotIn("disable", ComposeApplication.last_adapter.calls)
        self.assertNotIn("enable", ComposeApplication.last_adapter.calls)
        self.assertNotIn("observe", ComposeApplication.last_adapter.calls)
        self.assertGreaterEqual(len(RecordingComposeRenderer.renders), 2)
        before = RecordingComposeRenderer.renders[0].get("services", {})
        after = RecordingComposeRenderer.renders[1].get("services", {})
        self.assertIsInstance(before, dict)
        self.assertIsInstance(after, dict)
        expected_services = {
            name
            for name in set(before) | set(after)
            if before.get(name) != after.get(name)
            and after.get(name, {}).get("restart") != "no"
        }
        service_start = ComposeApplication.last_adapter.service_argv.index("--no-deps") + 1
        actual_services = set(ComposeApplication.last_adapter.service_argv[service_start:])
        self.assertEqual(actual_services, expected_services)
        self.assertIn("api", actual_services)
        self.assertIn("sync-worker", actual_services)
        self.assertNotIn(
            "app-migrate", actual_services,
            "restart=no jobs must remain excluded from service startup",
        )

    def test_cli_reconcile_adopt_restore_and_stale_plan_use_disk_facts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base, version, source = self._fixture(root)
            registry = base / "synthetic"
            snapshots = registry / "snapshots"
            snapshots.mkdir(mode=0o700)
            values = actual_values()
            r1_snapshot = snapshots / "r1.json"
            self._snapshot(r1_snapshot, source, values, "r1")
            self._run(
                base,
                version,
                "config",
                "import",
                "--snapshot",
                str(r1_snapshot),
                "--revision",
                "r1",
            )
            store = CurrentConfigStore(registry, environment="synthetic")
            store.bootstrap(store.read_revision("r1"))

            owner = registry / "owner"
            owner.mkdir(mode=0o700)
            owner_file = owner / "current.json"
            owner_file.write_bytes(
                json.dumps(
                    {
                        "key": "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
                        "value": True,
                        "raw_hex": (version / ".env").read_bytes().hex(),
                        "version_root": str(version),
                        "source_commit": source.source_commit,
                        "config_revision": "r1",
                        "trusted": True,
                        "completed": True,
                        "producer": "initial_import",
                        "accepted": True,
                        "owner_uid": 0,
                    },
                    sort_keys=True,
                ).encode("utf-8")
            )
            owner_file.chmod(0o600)

            target_values = dict(values)
            target_values["APP_CORS_ORIGINS"] = '["https://target.invalid/"]'
            r2_snapshot = snapshots / "r2.json"
            self._snapshot(r2_snapshot, source, target_values, "r2")
            self._run(
                base,
                version,
                "config",
                "import",
                "--snapshot",
                str(r2_snapshot),
                "--revision",
                "r2",
            )
            plan_file = registry / "journal" / "config-plan.json"
            plan_file.parent.mkdir(mode=0o700)
            planned = self._run(
                base,
                version,
                "config",
                "plan",
                "--base-revision",
                "r1",
                "--target-revision",
                "r2",
                "--fields",
                "APP_CORS_ORIGINS",
                "--output",
                str(plan_file),
            )
            self.assertEqual(planned["status"], "PLANNED")

            env_path = version / ".env"
            drifted = "".join(
                'APP_CORS_ORIGINS=["https://drift.invalid/"]\n'
                if line.startswith("APP_CORS_ORIGINS=")
                else line
                for line in env_path.read_text(encoding="utf-8").splitlines(
                    keepends=True
                )
            )
            env_path.write_bytes(drifted.encode("utf-8"))
            env_path.chmod(0o600)
            stale = self._run_failure(
                base, version, "config", "apply", "--plan", str(plan_file)
            )
            self.assertEqual(stale["code"], "CONFIG_PLAN_STALE")

            adopted = self._run(
                base,
                version,
                "config",
                "reconcile",
                "--action-choice",
                "adopt",
                "--fields",
                "APP_CORS_ORIGINS",
                "--target-revision",
                "r2",
            )
            self.assertEqual(adopted["status"], "RECONCILED")
            adopted_revision = store.read_revision(str(adopted["revision"]))
            self.assertEqual(
                adopted_revision.values["APP_CORS_ORIGINS"],
                '["https://drift.invalid/"]',
            )
            self.assertTrue(Path(str(adopted["output_path"])).is_file())

            restored = self._run(
                base,
                version,
                "config",
                "reconcile",
                "--action-choice",
                "restore",
                "--fields",
                "APP_CORS_ORIGINS",
                "--target-revision",
                "r2",
            )
            self.assertEqual(restored["status"], "RECONCILED")
            restored_revision = store.read_revision(str(restored["revision"]))
            self.assertEqual(
                restored_revision.values["APP_CORS_ORIGINS"], values["APP_CORS_ORIGINS"]
            )
            self.assertTrue(Path(str(restored["output_path"])).is_file())

    def test_unknown_compose_publication_resumes_in_new_facade_without_replay(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base, version, source = self._fixture(root)
            registry = base / "synthetic"
            snapshots = registry / "snapshots"
            snapshots.mkdir(mode=0o700)
            values = actual_values()
            r1_snapshot = snapshots / "r1.json"
            self._snapshot(r1_snapshot, source, values, "r1")
            self._run(
                base,
                version,
                "config",
                "import",
                "--snapshot",
                str(r1_snapshot),
                "--revision",
                "r1",
            )
            store = CurrentConfigStore(registry, environment="synthetic")
            store.bootstrap(store.read_revision("r1"))
            owner = registry / "owner"
            owner.mkdir(mode=0o700)
            owner_file = owner / "current.json"
            owner_file.write_bytes(
                json.dumps(
                    {
                        "key": "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
                        "value": True,
                        "raw_hex": (version / ".env").read_bytes().hex(),
                        "version_root": str(version),
                        "source_commit": source.source_commit,
                        "config_revision": "r1",
                        "trusted": True,
                        "completed": True,
                        "producer": "initial_import",
                        "accepted": True,
                        "owner_uid": 0,
                    },
                    sort_keys=True,
                ).encode("utf-8")
            )
            owner_file.chmod(0o600)

            target_values = dict(values)
            target_values["API_BIND_PORT"] = "8011"
            r2_snapshot = snapshots / "r2.json"
            self._snapshot(r2_snapshot, source, target_values, "r2")
            self._run(
                base,
                version,
                "config",
                "import",
                "--snapshot",
                str(r2_snapshot),
                "--revision",
                "r2",
            )
            plan_file = registry / "journal" / "config-plan.json"
            plan_file.parent.mkdir(mode=0o700)
            self._run(
                base,
                version,
                "config",
                "plan",
                "--base-revision",
                "r1",
                "--target-revision",
                "r2",
                "--fields",
                "API_BIND_PORT",
                "--output",
                str(plan_file),
            )
            plan_payload = json.loads(plan_file.read_text(encoding="utf-8"))
            self.assertEqual(plan_payload["operation_plan"]["services"], [])

            original_atomic_write = application_module.atomic_write
            fault = {"remaining": True}

            def fail_compose_once(path, data, **kwargs):
                if (
                    fault["remaining"]
                    and Path(path).resolve()
                    == (version / "docker-compose.yml").resolve()
                ):
                    fault["remaining"] = False
                    raise application_module.ReleaseError("PUBLICATION_UNKNOWN")
                return original_atomic_write(path, data, **kwargs)

            with patch.object(
                application_module, "atomic_write", side_effect=fail_compose_once
            ):
                failed = self._run(
                    base, version, "config", "apply", "--plan", str(plan_file)
                )
            self.assertEqual(failed["status"], "UNKNOWN")
            operation_id = str(failed["operation_id"])
            published_values = parse_env(
                (version / ".env").read_text(encoding="utf-8"),
                schema=None,
                allow_unknown=True,
            )
            self.assertEqual(published_values["API_BIND_PORT"], "8011")
            self.assertEqual(
                (version / "docker-compose.yml").read_bytes(), b"services: {}\n"
            )
            self.assertEqual(store.current().revision, "r1")

            resumed = self._run(
                base, version, "deploy", "resume", "--operation-id", operation_id
            )
            self.assertEqual(resumed["status"], "COMMITTED")
            self.assertEqual(store.current().revision, "r2")
            self.assertEqual(IntegrationApplication.last_adapter.calls, [])
            self.assertIn(
                b"services: {}", (version / "docker-compose.yml").read_bytes()
            )


if __name__ == "__main__":
    unittest.main()
