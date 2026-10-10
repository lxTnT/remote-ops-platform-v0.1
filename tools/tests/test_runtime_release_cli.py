import io
import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.cli import main
from runtime_release.core import ReleaseError
from runtime_release.locks import HighMutex, DEFAULT_HIGH_LOCK_PATH


class Recorder:
    calls = []

    def __init__(self, registry_root, environment, version_root=None):
        self.environment = environment

    def execute(self, request):
        self.calls.append(request)
        return {
            "status": "PLANNED",
            "raw_password": "synthetic-secret-marker",
            "affected_services": ["api"],
        }


class CliTests(unittest.TestCase):
    @unittest.skipUnless(
        os.name == "posix", "embedded original control runtime requires POSIX"
    )
    def test_original_observation_maps_worker_health_to_bounded_enum(self):
        source = (
            (
                Path(__file__).parents[2]
                / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
            )
            .read_text(encoding="utf-8")
            .replace("\r\n", "\n")
        )
        marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
        program = (
            source.split(marker, 1)[1]
            .split("\nPY\n", 1)[0]
            .split("\ntry:\n    if os.geteuid() != 0:", 1)[0]
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            namespace: dict[str, object] = {}
            with patch.object(
                sys,
                "argv",
                [
                    "wrapper",
                    str(root),
                    "123",
                    str(root / "scripts/proxmox-refresh-control.sh"),
                    "observation",
                ],
            ):
                exec(compile(program, "observation-wrapper", "exec"), namespace)

            namespace["load_identity"] = lambda: None
            namespace["load_env_helper"] = lambda: type(
                "EnvHelper",
                (),
                {
                    "snapshot": lambda _self, _path: {"raw": b"synthetic"},
                    "enabled_value": lambda _self, _raw: True,
                },
            )()
            namespace["gate_state"] = lambda: "CLEAR"

            def admin_command(action, **_kwargs):
                if action == "status":
                    return (
                        0,
                        None,
                        {
                            "RESULT": "PASS",
                            "CODE": "STATUS_OK",
                            "FENCE_STATE": "CONFIRMED_FALSE",
                            "ENABLED": "true",
                        },
                    )
                return (
                    0,
                    None,
                    {
                        "RESULT": "PASS",
                        "CODE": "DRAIN_SNAPSHOT_OK",
                        "DRAIN_STATE": "CONFIRMED",
                    },
                )

            namespace["admin_command"] = admin_command
            for worker_state, healthy, expected in (
                ("ENABLED", True, "RUNNING"),
                ("ENABLED", False, "UNKNOWN"),
                ("STOPPED", False, "STOPPED"),
                ("DISABLED", True, "UNKNOWN"),
            ):
                namespace["worker_env_state"] = worker_state
                namespace["worker_healthy"] = healthy
                namespace["enumerate_worker"] = lambda: True
                namespace["run_observation"]()
                self.assertEqual(
                    namespace["observation_values"]["worker_state"], expected
                )

    def test_status_dispatch_is_explicit_readonly_request(self):
        Recorder.calls = []
        out = io.StringIO()
        code = main(
            ["--environment", "synthetic", "status"],
            application_factory=Recorder,
            stdout=out,
        )
        self.assertEqual(code, 0)
        self.assertEqual(Recorder.calls, [{"command": "status"}])
        self.assertNotIn("synthetic-secret-marker", out.getvalue())

    def test_no_arbitrary_boolean_or_key_setter(self):
        err = io.StringIO()
        code = main(
            [
                "--environment",
                "synthetic",
                "pve",
                "set",
                "password=synthetic-secret-marker",
            ],
            stderr=err,
        )
        self.assertEqual(code, 2)
        self.assertNotIn("synthetic-secret-marker", err.getvalue())
        self.assertIn("CLI_INPUT_INVALID", err.getvalue())

    def test_status_retains_observed_state_and_excludes_nested_secret(self):
        class Status(Recorder):
            def execute(self, request):
                return {
                    "actual": {
                        "db_enabled": False,
                        "admission": True,
                        "password": "synthetic-secret-marker",
                    },
                    "current_config": {
                        "revision": "r1",
                        "values": {"TOKEN": "synthetic-secret-marker"},
                    },
                    "revision": {"values": {"TOKEN": "synthetic-secret-marker"}},
                    "journal": {
                        "status": "UNKNOWN",
                        "phase": "FILES_STAGED",
                        "stderr": "synthetic-secret-marker",
                    },
                }

        out = io.StringIO()
        self.assertEqual(
            main(
                ["--environment", "synthetic", "status"],
                application_factory=Status,
                stdout=out,
            ),
            0,
        )
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["actual"], {"db_enabled": False, "admission": True})
        self.assertEqual(payload["current_config"], {"revision": "r1"})
        self.assertEqual(payload["journal"]["status"], "UNKNOWN")
        self.assertNotIn("synthetic-secret-marker", out.getvalue())

    def test_fixed_error_is_public_without_exception_traceback(self):
        class Failure(Recorder):
            def execute(self, request):
                raise ReleaseError("CONFIG_PLAN_STALE")

        err = io.StringIO()
        self.assertEqual(
            main(
                [
                    "--environment",
                    "synthetic",
                    "deploy",
                    "resume",
                    "--operation-id",
                    "deadbeef",
                ],
                application_factory=Failure,
                stderr=err,
            ),
            1,
        )
        self.assertEqual(
            json.loads(err.getvalue()), {"status": "FAIL", "code": "CONFIG_PLAN_STALE"}
        )

    def test_real_source_entrypoint_help_has_no_runtime_factory(self):
        entry = Path(__file__).parents[1] / "remoteops.py"
        p = subprocess.run(
            [sys.executable, "-I", "-B", str(entry), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("release", p.stdout)
        self.assertIn("config", p.stdout)

    @unittest.skipUnless(
        os.name == "posix", "actual installed Bash bootstrap requires Linux gate"
    )
    def test_installed_bootstrap_checks_dependencies_before_import(self):
        repo = Path(__file__).parents[2]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            package = scripts / "runtime_release"
            package.mkdir(parents=True)
            for name in ["remoteops", "runtime-layout.py", "layout_common.sh"]:
                shutil.copyfile(repo / "deploy/p2-003/scripts" / name, scripts / name)
            for source in (repo / "tools/runtime_release").glob("*.py"):
                shutil.copyfile(source, package / source.name)
            (root / "VERSION.json").write_text(
                '{"schema_version":2,"layout":"flat-v2"}'
            )
            files = [p for p in root.rglob("*") if p.is_file()]
            for p in files:
                p.chmod(0o644)
            (root / "MANIFEST-SHA256.txt").write_text(
                "".join(
                    hashlib.sha256(p.read_bytes()).hexdigest()
                    + "  "
                    + p.relative_to(root).as_posix()
                    + "\n"
                    for p in sorted(files)
                )
            )
            good = subprocess.run(
                ["/bin/bash", str(scripts / "remoteops"), "--help"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(good.returncode, 0, good.stderr)
            marker = root / "should-not-exist"
            (package / "cli.py").write_text(
                "from pathlib import Path\nPath("
                + repr(str(marker))
                + ').write_text("wrong")\nprint("synthetic-secret-marker")\n'
            )
            bad = subprocess.run(
                ["/bin/bash", str(scripts / "remoteops"), "--help"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertFalse(marker.exists())
            self.assertNotIn("synthetic-secret-marker", bad.stdout + bad.stderr)
            self.assertIn("BOOTSTRAP_INPUT_INVALID", bad.stderr)

    @unittest.skipUnless(
        os.name == "posix" and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-02",
        "actual root entry FD proof requires the approved isolated Linux run",
    )
    def test_original_root_entry_requires_fixed_inherited_lock_and_root_journal(self):
        import fcntl

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / "scripts"
            scripts.mkdir(mode=0o755)
            script = scripts / "proxmox-refresh-control.sh"
            source = (
                Path(__file__).parents[2]
                / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
            )
            shutil.copyfile(source, script)
            script.chmod(0o755)
            for filename, content in (
                (".env", "COMPOSE_PROJECT_NAME=synthetic\n"),
                ("docker-compose.yml", "services: {}\n"),
            ):
                path = root / filename
                path.write_text(content)
                path.chmod(0o600)
            operation_id = "11111111-1111-1111-1111-111111111111"
            journal = root / (operation_id + ".json")
            journal.write_text(
                json.dumps(
                    {
                        "operation_id": operation_id,
                        "status": "IN_PROGRESS",
                        "phase": "PREPARED",
                        "high_lock_path": str(DEFAULT_HIGH_LOCK_PATH),
                        "environment": "synthetic",
                        "kind": "pve",
                        "action": "disable",
                    }
                )
            )
            journal.chmod(0o600)

            def call(fd):
                return subprocess.run(
                    [
                        "/bin/bash",
                        str(script),
                        "disable",
                        "--reason",
                        "MAINTENANCE_DISABLE",
                        "--parent-fd",
                        str(fd),
                        "--parent-journal",
                        str(journal),
                    ],
                    pass_fds=(fd,),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )

            with HighMutex(DEFAULT_HIGH_LOCK_PATH) as held:
                good = call(held.fd)
                # The real input guard rejects this deliberately unconfigured
                # root only after the inherited parent proof succeeded.
                self.assertNotEqual(good.returncode, 0)
                self.assertNotIn(
                    "CODE: CONTROL_PRECONDITION_CHANGED\n",
                    good.stdout,
                    good.stdout + good.stderr,
                )
                self.assertNotIn(
                    "CODE: CONTROL_LOCK_LOST\n", good.stdout, good.stdout + good.stderr
                )
                self.assertIn("CONTROL_CODE: NOT_ATTEMPTED", good.stdout)
                os.chown(journal, 1234, 1234)
                untrusted = call(held.fd)
                self.assertTrue(
                    any(
                        "CODE: " + code + "\n" in untrusted.stdout
                        for code in (
                            "CONTROL_PRECONDITION_CHANGED",
                            "CONTROL_LOCK_LOST",
                        )
                    ),
                    untrusted.stdout,
                )
                os.chown(journal, 0, 0)
            other = root / "other.lock"
            with other.open("w+") as stream:
                other.chmod(0o600)
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                wrong = call(stream.fileno())
                self.assertTrue(
                    any(
                        "CODE: " + code + "\n" in wrong.stdout
                        for code in (
                            "CONTROL_PRECONDITION_CHANGED",
                            "CONTROL_LOCK_LOST",
                        )
                    ),
                    wrong.stdout,
                )


if __name__ == "__main__":
    unittest.main()
