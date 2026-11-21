from __future__ import annotations

import tempfile
import unittest
import sys
import hashlib
import json
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.application import (  # noqa: E402
    RuntimeApplication,
    _OwnedCapabilityResolver,
)
from runtime_release.config import (  # noqa: E402
    CONTROLLED_CAPABILITY_KEY, CapabilityRule, ConfigPlan, ConfigRevision, SourceIdentity,
    create_plan, service_effective_config,
    validate_secret_role_isolation,
)
from runtime_release.operations import FakeActionAdapter  # noqa: E402
from runtime_release.operations import OperationPlan  # noqa: E402
from runtime_release.operations import OperationEngine  # noqa: E402
from runtime_release.core import ReleaseError  # noqa: E402
from runtime_release.layout import resolve_layout  # noqa: E402
from runtime_release.owner import OwnedCapabilitySnapshot  # noqa: E402


def _layout_result(
    root: Path, *, expected_source: str | None = None
) -> SimpleNamespace:
    layout = resolve_layout(root, expected_source=expected_source)
    return SimpleNamespace(
        root=layout.root, layout=layout, version_record=layout.version_record
    )


class RuntimeApplicationTests(unittest.TestCase):
    def test_guac_upgrade_checks_distinct_volume_at_plan_and_rechecks_live_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            base, root = self._fixture(Path(directory))
            app = RuntimeApplication(
                base, "synthetic", root, adapter=FakeActionAdapter(),
                renderer=SimpleNamespace(executable="docker", command_path=("/usr/bin",)),
                material_verifier=_layout_result,
            )
            app._complete_material_required = True
            project = {"COMPOSE_PROJECT_NAME": "synthetic"}
            key = "GUAC_MYSQL_VOLUME_NAME"
            old_volume = "synthetic-guac80"
            source = SimpleNamespace(
                source=SourceIdentity(str(root.parent / "old"), "b" * 40),
                values={**project, key: old_volume},
                role_values={"guac-db": SimpleNamespace(image="mysql:8.0")},
            )
            revision = SimpleNamespace(
                revision="target", source=SourceIdentity(str(root), "a" * 40),
                values={}, fingerprint="synthetic-fingerprint",
            )
            app.store = SimpleNamespace(
                current=lambda: SimpleNamespace(revision="source"),
                read_active_selection=lambda: {"version_root": source.source.version_root},
                read_revision={"source": source, "target": revision}.__getitem__,
            )
            (root / "docker-compose.yml").chmod(0o600)
            configured = root / "config" / "CONFIGURED.json"
            configured.parent.mkdir(mode=0o700)

            def configure(extra):
                revision.values = {**project, **extra}
                env = "".join(f"{k}={v}\n" for k, v in revision.values.items()).encode()
                (root / ".env").write_bytes(env)
                configured.write_bytes(json.dumps({
                    "status": "CONFIGURED", "target_revision": "target",
                    "source_commit": revision.source.source_commit, "version_root": str(root),
                    "revision_fingerprint": revision.fingerprint, "base_revision": "source",
                    "env_sha256": hashlib.sha256(env).hexdigest(),
                    "compose_sha256": hashlib.sha256((root / "docker-compose.yml").read_bytes()).hexdigest(),
                }).encode())
                configured.chmod(0o600)

            schema_contract = [
                {"service": "backend", "heads": ["20261029_0027"]},
                {"service": "gateway", "heads": ["0003_fe01221_event_contract"]},
            ]
            with patch.object(app, "_validate_target_layout", return_value=SimpleNamespace(
                version_record={"guac_db_image": "mysql:8.4", "required_db_schemas": schema_contract},
            )), patch(
                "runtime_release.schema_transition.optional_plan", side_effect=lambda plan, source, **kwargs: plan,
            ), patch(
                "runtime_release.source_material.verify_bound_source",
                return_value=SimpleNamespace(version_record={"required_db_schemas": schema_contract}),
            ), patch("runtime_release.c2_producer.DockerSourceReader.service") as lookup, patch(
                "runtime_release.c2_producer.DockerSourceReader.run", return_value=b"",
            ) as consumers:
                for values in ({}, {key: old_volume}):
                    configure(values)
                    with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_VOLUME_REQUIRED"):
                        app.deployplan(target_revision="target", services=("guac-db",))
                configure({key: "synthetic-guac84"})
                with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_SERVICE_REQUIRED"):
                    app.deployplan(target_revision="target")
                lookup.assert_not_called()

                mounted = {"Destination": "/var/lib/mysql", "Type": "volume", "Name": old_volume}
                lookup.return_value = {"Config": {"Image": "mysql:8.0"}, "Mounts": [mounted]}
                payload = app.deployplan(target_revision="target", services=("guac-db",))
                plan = OperationPlan.from_value(payload["operation_plan"])
                self.assertEqual(app._validate_operation_inputs(plan).status, "PASS")
                bad_plan = plan.as_dict()
                bad_plan["metadata"]["profile"] = "unrecognized"
                self.assertEqual(
                    app._validate_operation_inputs(OperationPlan.from_value(bad_plan)).code,
                    "DEPLOY_PROFILE_INVALID",
                )
                consumers.assert_called_with(["ps", "-q", "--filter", f"volume={revision.values[key]}"])
                consumers.return_value = b"unexpected-live-consumer\n"
                self.assertEqual(app._validate_operation_inputs(plan).code, "DEPLOY_GUAC_DB_VOLUME_IN_USE")
                mounted["Name"] = revision.values[key]
                self.assertEqual(
                    app._validate_operation_inputs(plan).code, "DEPLOY_GUAC_DB_SOURCE_UNVERIFIED",
                )

                source.role_values["guac-db"].image = "mysql:8.4"
                del source.values[key]
                modern_default = "remote-ops-p2-003-guac-mysql84"
                lookup.return_value["Config"]["Image"] = "mysql:8.4"
                mounted["Name"] = modern_default
                self.assertEqual(
                    app._validate_operation_inputs(plan).code, "DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN",
                )
                configure({key: old_volume})
                with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN"):
                    app.deployplan(target_revision="target", services=("api",))
                configure({key: modern_default})
                consumers.reset_mock()
                same_volume = app.deployplan(target_revision="target", services=("api",))
                self.assertEqual(app._validate_operation_inputs(
                    OperationPlan.from_value(same_volume["operation_plan"]),
                ).status, "PASS")
                consumers.assert_not_called()

                material = app._validate_target_layout.return_value
                material.version_record = {}
                configure({key: old_volume})
                app.deployplan(target_revision="target", services=("guac-db",))

    def test_guac_config_plan_rebuild_pins_effective_volume_without_needing_live_db(self):
        from test_runtime_release_config import actual_values, role_snapshots

        with tempfile.TemporaryDirectory() as directory:
            registry, root = self._fixture(Path(directory))
            app = RuntimeApplication(registry, "synthetic", root, adapter=FakeActionAdapter(),
                                     material_verifier=_layout_result)
            app._complete_material_required = True
            source = SourceIdentity(str(root), "a" * 40)
            roles = role_snapshots(actual=True)
            roles["guac-db"] = replace(roles["guac-db"], image="mysql:8.4")
            values = actual_values()
            values.pop(CONTROLLED_CAPABILITY_KEY)
            values["COMPOSE_PROJECT_NAME"] = "synthetic"
            key = "GUAC_MYSQL_VOLUME_NAME"
            values.pop(key)
            default_name = "remote-ops-p2-003-guac-mysql84"
            previous_name = "remote-ops-p2-003-guac-mysql80"

            def revision(name, settings):
                return ConfigRevision.from_values(
                    name, "synthetic", source, settings, role_values=roles,
                    capability_rules={CONTROLLED_CAPABILITY_KEY: CapabilityRule(CONTROLLED_CAPABILITY_KEY)},
                )

            base = revision("base", values)
            equivalent = revision("equivalent", {**values, key: default_name})
            wrong = revision("wrong", {**values, key: previous_name})
            app.store = SimpleNamespace(
                current=lambda: SimpleNamespace(revision=base.revision),
                read_revision={r.revision: r for r in (base, equivalent, wrong)}.__getitem__,
            )
            request = {"base_revision": base.revision, "allowed_fields": [key], "plan_id": None}
            material = SimpleNamespace(version_record={"guac_db_image": "mysql:8.4"})
            with patch.object(app, "_validate_target_layout", return_value=material), patch.object(
                app, "_actual_config_values", return_value=base.values,
            ) as observed, patch("runtime_release.c2_producer.DockerSourceReader.service") as lookup:
                with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN"):
                    app.configplan(target_revision=wrong.revision, **request)
                approved = app._make_config_plan(target_revision=equivalent.revision, **request)
                self.assertEqual(app._config_plan_from_mapping(approved.to_mapping()), approved)

                retained = create_plan(base, wrong, allowed_fields=[key])
                operation = app.engine.plan_config(
                    config_plan=retained, metadata={"config_plan": retained.to_mapping()},
                )
                with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN"):
                    app.apply({"operation_plan": operation.as_dict(), "config_plan": retained.to_mapping()})
                self.assertEqual(app._validate_operation_inputs(operation).code,
                                 "DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN")

                with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN"):
                    app.reconcile(base=base.values, current=wrong.values, target=base.values,
                                  target_revision_id=base.revision, action="adopt", fields=[key])
                observed.return_value = wrong.values
                drifted = create_plan(base, equivalent, allowed_fields=[key], current_values=wrong.values)
                with self.assertRaisesRegex(ReleaseError, "DEPLOY_GUAC_DB_SOURCE_UNVERIFIED"):
                    app._config_plan_from_mapping(drifted.to_mapping())
                lookup.assert_not_called()

    def test_owned_capability_resolver_validates_old_baseline_for_new_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_root = root / "old-root"
            new_root = root / "new-root"
            env_path = root / ".env"
            raw = f"{CONTROLLED_CAPABILITY_KEY}=true\nORDINARY=old\n".encode("ascii")
            env_path.write_bytes(raw)
            env_path.chmod(0o600)
            snapshot = OwnedCapabilitySnapshot(
                key=CONTROLLED_CAPABILITY_KEY,
                value=True,
                raw=raw,
                version_root=str(old_root),
                source_commit="a" * 40,
                config_revision="r1",
                trusted=True,
                completed=True,
                producer="initial_import",
                accepted=True,
                owner_uid=0,
            )
            store = SimpleNamespace(
                current=lambda: SimpleNamespace(revision="r1"),
                read_revision=lambda _revision: SimpleNamespace(
                    source=SimpleNamespace(
                        version_root=str(old_root), source_commit="a" * 40
                    )
                ),
            )
            resolver = _OwnedCapabilityResolver(
                environment="synthetic",
                snapshot_path=root / "owner.json",
                env_path=env_path,
                store=store,
                loader=lambda _path: snapshot,
            )
            with patch("runtime_release.application.read_ordinary", return_value=raw):
                observation = resolver.resolve(
                    environment="synthetic",
                    version_root=str(new_root),
                    source_commit="b" * 40,
                    config_revision="r2",
                )
            self.assertTrue(observation.value)
            self.assertEqual(observation.source_commit, "b" * 40)
            self.assertEqual(observation.config_revision, "r2")

            drifted = f"{CONTROLLED_CAPABILITY_KEY}=true\nORDINARY=drifted\n".encode(
                "ascii"
            )
            env_path.write_bytes(drifted)
            with patch(
                "runtime_release.application.read_ordinary", return_value=drifted
            ):
                inherited = resolver.resolve(
                    environment="synthetic",
                    version_root=str(new_root),
                    source_commit="b" * 40,
                    config_revision="r2",
                )
            self.assertTrue(inherited.value)

            cap_changed = (
                f"{CONTROLLED_CAPABILITY_KEY}=false\nORDINARY=drifted\n".encode("ascii")
            )
            env_path.write_bytes(cap_changed)
            with (
                patch(
                    "runtime_release.application.read_ordinary",
                    return_value=cap_changed,
                ),
                self.assertRaisesRegex(ReleaseError, "CAPABILITY_OBSERVATION_STALE"),
            ):
                resolver.resolve(
                    environment="synthetic",
                    version_root=str(new_root),
                    source_commit="b" * 40,
                    config_revision="r2",
                )

    def test_legacy_window_requires_bound_operation_and_finite_expiry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            app = RuntimeApplication(
                registry,
                "synthetic",
                version,
                adapter=FakeActionAdapter(),
                material_verifier=_layout_result,
            )
            legacy = SimpleNamespace(
                root=version,
                runtime_root=version,
                source_commit="a" * 40,
            )
            app._control_legacy_layout = legacy
            app.store = SimpleNamespace(
                current=lambda: SimpleNamespace(revision="r1"),
                read_revision=lambda _revision: SimpleNamespace(
                    source=SimpleNamespace(
                        version_root=str(version), source_commit="a" * 40
                    )
                ),
                read_active_selection=lambda: {
                    "version_root": str(version),
                    "source_commit": "a" * 40,
                },
            )
            operation_id = "11111111-1111-1111-1111-111111111111"
            journal = root / "journal.json"
            journal.write_text(
                json.dumps(
                    {
                        "operation_id": operation_id,
                        "kind": "deploy",
                        "plan": {
                            "kind": "deploy",
                            "project": "synthetic",
                            "version_root": str(version),
                            "source_commit": "a" * 40,
                            "metadata": {
                                "previous_version_root": str(version),
                                "previous_source_commit": "a" * 40,
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            journal.chmod(0o600)
            now = datetime.now(timezone.utc)
            window = registry / "synthetic" / "legacy-maintenance-window.json"
            window.write_text(
                json.dumps(
                    {
                        "status": "APPROVED",
                        "contract": "GOV04",
                        "exclusive": True,
                        "environment": "synthetic",
                        "version_root": str(version),
                        "source_commit": "a" * 40,
                        "operation_id": operation_id,
                        "project": "synthetic",
                        "target_version_root": str(version),
                        "target_source_commit": "a" * 40,
                        "opens_at": (now - timedelta(minutes=1)).isoformat(),
                        "expires_at": (now + timedelta(minutes=1)).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            window.chmod(0o600)
            lock = SimpleNamespace(active=True, kind="high", order=1)
            self.assertTrue(window.is_file())
            self.assertEqual(app.registry_root, registry / "synthetic")
            record_payload = json.loads(window.read_text(encoding="utf-8"))
            journal_payload = json.loads(journal.read_text(encoding="utf-8"))
            with patch(
                "runtime_release.application.read_private_json",
                side_effect=lambda path, **_kwargs: (
                    journal_payload if Path(path) == journal else record_payload
                ),
            ):
                self.assertTrue(app._legacy_window_allowed(version, lock, journal))
            expired = json.loads(window.read_text(encoding="utf-8"))
            expired["expires_at"] = (now - timedelta(seconds=1)).isoformat()
            window.write_text(json.dumps(expired), encoding="utf-8")
            window.chmod(0o600)
            record_payload = expired
            with patch(
                "runtime_release.application.read_private_json",
                side_effect=lambda path, **_kwargs: (
                    journal_payload if Path(path) == journal else record_payload
                ),
            ):
                self.assertFalse(app._legacy_window_allowed(version, lock, journal))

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
                material_verifier=_layout_result,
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

    def test_damaged_flat_root_does_not_fallback_to_nested_legacy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry, version = self._fixture(root)
            nested = version / "deploy" / "p2-003"
            nested.mkdir(parents=True)
            (nested / "scripts").mkdir()

            def broken_material(_root):
                raise ReleaseError("MATERIAL_MANIFEST_INVALID")

            with self.assertRaisesRegex(ReleaseError, "MATERIAL_MANIFEST_INVALID"):
                RuntimeApplication(
                    registry,
                    "synthetic",
                    version,
                    adapter=FakeActionAdapter(),
                    material_verifier=broken_material,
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
                material_verifier=_layout_result,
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
                material_verifier=_layout_result,
            )
            app.store = SimpleNamespace(
                current=lambda: SimpleNamespace(revision="r1"),
                read_revision=lambda revision: SimpleNamespace(
                    source=SimpleNamespace(version_root=str(version))
                ),
            )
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
                material_verifier=_layout_result,
            )
            source = SimpleNamespace(source_commit="a" * 40)
            from test_runtime_release_config import actual_values, role_snapshots
            revision = SimpleNamespace(revision="r2", source=source, role_values=role_snapshots(actual=True), values=actual_values(), pve_host_mapping={})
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
                metadata={"config_plan": {"target_revision": "r2", "allowed_fields": []}},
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
                material_verifier=_layout_result,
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
                material_verifier=_layout_result,
            )
            source = SimpleNamespace(source_commit="a" * 40)
            from test_runtime_release_config import actual_values, role_snapshots
            revision = SimpleNamespace(revision="r2", source=source, role_values=role_snapshots(actual=True), values=actual_values(), pve_host_mapping={})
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
                metadata={"config_plan": {"target_revision": "r2", "allowed_fields": []}},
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
                material_verifier=_layout_result,
            )
            second.store = SimpleNamespace(read_revision=lambda _revision: revision)
            resumed = second._publish_config_files(plan, "publish")
            self.assertEqual(resumed.status, "PASS")


class SecretConsumerPlanningTests(unittest.TestCase):
    """Renderer/material/DB seams are explicit; planner and apply guard are real."""

    @staticmethod
    def documents():
        before = {
            "services": {
                "api": {"environment": {"STAGED": "old"}},
                "guacamole": {"secrets": ["guac_connection_catalog"]},
                "unrelated": {},
                "one-shot": {"restart": "no", "secrets": ["guac_connection_catalog"]},
            },
            "secrets": {"guac_connection_catalog": {"file": "/synthetic/catalog8"},
                        "unused": {"file": "/synthetic/unused"}},
        }
        after = deepcopy(before)
        after["services"]["api"]["environment"]["STAGED"] = "new"
        after["secrets"]["guac_connection_catalog"]["file"] = "/synthetic/catalog9"
        return before, after

    @staticmethod
    def planning_app(root, before, after, stack):
        source = SourceIdentity(str(root), "a" * 40, "b" * 64)
        plan = ConfigPlan("synthetic-plan", "synthetic", "r1", "r2", source,
                          ("REMOTE_OPS_CONNECTION_CATALOG_PATH",), "c" * 64,
                          "d" * 64, "e" * 64)
        app = object.__new__(RuntimeApplication)
        app.version_root = root
        app.environment = "synthetic"
        app.renderer = object()
        app.resolver = None
        revisions = {
            name: SimpleNamespace(revision=name, environment="synthetic", source=source,
                values={"REMOTE_OPS_CONNECTION_CATALOG_PATH": f"/synthetic/catalog{n}"},
                capability_rules={}, pve_host_mapping=None)
            for name, n in (("r1", 8), ("r2", 9))
        }
        app.store = SimpleNamespace(read_revision=revisions.__getitem__)
        app.engine = OperationEngine(root=root, environment="synthetic", project="synthetic",
                                    adapter=FakeActionAdapter())
        for method, value in (("_ensure_renderer", None), ("_ensure_runtime", None),
                              ("_roles_for_revision", {}),
                              ("_actual_config_values", revisions["r1"].values),
                              ("_project_for_revision", "synthetic"),
                              ("_require_registration_staged_for_guacamole", None)):
            stack.enter_context(patch.object(app, method, return_value=value))
        stack.enter_context(patch("runtime_release.application.read_ordinary", return_value=b"synthetic"))
        stack.enter_context(patch("runtime_release.application.render_role_expectations", return_value={}))
        stack.enter_context(patch("runtime_release.application.ConfigRevision.from_values",
                                 return_value=revisions["r1"]))
        stack.enter_context(patch("runtime_release.application.build_compose_render",
            side_effect=lambda _template, revision, **_kw: SimpleNamespace(
                compose_json=before if revision.revision == "r1" else after,
                compose_fingerprint="f" * 64)))
        return app, plan

    def test_secret_definition_change_selects_exact_consumers_and_recreate_plan(self):
        for reference in ("guac_connection_catalog", {"source": "guac_connection_catalog", "target": "catalog"}):
            with self.subTest(reference=reference), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                before, after = self.documents()
                before["services"]["guacamole"]["secrets"] = [reference]
                after["services"]["guacamole"]["secrets"] = [reference]
                app, config_plan = self.planning_app(Path(directory), before, after, stack)
                plan = app._operation_config_plan(config_plan)
                self.assertEqual(plan.services, ("api", "guacamole"))
                self.assertEqual(plan.need_drain, ())
                self.assertEqual(plan.metadata["secret_recreate_services"], ["guacamole"])
                app._require_registration_staged_for_guacamole.assert_called_once_with(plan.services)

    def test_unused_unchanged_and_service_body_changes_preserve_selection(self):
        before, _ = self.documents()
        cases = []
        unchanged = deepcopy(before)
        cases.append((unchanged, (), []))
        unused = deepcopy(before)
        unused["secrets"]["unused"]["file"] = "/synthetic/unused-new"
        cases.append((unused, (), []))
        body = deepcopy(before)
        body["services"]["api"]["environment"]["STAGED"] = "new"
        cases.append((body, ("api",), []))
        source = deepcopy(before)
        source["secrets"]["new_catalog"] = source["secrets"]["guac_connection_catalog"]
        source["services"]["guacamole"]["secrets"] = ["new_catalog"]
        cases.append((source, ("guacamole",), ["guacamole"]))
        pve = deepcopy(before)
        pve["services"]["proxmox-refresh-worker"] = {"image": "synthetic:new"}
        cases.append((pve, ("proxmox-refresh-worker",), []))
        for after, services, recreate in cases:
            with self.subTest(services=services), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                app, config_plan = self.planning_app(Path(directory), before, after, stack)
                plan = app._operation_config_plan(config_plan)
                self.assertEqual(plan.services, services)
                self.assertEqual(plan.metadata["secret_recreate_services"], recreate)
                self.assertEqual(plan.need_drain, ("pve",) if "proxmox-refresh-worker" in services else ())

    def test_malformed_references_and_role_isolation_still_rejected(self):
        before, _ = self.documents()
        for invalid in (None, "guac_connection_catalog", [7], [{"target": "x"}],
                        ["guac_connection_catalog"] * 2, ["missing"]):
            with self.subTest(invalid=invalid):
                document = deepcopy(before)
                document["services"]["guacamole"]["secrets"] = invalid
                with self.assertRaises(ReleaseError):
                    service_effective_config(document, "guacamole")
        document = deepcopy(before)
        document["services"] = {"api": {"secrets": ["guac_connection_catalog"]}}
        with self.assertRaisesRegex(ReleaseError, "SECRET_ROLE_VIOLATION"):
            validate_secret_role_isolation(document)

    def test_apply_rederives_and_rejects_omitted_or_tampered_consumers(self):
        for mutation in ("omit-role", "omit-recreate", "broaden-recreate", "omit-metadata"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                before, after = self.documents()
                app, config_plan = self.planning_app(Path(directory), before, after, stack)
                plan = app._operation_config_plan(config_plan)
                metadata = deepcopy(plan.metadata)
                if mutation == "omit-role":
                    plan = replace(plan, services=("api",))
                elif mutation == "omit-recreate":
                    metadata["secret_recreate_services"] = []
                elif mutation == "broaden-recreate":
                    metadata["secret_recreate_services"] = ["api", "guacamole"]
                else:
                    metadata.pop("secret_recreate_services")
                plan = replace(plan, metadata=metadata)
                engine_apply = stack.enter_context(patch.object(app.engine, "apply"))
                stack.enter_context(patch.object(app, "_config_plan_from_mapping", return_value=config_plan))
                with self.assertRaisesRegex(ReleaseError, "CONFIG_PLAN_STALE"):
                    app.apply(plan)
                engine_apply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
