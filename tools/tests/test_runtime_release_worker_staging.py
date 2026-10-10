"""Focused production-object tests for the finite PVE worker staging step."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import ReleaseError, canonical_bytes, sha256  # noqa: E402
from runtime_release.legacy import (  # noqa: E402
    FirstMigration,
    LEGACY_SOURCE,
    MigrationRuntime,
    container_identity,
)
from runtime_release.locks import HeldLock  # noqa: E402


SOURCE = "a" * 40
OLD_CID = "1" * 64
STAGED_CID = "2" * 64
FINAL_CID = "3" * 64
APP_CID = "4" * 64
WORKER_IMAGE_ID = "5" * 64
APP_IMAGE_ID = "6" * 64
NETWORK_ID = "7" * 64


class SyntheticDockerReader:
    """A bounded response reader; production runtime methods still execute."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self.images: dict[str, dict] = {}
        self.networks: dict[str, dict] = {}
        self.service_ids: dict[str, list[str]] = {}
        self.calls: list[tuple[list[str], int]] = []

    def run(self, argv, *, timeout=30):
        args = [str(value) for value in argv]
        self.calls.append((args, timeout))
        if args[:3] == ["docker", "ps", "-aq"]:
            for value in args:
                if value.startswith("id="):
                    return (value[3:] + "\n").encode() if value[3:] in self.rows else b""
            for service, ids in self.service_ids.items():
                if any(f"service={service}" in value for value in args):
                    return ("\n".join(ids) + "\n").encode() if ids else b""
            raise AssertionError(f"unhandled service query: {args}")
        if args[:2] == ["docker", "inspect"]:
            return json.dumps([self.rows[args[2]]]).encode()
        if args[:3] == ["docker", "image", "inspect"]:
            return json.dumps([self.images[args[3]]]).encode()
        if args[:3] == ["docker", "network", "inspect"]:
            return json.dumps([self.networks[args[3]]]).encode()
        if args[:2] == ["docker", "exec"]:
            if "remoteops-control-read" in args:
                return b"0\t0\t1\t1\t1"
            if "remoteops-db-read" in args:
                return b"synthetic-server\t1\n1\n"
            raise AssertionError(f"unhandled docker exec: {args}")
        if args[:2] == ["docker", "compose"]:
            return b""
        raise AssertionError(f"unhandled external read: {args}")

    def set_worker(self, row: dict) -> None:
        self.rows[row["Id"]] = row
        self.service_ids["proxmox-refresh-worker"] = [row["Id"]]

    def remove(self, cid: str) -> None:
        self.rows.pop(cid, None)


class WorkerFixture:
    def __init__(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.target = self.root / "target"
        self.registry = self.root / "registry"
        (self.target / "offline-images").mkdir(parents=True)
        self.registry.mkdir()
        self.env = b"APP_MYSQL_USER=app\nAPP_MYSQL_DATABASE=appdb\n"
        self.compose = b"services:\n  proxmox-refresh-worker:\n    image: worker:v1\n"
        (self.target / ".env").write_bytes(self.env)
        (self.target / "docker-compose.yml").write_bytes(self.compose)
        (self.target / "offline-images" / "MANIFEST.json").write_bytes(
            canonical_bytes(
                [
                    {"image": "app:v1", "image_id": APP_IMAGE_ID},
                    {"image": "worker:v1", "image_id": WORKER_IMAGE_ID},
                ]
            )
        )
        for path in (self.target / ".env", self.target / "docker-compose.yml"):
            path.chmod(0o600)

        self.plan = SimpleNamespace(
            environment="synthetic",
            operation_id="11111111-1111-1111-1111-111111111111",
            project="synthetic",
            version_root=str(self.target),
            source_commit=SOURCE,
            target_revision="target-r1",
            metadata={"previous_version_root": str(self.root / "old")},
        )
        self.reader = SyntheticDockerReader()
        self.rendered = {
            "services": {
                "app-mysql": self._service("app:v1", "mysql"),
                "proxmox-refresh-worker": self._service("worker:v1", "worker"),
            },
            "networks": {"net": {"name": "physical-net"}},
            "volumes": {},
        }
        self.reader.images.update(
            {
                "app:v1": self._image(APP_IMAGE_ID, ["mysql"]),
                "worker:v1": self._image(WORKER_IMAGE_ID, ["worker"]),
            }
        )
        self.reader.networks["physical-net"] = {"Name": "physical-net", "Id": NETWORK_ID}
        app = self._row(
            APP_CID,
            "app-mysql",
            APP_IMAGE_ID,
            "app:v1",
            status="running",
            running=True,
            pid=101,
        )
        old = self._row(
            OLD_CID,
            "proxmox-refresh-worker",
            WORKER_IMAGE_ID,
            "worker:v1",
            status="exited",
            running=False,
            pid=0,
        )
        self.reader.rows[APP_CID] = app
        self.reader.service_ids["app-mysql"] = [APP_CID]
        self.reader.set_worker(old)
        self.runtime = object.__new__(MigrationRuntime)
        self.runtime.adapter = SimpleNamespace()
        self.runtime.plan = self.plan
        self.runtime.registry = self.registry
        self.runtime.reader = self.reader
        self.runtime.root = self.target
        self.runtime.values = {
            "APP_MYSQL_USER": "app",
            "APP_MYSQL_DATABASE": "appdb",
        }
        self.runtime._rendered = self.rendered
        self._write_window()

    @staticmethod
    def _service(image: str, command: str) -> dict:
        return {
            "image": image,
            "environment": {},
            "command": [command],
            "entrypoint": None,
            "user": None,
            "networks": {"net": {}},
            "volumes": [],
            "secrets": [],
            "ports": [],
        }

    @staticmethod
    def _image(image_id: str, command: list[str]) -> dict:
        return {
            "Id": image_id,
            "Config": {"Env": [], "Cmd": command, "Entrypoint": None, "User": ""},
        }

    def _row(
        self,
        cid: str,
        service: str,
        image_id: str,
        image: str,
        *,
        status: str,
        running: bool,
        pid: int,
    ) -> dict:
        labels = {
            "com.docker.compose.project": self.plan.project,
            "com.docker.compose.service": service,
            "com.docker.compose.project.working_dir": str(self.target),
            "com.docker.compose.project.config_files": str(self.target / "docker-compose.yml"),
            "org.opencontainers.image.revision": SOURCE,
        }
        state = {
            "Status": status,
            "Running": running,
            "Pid": pid,
            "Paused": False,
            "Restarting": False,
            "Health": {"Status": "healthy"},
        }
        if status == "created":
            state["StartedAt"] = "0001-01-01T00:00:00Z"
        else:
            state["StartedAt"] = "2026-10-10T00:00:00Z"
        return {
            "Id": cid,
            "Image": image_id,
            "Config": {
                "Labels": labels,
                "Image": image,
                "Env": [],
                "Cmd": ["worker" if service == "proxmox-refresh-worker" else "mysql"],
                "Entrypoint": None,
                "User": "",
            },
            "State": state,
            "RestartCount": 0,
            "Mounts": [],
            "NetworkSettings": {
                "Networks": {
                    "physical-net": {"NetworkID": NETWORK_ID, "IPAddress": "192.0.2.30"}
                }
            },
            "HostConfig": {"PortBindings": {}},
        }

    def _write_window(self) -> None:
        now = datetime.now(timezone.utc)
        window = {
            "status": "APPROVED",
            "contract": "GOV04",
            "exclusive": True,
            "environment": self.plan.environment,
            "operation_id": self.plan.operation_id,
            "project": self.plan.project,
            "version_root": self.plan.metadata["previous_version_root"],
            "source_commit": LEGACY_SOURCE,
            "target_version_root": self.plan.version_root,
            "target_source_commit": self.plan.source_commit,
            "opens_at": (now - timedelta(minutes=1)).isoformat(),
            "expires_at": (now + timedelta(minutes=1)).isoformat(),
        }
        path = self.registry / "legacy-maintenance-window.json"
        path.write_bytes(canonical_bytes(window))
        path.chmod(0o600)

    def low(self) -> HeldLock:
        path = self.root / "control.lock"
        path.write_bytes(b"")
        path.chmod(0o600)
        fd = os.open(path, os.O_RDWR)
        lock = SyntheticHeldLock(path=path, fd=fd, kind="control", order=2)
        return lock

    def intent(self, *, absent: bool = False) -> dict:
        if absent:
            previous = {
                "id": None,
                "project": self.plan.project,
                "service": "proxmox-refresh-worker",
                "absent": True,
            }
        else:
            previous = container_identity(self.reader.rows[OLD_CID])
        data = {
            "objects": {"app-mysql": container_identity(self.reader.rows[APP_CID])},
            "databases": {"app-mysql": sha256(b"synthetic-server\t1\n1\n")},
        }
        return {
            "previous": previous,
            "version_root": self.plan.version_root,
            "source_commit": self.plan.source_commit,
            "project": self.plan.project,
            "revision": self.plan.target_revision,
            "env_sha256": sha256(self.env),
            "compose_sha256": sha256(self.compose),
            "data_receipt": data,
            "control_lock_path": str(self.root / "control.lock"),
        }

    def staged_row(self) -> dict:
        return self._row(
            STAGED_CID,
            "proxmox-refresh-worker",
            WORKER_IMAGE_ID,
            "worker:v1",
            status="created",
            running=False,
            pid=0,
        )

    def final_row(self) -> dict:
        return self._row(
            FINAL_CID,
            "proxmox-refresh-worker",
            WORKER_IMAGE_ID,
            "worker:v1",
            status="running",
            running=True,
            pid=202,
        )

    def close(self) -> None:
        self.temp.cleanup()


class _JournalEngine:
    def __init__(self) -> None:
        self.writes = 0

    def _write_journal(self, _context) -> None:
        self.writes += 1


class _ProofLock:
    def __init__(self) -> None:
        self.assertions = 0

    def assert_valid(self) -> None:
        self.assertions += 1


class SyntheticHeldLock(HeldLock):
    """HeldLock-shaped proof without claiming a real OS lock in this fixture."""

    def release(self) -> None:
        if not self._released:
            os.close(self.fd)
            self._released = True


class WorkerStagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = WorkerFixture()
        self.addCleanup(self.fixture.close)

    def _close_low(self, low: HeldLock) -> None:
        self.addCleanup(low.release)

    def test_stages_stopped_worker_and_allows_distinct_on_final_cid(self) -> None:
        intent = self.fixture.intent()
        low = self.fixture.low()
        self._close_low(low)
        outcome = self.fixture.runtime.stage_worker(self.fixture.plan, intent, low)
        self.assertEqual((outcome.status, outcome.code), ("PASS", "LEGACY_WORKER_CREATED"))
        compose = [args for args, _ in self.fixture.reader.calls if args[:2] == ["docker", "compose"]]
        self.assertEqual(len(compose), 1)
        self.assertIn("--no-start", compose[0])
        self.assertIn("--force-recreate", compose[0])
        self.assertIn("--no-deps", compose[0])
        self.assertIn("--no-build", compose[0])
        self.assertIn("--pull", compose[0])
        self.assertIn("never", compose[0])
        self.assertEqual(compose[0][-1], "proxmox-refresh-worker")
        self.assertNotIn("start", compose[0])

        self.fixture.reader.remove(OLD_CID)
        self.fixture.reader.set_worker(self.fixture.staged_row())
        staged = self.fixture.runtime.confirm_worker(intent, low)
        self.assertIsNotNone(staged)
        self.fixture.runtime.assert_staged_worker(staged, low)
        final_off = self.fixture.runtime.final_worker(staged, False)
        self.assertEqual(final_off["object"], staged["object"])

        self.fixture.reader.remove(STAGED_CID)
        self.fixture.reader.set_worker(self.fixture.final_row())
        final = self.fixture.runtime.final_worker(staged, True)
        self.assertEqual(final["object"]["id"], FINAL_CID)
        self.fixture.runtime.assert_final_worker(final, True)
        self.assertTrue(
            any(
                args[:3] == ["docker", "ps", "-aq"] and f"id={STAGED_CID}" in args
                for args, _ in self.fixture.reader.calls
            )
        )

    def test_none_worker_stages_one_created_object(self) -> None:
        intent = self.fixture.intent(absent=True)
        self.fixture.reader.remove(OLD_CID)
        self.fixture.reader.service_ids["proxmox-refresh-worker"] = []
        low = self.fixture.low()
        self._close_low(low)
        outcome = self.fixture.runtime.stage_worker(self.fixture.plan, intent, low)
        self.assertEqual(outcome.code, "LEGACY_WORKER_CREATED")
        self.fixture.reader.set_worker(self.fixture.staged_row())
        receipt = self.fixture.runtime.confirm_worker(intent, low)
        self.assertIsNotNone(receipt)
        self.assertTrue(receipt["previous"]["absent"])

    def test_target_source_image_mount_and_network_mismatch_are_rejected(self) -> None:
        intent = self.fixture.intent()
        self.fixture.reader.remove(OLD_CID)
        low = self.fixture.low()
        self._close_low(low)
        mutations = {
            "source": lambda row: row["Config"]["Labels"].update(
                {"org.opencontainers.image.revision": "b" * 40}
            ),
            "image": lambda row: row.update(Image="8" * 64),
            "mount": lambda row: row.update(
                Mounts=[{"Type": "volume", "Name": "wrong", "Destination": "/data", "RW": True}]
            ),
            "network": lambda row: row["NetworkSettings"].update(
                Networks={"wrong-network": {"NetworkID": NETWORK_ID, "IPAddress": "192.0.2.30"}}
            ),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                row = self.fixture.staged_row()
                mutate(row)
                self.fixture.reader.set_worker(row)
                self.assertIsNone(self.fixture.runtime.confirm_worker(intent, low))

    def test_multiple_or_running_paused_restarting_old_objects_are_rejected(self) -> None:
        intent = self.fixture.intent()
        low = self.fixture.low()
        self._close_low(low)
        for name, state in (
            ("running", {"Status": "running", "Running": True, "Pid": 12}),
            ("paused", {"Status": "exited", "Running": False, "Pid": 0, "Paused": True}),
            ("restarting", {"Status": "exited", "Running": False, "Pid": 0, "Restarting": True}),
        ):
            with self.subTest(name=name):
                row = copy.deepcopy(self.fixture.reader.rows[OLD_CID])
                row["State"].update(state)
                self.fixture.reader.rows[OLD_CID] = row
                with self.assertRaisesRegex(ReleaseError, "LEGACY_WORKER_NOT_STOPPED"):
                    self.fixture.runtime.stage_worker(self.fixture.plan, intent, low)
                self.fixture.reader.rows[OLD_CID] = self.fixture._row(
                    OLD_CID,
                    "proxmox-refresh-worker",
                    WORKER_IMAGE_ID,
                    "worker:v1",
                    status="exited",
                    running=False,
                    pid=0,
                )
        self.fixture.reader.service_ids["proxmox-refresh-worker"] = [OLD_CID, STAGED_CID]
        with self.assertRaisesRegex(ReleaseError, "LEGACY_WORKER_IDENTITY_INVALID"):
            self.fixture.runtime.stage_worker(self.fixture.plan, intent, low)

    def test_missing_low_lock_is_rejected_before_external_action(self) -> None:
        with self.assertRaisesRegex(ReleaseError, "CONTROL_LOCK_REQUIRED"):
            self.fixture.runtime.stage_worker(
                self.fixture.plan, self.fixture.intent(), None
            )
        self.assertFalse(any(args[:2] == ["docker", "compose"] for args, _ in self.fixture.reader.calls))

    def test_unknown_stage_effect_confirms_created_object_without_replay(self) -> None:
        intent = self.fixture.intent()
        engine = _JournalEngine()
        migration = FirstMigration(engine)
        high = _ProofLock()
        low = self.fixture.low()
        self._close_low(low)
        context = {}
        calls = {"action": 0}

        def unknown_stage():
            calls["action"] += 1
            self.fixture.runtime.stage_worker(self.fixture.plan, intent, low)
            self.fixture.reader.remove(OLD_CID)
            self.fixture.reader.set_worker(self.fixture.staged_row())
            raise RuntimeError("synthetic timeout after create")

        confirm = lambda saved: self.fixture.runtime.confirm_worker(saved, low)
        first = migration._effect(
            context, high, "stage-worker", intent, unknown_stage, confirm
        )
        self.assertEqual(first["object"]["id"], STAGED_CID)
        self.assertEqual(calls["action"], 1)
        self.assertEqual(context["migration_effects"]["stage-worker"]["state"], "CONFIRMED")
        second = migration._effect(
            context,
            high,
            "stage-worker",
            intent,
            lambda: self.fail("UNKNOWN effect was replayed"),
            confirm,
        )
        self.assertEqual(second, first)
        self.assertEqual(calls["action"], 1)
        compose = [args for args, _ in self.fixture.reader.calls if args[:2] == ["docker", "compose"]]
        self.assertEqual(len(compose), 1)


if __name__ == "__main__":
    unittest.main()
