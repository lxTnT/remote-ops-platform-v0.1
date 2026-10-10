from __future__ import annotations

import tempfile
import unittest
import sys
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.application import RuntimeApplication  # noqa: E402
from runtime_release.operations import FakeActionAdapter  # noqa: E402
from runtime_release.operations import OperationPlan  # noqa: E402
from runtime_release.core import ReleaseError  # noqa: E402
from runtime_release.layout import resolve_layout  # noqa: E402


class RuntimeApplicationTests(unittest.TestCase):
    def _fixture(self, root: Path) -> tuple[Path, Path]:
        base = root / "registry"
        registry = base / "synthetic"
        version = root / "version"
        base.mkdir()
        registry.mkdir()
        version.mkdir()
        base.chmod(0o700)
        registry.chmod(0o700)
        version.chmod(0o700)
        (version / "scripts").mkdir()
        (version / "templates").mkdir()
        template = version / "templates" / "docker-compose.yml"
        template.write_bytes(b"services: {}\n")
        marker = version / "scripts" / "marker.txt"
        marker.write_text("synthetic\n", encoding="utf-8")
        source = "a" * 40
        (version / "SOURCE-COMMIT.txt").write_bytes((source + "\n").encode("ascii"))
        (version / "VERSION.json").write_bytes(
            (
                json.dumps(
                    {
                        "schema_version": 2,
                        "layout": "flat-v2",
                        "product_version": "v2",
                        "source_commit": source,
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        digest = hashlib.sha256(marker.read_bytes()).hexdigest()
        version_digest = hashlib.sha256(
            (version / "VERSION.json").read_bytes()
        ).hexdigest()
        source_digest = hashlib.sha256(
            (version / "SOURCE-COMMIT.txt").read_bytes()
        ).hexdigest()
        manifest = (
            f"{source_digest}  SOURCE-COMMIT.txt\n"
            f"{version_digest}  VERSION.json\n"
            f"{digest}  scripts/marker.txt\n"
            f"{hashlib.sha256(template.read_bytes()).hexdigest()}  templates/docker-compose.yml\n"
        )
        (version / "MANIFEST-SHA256.txt").write_bytes(manifest.encode("ascii"))
        (version / ".env").write_bytes(
            b"COMPOSE_PROJECT_NAME='synthetic'\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false\n"
        )
        (version / ".env").chmod(0o600)
        (version / "docker-compose.yml").write_bytes(b"services: {}\n")
        return base, version

    def test_factory_status_uses_explicit_private_registry_and_version_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            app = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=adapter,
                material_verifier=resolve_layout,
            )
            status = app.execute({"command": "status"})
            self.assertEqual(status["version_root"], str(version))
            self.assertEqual(status["actual"]["db_enabled"], False)

    def test_factory_rejects_relative_registry_root(self):
        with self.assertRaisesRegex(ReleaseError, "REGISTRY_ROOT_INVALID"):
            RuntimeApplication(
                Path("relative-registry"),
                "synthetic",
                Path.cwd(),
                adapter=FakeActionAdapter(),
            )

    def test_execute_rejects_unknown_command(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            app = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=FakeActionAdapter(),
                material_verifier=resolve_layout,
            )
            with self.assertRaisesRegex(ReleaseError, "COMMAND_INVALID"):
                app.execute({"command": "unknown"})

    @unittest.skipUnless(
        __import__("os").name == "posix", "root-owned registry restore is POSIX-only"
    )
    def test_restore_off_uses_registry_owned_snapshot_without_cli_snapshot_argument(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            owner_dir = registry / "synthetic" / "owner"
            owner_dir.mkdir(mode=0o700)
            raw = (version / ".env").read_bytes()
            snapshot_path = owner_dir / "current.json"
            snapshot_path.write_text(
                json.dumps(
                    {
                        "key": "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
                        "value": False,
                        "raw_hex": raw.hex(),
                        "version_root": str(version),
                        "source_commit": "a" * 40,
                        "config_revision": "r1",
                        "trusted": True,
                        "completed": True,
                        "producer": "initial_import",
                        "accepted": True,
                        "owner_uid": 0,
                    }
                ),
                encoding="utf-8",
            )
            snapshot_path.chmod(0o600)
            adapter = FakeActionAdapter(db_enabled=False, env_enabled=False)
            app = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=adapter,
                material_verifier=resolve_layout,
            )
            app.store = SimpleNamespace(current=lambda: SimpleNamespace(revision="r1"))
            result = app.execute({"command": "pve restore-off"})
            self.assertEqual(result["status"], "COMMITTED")
            self.assertNotIn("enable", adapter.calls)

    @unittest.skipUnless(
        __import__("os").name == "posix", "paired publication durability is POSIX-only"
    )
    def test_paired_stage_persists_for_new_facade_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            app = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=FakeActionAdapter(),
                renderer=object(),
                material_verifier=resolve_layout,
            )
            source = SimpleNamespace(source_commit="a" * 40)
            revision = SimpleNamespace(revision="r2", source=source, role_values={})
            app.store = SimpleNamespace(read_revision=lambda _revision: revision)
            plan = OperationPlan(
                operation_id="11111111-1111-1111-1111-111111111111",
                kind="config",
                environment="synthetic",
                project="synthetic",
                target_revision="r2",
                version_root=str(version),
                source_commit="a" * 40,
                base_revision="r1",
                metadata={"config_plan": {"target_revision": "r2"}},
            )
            rendered = SimpleNamespace(
                env_text="COMPOSE_PROJECT_NAME='synthetic'\nNEW='value'\n",
                compose_text="services: {}\n",
                compose_json={"services": {}},
                compose_fingerprint="c" * 64,
                to_mapping=lambda: {"env_fingerprint": "e" * 64},
            )
            with patch(
                "runtime_release.application.build_compose_render",
                return_value=rendered,
            ):
                staged = app._publish_config_files(plan, "stage")
            self.assertTrue(staged.fields["staged"])
            second = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=FakeActionAdapter(),
                material_verifier=resolve_layout,
            )
            second.store = SimpleNamespace(read_revision=lambda _revision: revision)
            with patch(
                "runtime_release.application.build_compose_render",
                return_value=rendered,
            ):
                published = second._publish_config_files(plan, "publish")
            self.assertTrue(published.fields["published"])
            self.assertIn(b"NEW='value'", (version / ".env").read_bytes())

    @unittest.skipUnless(
        __import__("os").name == "posix", "paired publication fault gate is POSIX-only"
    )
    def test_second_file_publication_unknown_retains_stage_and_resumes_without_restage(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            app = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=FakeActionAdapter(),
                renderer=object(),
                material_verifier=resolve_layout,
            )
            source = SimpleNamespace(source_commit="a" * 40)
            revision = SimpleNamespace(revision="r2", source=source, role_values={})
            app.store = SimpleNamespace(read_revision=lambda _revision: revision)
            plan = OperationPlan(
                operation_id="22222222-2222-2222-2222-222222222222",
                kind="config",
                environment="synthetic",
                project="synthetic",
                target_revision="r2",
                version_root=str(version),
                source_commit="a" * 40,
                base_revision="r1",
                metadata={"config_plan": {"target_revision": "r2"}},
            )
            rendered = SimpleNamespace(
                env_text="COMPOSE_PROJECT_NAME='synthetic'\nNEW='value'\n",
                compose_text="services:\n  api: {}\n",
                compose_json={"services": {"api": {}}},
                compose_fingerprint="c" * 64,
                to_mapping=lambda: {"env_fingerprint": "e" * 64},
            )
            with patch(
                "runtime_release.application.build_compose_render",
                return_value=rendered,
            ):
                app._publish_config_files(plan, "stage")
            from runtime_release import core

            real_atomic = core.atomic_write

            def fail_compose(path, *args, **kwargs):
                if Path(path) == version / "docker-compose.yml":
                    raise ReleaseError("PUBLICATION_UNKNOWN")
                return real_atomic(path, *args, **kwargs)

            with patch(
                "runtime_release.application.atomic_write", side_effect=fail_compose
            ):
                failed = app._publish_config_files(plan, "publish")
            self.assertEqual(failed.status, "UNKNOWN")
            self.assertIn(b"NEW='value'", (version / ".env").read_bytes())
            second = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=FakeActionAdapter(),
                material_verifier=resolve_layout,
            )
            second.store = SimpleNamespace(read_revision=lambda _revision: revision)
            resumed = second._publish_config_files(plan, "publish")
            self.assertEqual(resumed.status, "PASS")


if __name__ == "__main__":
    unittest.main()
