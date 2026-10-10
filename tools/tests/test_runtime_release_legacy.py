"""Real default facade wiring; only the external legacy action is injected."""

import hashlib
import json
import os
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from runtime_release.application import (  # noqa: E402
    RuntimeApplication,
    LEGACY_ACCEPTANCE_FILE,
    LEGACY_WINDOW_FILE,
    LEGACY_SOURCE_COMMIT,
)
from runtime_release.config import (  # noqa: E402
    ConfigRevision,
    CurrentConfigStore,
    SourceIdentity,
    import_actual,
    render_env,
)
from runtime_release.locks import HighMutex, DEFAULT_HIGH_LOCK_PATH  # noqa: E402
from runtime_release.material import prepare_release  # noqa: E402
from runtime_release.operations import (
    LegacySubprocessActionAdapter,
    SubprocessActionAdapter,
)  # noqa: E402
from test_runtime_release_config import (
    actual_values,
    actual_env_text,
    role_snapshots,
    Resolver,
)  # noqa: E402
import test_runtime_release_material as materials  # noqa: E402


@unittest.skipUnless(
    os.name == "posix" and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-02",
    "real factory/high mutex needs the approved isolated Linux run",
)
class LegacyFactoryTests(unittest.TestCase):
    def test_new_target_factory_selects_accepted_legacy_control_and_bound_window(self):
        fixture = materials.MaterialTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        target = fixture.root / "new-target"
        prepare_release(
            fixture.native,
            output_root=target,
            source_commit=materials.SOURCE,
            version="v2.0.0-rc.1",
            source_root=fixture.source_root,
            change_notes="test\n",
        )
        package = fixture.root / "old-package"
        old = package / "deploy/p2-003"
        scripts = old / "scripts"
        scripts.mkdir(parents=True)
        static = {
            "SOURCE-COMMIT.txt": (LEGACY_SOURCE_COMMIT + "\n").encode(),
            "deploy/p2-003/docker-compose.yml": b"services: {}\n",
            "deploy/p2-003/scripts/proxmox-refresh-control.sh": b"#!/bin/sh\nexit 0\n",
            "deploy/p2-003/scripts/proxmox-refresh-env.py": b"# synthetic legacy helper\n",
            "deploy/p2-003/scripts/runtime-env.sh": b"#!/bin/sh\nexit 0\n",
        }
        for name, data in static.items():
            path = package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o755 if name.endswith(".sh") else 0o644)
        manifest = "".join(
            hashlib.sha256(data).hexdigest() + "  " + name + "\n"
            for name, data in sorted(static.items())
        ).encode()
        (package / "MANIFEST-SHA256.txt").write_bytes(manifest)
        (old / ".env").write_bytes(actual_env_text().encode())
        (old / ".env").chmod(0o600)
        base = fixture.root / "registry"
        registry = base / "synthetic"
        registry.mkdir(parents=True, mode=0o700)
        base.chmod(0o755)
        source = SourceIdentity(
            str(package), LEGACY_SOURCE_COMMIT, hashlib.sha256(manifest).hexdigest()
        )
        roles = role_snapshots(actual=True)
        for role in ('api', 'sync-worker', 'revoke-worker', 'proxmox-refresh-worker'):
            roles[role] = replace(roles[role], image=actual_values()['API_IMAGE'])
        for role in ('gateway', 'gateway-worker'):
            roles[role] = replace(roles[role], image=actual_values()['GATEWAY_IMAGE'])
        roles['frontend'] = replace(roles['frontend'], image=actual_values()['FRONTEND_IMAGE'])
        initial = ConfigRevision.from_draft(
            "r0",
            import_actual(
                actual_values(),
                environment="synthetic",
                source=source,
                role_values=roles,
            ),
        )
        store = CurrentConfigStore(registry, environment="synthetic")
        store.bootstrap(initial)
        store.write_active_selection(
            {
                "version_root": str(package),
                "source_commit": LEGACY_SOURCE_COMMIT,
                "config_revision_at_selection": "r0",
            }
        )

        def private(name, value):
            path = registry / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(value))
            path.chmod(0o600)

        private(
            LEGACY_ACCEPTANCE_FILE,
            {
                "status": "ACCEPTED",
                "source_commit": LEGACY_SOURCE_COMMIT,
                "version_root": str(package),
                "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            },
        )
        runtime = fixture.root / "host-bin"
        runtime.mkdir()
        interpreter = runtime / "python3"
        interpreter.write_bytes(b"#!/bin/sh\nexit 0\n")
        interpreter.chmod(0o755)
        private(
            "host-runtime.json", {"python": str(interpreter), "path": [str(runtime)]}
        )
        private(
            "owner/current.json",
            {
                "key": "APP_PROXMOX_BACKGROUND_REFRESH_ENABLED",
                "value": True,
                "raw_hex": (old / ".env").read_bytes().hex(),
                "version_root": str(package),
                "source_commit": LEGACY_SOURCE_COMMIT,
                "config_revision": "r0",
                "trusted": True,
                "completed": True,
                "producer": "initial_import",
                "accepted": True,
                "owner_uid": 0,
            },
        )
        app = RuntimeApplication(base, "synthetic", target)
        self.assertEqual(app.version_root, target)
        self.assertTrue(app._complete_material_required)
        adapter, project = app._build_adapter()
        self.assertIsInstance(adapter, LegacySubprocessActionAdapter)
        self.assertEqual(adapter.root, old)
        snapshot = registry / "actual.json"
        private(
            "actual.json",
            {
                "environment": "synthetic",
                "source": source.to_mapping(),
                "values": actual_values(),
                "role_values": {k: v.to_mapping() for k, v in roles.items()},
            },
        )
        app.config_import(snapshot=snapshot, revision="r1")
        revision = store.read_revision("r1")
        self.assertEqual(revision.source.source_commit, materials.SOURCE)
        self.assertEqual(revision.source.version_root, str(target))
        (target / ".env").write_text(
            render_env(revision, capability_resolver=Resolver(value=True))
        )
        (target / ".env").chmod(0o600)
        new_adapter = app._target_adapter(
            type("Plan", (), {"version_root": str(target), "project": project, "target_revision": "r1"})()
        )
        self.assertIsInstance(new_adapter, SubprocessActionAdapter)
        self.assertNotIsInstance(new_adapter, LegacySubprocessActionAdapter)
        operation = "11111111-1111-1111-1111-111111111111"
        journal = registry / "journal" / (operation + ".json")
        private(
            "journal/" + operation + ".json",
            {
                "operation_id": operation,
                "kind": "deploy",
                "status": "IN_PROGRESS",
                "phase": "PREPARED",
                "plan": {
                    "kind": "deploy",
                    "project": project,
                    "version_root": str(target),
                    "source_commit": materials.SOURCE,
                    "metadata": {
                        "previous_version_root": str(package),
                        "previous_source_commit": LEGACY_SOURCE_COMMIT,
                    },
                },
            },
        )
        now = datetime.now(timezone.utc)
        window = {
            "status": "APPROVED",
            "contract": "GOV04",
            "exclusive": True,
            "environment": "synthetic",
            "operation_id": operation,
            "project": project,
            "version_root": str(package),
            "source_commit": LEGACY_SOURCE_COMMIT,
            "target_version_root": str(target),
            "target_source_commit": materials.SOURCE,
            "opens_at": (now - timedelta(minutes=1)).isoformat(),
            "expires_at": (now + timedelta(minutes=1)).isoformat(),
        }
        with HighMutex(DEFAULT_HIGH_LOCK_PATH) as held:
            self.assertEqual(
                adapter.disable(
                    reason="MAINTENANCE_DISABLE", parent_lock=held, journal_path=journal
                ).code,
                "LEGACY_WINDOW_REQUIRED",
            )
            private(LEGACY_WINDOW_FILE, window)
            completed = type(
                "Completed",
                (),
                {
                    "returncode": 0,
                    "stdout": "RESULT: PASS\nCODE: DISABLE_DRAIN_CONFIRMED\n",
                    "stderr": "",
                },
            )()
            with patch(
                "runtime_release.operations.subprocess.run", return_value=completed
            ) as run:
                result = adapter.disable(
                    reason="MAINTENANCE_DISABLE", parent_lock=held, journal_path=journal
                )
            self.assertEqual(result.status, "PASS")
            self.assertNotIn("--parent-fd", run.call_args.args[0])
            self.assertNotIn("--parent-journal", run.call_args.args[0])
