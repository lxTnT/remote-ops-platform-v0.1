"""FE-014 host runtime regression; the optional root Linux cases use only private fixtures."""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
TOOL_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
HOST_CODES = {
    "CONTROL_HOST_RUNTIME_INVALID",
    "CONTROL_HOST_PREFLIGHT_FAILED",
    "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE",
}


def wrapper_functions(wrapper: Path = WRAPPER):
    source = wrapper.read_text(encoding="utf-8").replace("\r\n", "\n")
    marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
    program = source.split(marker, 1)[1].split("\nPY", 1)[0]
    tree = ast.parse(program)
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = [n for n in node.names if n.name != "fcntl" or os.name == "posix"]
            if names:
                nodes.append(ast.Import(names=names))
        elif (
            isinstance(node, ast.ImportFrom | ast.FunctionDef)
            or isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "codes" for t in node.targets)
        ):
            nodes.append(node)
    namespace = {"code": "CONTROL_PRECONDITION_CHANGED", "code_rank": 0}
    exec(compile(ast.fix_missing_locations(ast.Module(nodes, [])), str(wrapper), "exec"), namespace)
    return namespace


class HostRuntimeCodes(unittest.TestCase):
    def test_known_host_error_survives_cleanup_but_not_unknown_commit_or_lock_loss(self):
        for code in HOST_CODES:
            with self.subTest(code=code):
                n = wrapper_functions()
                n["set_code"](code)
                n["set_code"]("CONTROL_PRECONDITION_CHANGED")
                self.assertEqual((n["code"], n["code_rank"]), (code, 85))
                n["set_code"]("CONTROL_COMMIT_UNKNOWN")
                n["set_code"](code)
                self.assertEqual((n["code"], n["code_rank"]), ("CONTROL_COMMIT_UNKNOWN", 90))
                n["set_code"]("CONTROL_LOCK_LOST")
                self.assertEqual((n["code"], n["code_rank"]), ("CONTROL_LOCK_LOST", 100))

    def test_schema_reason_is_an_exact_fixed_line_and_unknown_output_is_not_exposed(self):
        n = wrapper_functions()
        line = b"FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_VALIDATOR_UNAVAILABLE"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture"
            for payload, expected in [
                (line + b"\n", "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE"),
                (b"prefix " + line + b"\n", "CONTROL_HOST_PREFLIGHT_FAILED"),
                (line + b" secret-value\n", "CONTROL_HOST_PREFLIGHT_FAILED"),
                (b"private-path-or-config secret-value\n", "CONTROL_HOST_PREFLIGHT_FAILED"),
            ]:
                path.write_bytes(payload)
                self.assertEqual(n["host_preflight_failure_code"](path), expected)
            self.assertEqual(
                n["host_preflight_failure_code"](path.with_name("missing")),
                "CONTROL_HOST_PREFLIGHT_FAILED",
            )

    def enable_failure(self, payload, expected, *, invalid=False, drift=False):
        n = wrapper_functions()
        events = []
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "capture"
            output.write_bytes(payload)
            runtime = {"bin": "/trusted-runtime/bin"}
            snapshots = [runtime, {**runtime, "identity": "changed"} if drift else runtime]

            def snapshot():
                if invalid:
                    raise RuntimeError("CONTROL_HOST_RUNTIME_INVALID")
                return snapshots.pop(0)

            def enumerate_worker():
                n.update(worker_id="NONE", worker_env_state="STOPPED", worker_healthy=False)
                return True

            def external(_cap, argv, *, env):
                self.assertEqual(
                    set(env),
                    {
                        "PATH",
                        "HOME",
                        "LANG",
                        "PYTHONNOUSERSITE",
                        "PYTHONDONTWRITEBYTECODE",
                    },
                )
                self.assertEqual(env["PATH"], runtime["bin"] + ":" + TOOL_PATH)
                events.append(("H", argv))
                return 1, output

            n.update(
                root=Path(directory),
                load_identity=lambda: None,
                enumerate_worker=enumerate_worker,
                load_env_helper=lambda: types.SimpleNamespace(
                    snapshot=lambda _path: {"raw": b"false"},
                    enabled_value=lambda _raw: False,
                ),
                assert_inputs=lambda: events.append(("inputs", None)),
                host_runtime_snapshot=snapshot,
                run_external=external,
                admin_command=lambda *_args, **_kw: events.append(("admin", None)),
                ensure_gate_directory=lambda: events.append(("gate", None)),
                write_gate=lambda *_args, **_kw: events.append(("gate", None)),
            )
            with self.assertRaisesRegex(RuntimeError, "^" + expected + "$"):
                n["run_enable"]()
            self.assertFalse(any(name in {"admin", "gate"} for name, _ in events))
            self.assertEqual(sum(name == "H" for name, _ in events), 0 if invalid else 1)

    def test_internal_H_unknown_failure_stops_before_admin_or_gate(self):
        self.enable_failure(b"unknown private output", "CONTROL_HOST_PREFLIGHT_FAILED")

    def test_internal_H_schema_failure_stops_before_admin_or_gate(self):
        self.enable_failure(
            b"FE012_21_PREFLIGHT=FAIL REASON=SCHEMA_VALIDATOR_UNAVAILABLE\n",
            "CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE",
        )

    def test_invalid_runtime_stops_before_H(self):
        self.enable_failure(b"", "CONTROL_HOST_RUNTIME_INVALID", invalid=True)

    def test_runtime_identity_drift_stops_before_admin_or_gate(self):
        self.enable_failure(b"", "CONTROL_HOST_RUNTIME_INVALID", drift=True)


PRIVATE_ROOT = os.environ.get("REMOTE_OPS_HOST_RUNTIME_TEST_ROOT")
ROOT_LINUX = os.name == "posix" and os.geteuid() == 0 and bool(PRIVATE_ROOT)


@unittest.skipUnless(ROOT_LINUX, "requires the PM-authorized private Linux fixture root")
class HostRuntimeLinux(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="case-", dir=PRIVATE_ROOT))
        self.directory.chmod(0o700)
        self.n = wrapper_functions()
        self.prefix = self.directory / "runtime"
        (self.prefix / "bin").mkdir(parents=True, mode=0o755)
        self.cfg = self.prefix / "pyvenv.cfg"
        self.cfg.write_text("home = /usr/bin\n", encoding="utf-8")
        self.cfg.chmod(0o600)
        self.executable = self.prefix / "bin/python3"
        self.executable.symlink_to(Path(sys.executable).resolve())
        self.n["sys"] = types.SimpleNamespace(
            executable=str(self.executable),
            prefix=str(self.prefix),
            base_prefix=sys.base_prefix,
        )

    def invalid(self):
        with self.assertRaisesRegex(RuntimeError, "^CONTROL_HOST_RUNTIME_INVALID$"):
            self.n["host_runtime_snapshot"]()

    def test_trusted_venv_symlink_keeps_the_lexical_bin(self):
        snapshot = self.n["host_runtime_snapshot"]()
        self.assertEqual(snapshot["bin"], str(self.executable.parent))
        self.assertNotEqual(snapshot["bin"], str(self.executable.resolve().parent))

    def test_relative_missing_and_prefix_mismatch_are_rejected(self):
        original = self.n["sys"].executable
        for value in ["python3", str(self.executable.with_name("missing")), "/usr/bin/python3"]:
            with self.subTest(executable=value):
                self.n["sys"].executable = value
                self.invalid()
        self.n["sys"].executable = original

    def test_sticky_writable_runtime_ancestor_is_rejected(self):
        self.prefix.chmod(0o1777)
        self.invalid()
        self.prefix.chmod(0o755)

    def test_nonroot_parent_and_symlink_owner_are_rejected(self):
        os.chown(self.prefix, 65534, 65534)
        self.invalid()
        os.chown(self.prefix, 0, 0)
        os.lchown(self.executable, 65534, 65534)
        self.invalid()
        os.lchown(self.executable, 0, 0)

    def test_symlink_loop_and_missing_target_are_rejected(self):
        self.executable.unlink()
        self.executable.symlink_to("python3")
        self.invalid()
        self.executable.unlink()
        self.executable.symlink_to("missing")
        self.invalid()

    def test_writable_final_executable_and_cfg_are_rejected(self):
        self.executable.unlink()
        self.executable.write_bytes(b"fixture-not-executed")
        self.executable.chmod(0o777)
        self.invalid()
        self.executable.unlink()
        self.executable.symlink_to(Path(sys.executable).resolve())
        self.cfg.chmod(0o666)
        self.invalid()
        self.cfg.chmod(0o600)

    def test_cfg_symlink_and_multiple_links_are_rejected(self):
        target = self.cfg.with_name("cfg-copy")
        self.cfg.rename(target)
        self.cfg.symlink_to(target.name)
        self.invalid()
        self.cfg.unlink()
        os.link(target, self.cfg)
        self.invalid()

    def test_cfg_identity_change_is_detected_and_system_runtime_needs_no_cfg(self):
        before = self.n["host_runtime_snapshot"]()
        self.cfg.write_text("home = /usr/bin\n# changed\n", encoding="utf-8")
        self.assertNotEqual(before, self.n["host_runtime_snapshot"]())
        self.n["sys"] = types.SimpleNamespace(
            executable="/usr/bin/python3",
            prefix="/usr",
            base_prefix="/usr",
        )
        self.assertEqual(self.n["host_runtime_snapshot"]()["prefix"], "/usr")

    def test_real_run_external_RED_GREEN_and_tool_environment(self):
        import fcntl

        n = self.n
        n["sys"] = sys
        lock = self.directory / "test.lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            old_fd = os.dup(9)
        except OSError:
            old_fd = None
        try:
            os.dup2(fd, 9)
            fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
            captures = self.directory / "captures"
            captures.mkdir(mode=0o700)
            n.update(
                lock_path=lock,
                bash_pid=os.getpid(),
                run_dir=captures,
                deadline=time.monotonic() + 60,
                drain_deadline=None,
                output_sequence=0,
                captures=[],
            )
            snapshot = n["host_runtime_snapshot"]()
            env = n["host_runtime_environment"](snapshot)
            probe = r"""
import importlib,importlib.metadata,json,os,sys
from pathlib import Path
def block(event,args):
    if event.startswith(('socket.','subprocess.')):
        raise RuntimeError('NO_NETWORK_OR_SUBPROCESS')
sys.addaudithook(block)
out={}
for name in ['sqlalchemy','pymysql']:
    try:
        module=importlib.import_module(name)
        if name=='sqlalchemy':
            from sqlalchemy import create_engine,inspect,text,types
            from sqlalchemy.dialects import mysql
            from sqlalchemy.engine import Connection
            from sqlalchemy.engine.reflection import Inspector
            from sqlalchemy.orm import Session
        out[name]=True
    except ImportError:out[name]=False
versions={}
for distribution in ['SQLAlchemy','PyMySQL']:
    try:versions[distribution]=importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:versions[distribution]=None
print(json.dumps({'imports':out,'versions':versions,'prefix':sys.prefix,'executable':sys.executable,
                 'env':dict(os.environ),'dont_write_bytecode':sys.dont_write_bytecode,
                 'no_user_site':sys.flags.no_user_site,'pid':os.getpid(),
                 'starttime':Path('/proc/self/stat').read_text().split()[21]},sort_keys=True))
"""
            argv = ["python3", "-B", "-c", probe]
            red_rc, red_output = n["run_external"](15, argv)
            green_rc, green_output = n["run_external"](15, argv, env=env)
            red = json.loads(red_output.read_bytes())
            green = json.loads(green_output.read_bytes())
            self.assertEqual((red_rc, green_rc), (0, 0))
            self.assertEqual(red["env"]["PATH"], TOOL_PATH)
            self.assertEqual(red["imports"], {"sqlalchemy": False, "pymysql": False})
            self.assertEqual(green["imports"], {"sqlalchemy": True, "pymysql": True})
            self.assertEqual(green["versions"], {"SQLAlchemy": "2.0.51", "PyMySQL": "1.2.0"})
            self.assertEqual(green["executable"], sys.executable)
            self.assertEqual(green["prefix"], sys.prefix)
            self.assertEqual(green["env"], env)
            self.assertTrue(green["dont_write_bytecode"])
            self.assertEqual(green["no_user_site"], 1)
            source = WRAPPER.read_text(encoding="utf-8")
            tree = ast.parse(source.split("<<'PY'\n", 2)[2].rsplit("\nPY", 1)[0])
            forbidden = ast.literal_eval(
                next(
                    item.value
                    for item in ast.walk(tree)
                    if isinstance(item, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "inherited" for t in item.targets)
                )
            )
            self.assertEqual(len(forbidden), 25)
            self.assertFalse(set(green["env"]) & forbidden)
            self.assertEqual(snapshot, n["host_runtime_snapshot"]())
            for child in [red, green]:
                process_stat = Path("/proc") / str(child["pid"]) / "stat"
                self.assertTrue(
                    not process_stat.exists()
                    or process_stat.read_text().split()[21] != child["starttime"]
                )
            lock_info = os.fstat(9)
            (self.directory / "red-green.json").write_text(
                json.dumps(
                    {
                        "RED": red,
                        "GREEN": green,
                        "exits": [red_rc, green_rc],
                        "real_Popen": True,
                        "public_H_or_wrapper_executed": False,
                        "database_or_business_import": False,
                        "child_identities_ended": True,
                        "private_lock_identity": [lock_info.st_dev, lock_info.st_ino],
                    },
                    sort_keys=True,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        finally:
            fcntl.flock(9, fcntl.LOCK_UN)
            if old_fd is None:
                os.close(9)
            else:
                os.dup2(old_fd, 9)
                os.close(old_fd)
            if fd != 9:
                os.close(fd)


@unittest.skipUnless(
    ROOT_LINUX and os.environ.get("REMOTE_OPS_HOST_RUNTIME_BASELINE"),
    "requires the fixed baseline and PM-authorized boundary fixture root",
)
class HostRuntimeBoundary(unittest.TestCase):
    def setUp(self):
        HostRuntimeLinux.setUp(self)
        self.old = wrapper_functions(Path(os.environ["REMOTE_OPS_HOST_RUNTIME_BASELINE"]))
        self.old["sys"] = self.n["sys"]

    def reject_new(self):
        with self.assertRaisesRegex(RuntimeError, "^CONTROL_HOST_RUNTIME_INVALID$"):
            self.n["host_runtime_snapshot"]()

    def evidence(self, value):
        (self.directory / "boundary.json").write_text(
            json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )

    def test_relative_target_parent_component_skips_a_real_symlink_in_old_checker(self):
        binary = Path(sys.executable).resolve()
        executable = self.prefix / "bin/python"
        executable.symlink_to(binary)
        trusted_alias = self.prefix / "bin/python.real"
        trusted_alias.symlink_to(binary)
        untrusted = self.directory / "untrusted"
        (untrusted / "child").mkdir(parents=True)
        actual = untrusted / "python.real"
        actual.write_bytes(b"fixture-not-executed")
        actual.chmod(0o755)
        os.chown(actual, 65534, 65534)
        os.chown(untrusted, 65534, 65534)
        skip = self.prefix / "bin/skip"
        skip.symlink_to(untrusted / "child")
        self.executable.unlink()
        self.executable.symlink_to("skip/../python.real")
        self.n["sys"].executable = str(executable)
        before = self.old["host_runtime_snapshot"]()
        resolved = self.executable.resolve(strict=True)
        self.assertEqual(resolved, actual)
        self.assertNotEqual(resolved.stat().st_ino, binary.stat().st_ino)
        self.assertEqual(resolved.stat().st_uid, 65534)
        self.assertNotIn(str(skip), before["objects"])
        self.assertNotIn(str(untrusted), before["objects"])
        self.reject_new()
        self.evidence(
            {
                "case": "review-relative-counterexample",
                "RED_old_checker": "ACCEPTED",
                "RED_middle_symlink_omitted": True,
                "POSIX_actual_target_uid": 65534,
                "POSIX_actual_target_differs_from_trusted_binary": True,
                "GREEN_new_checker": "CONTROL_HOST_RUNTIME_INVALID",
                "actual_target_executed": False,
            }
        )

    def test_absolute_target_parent_component_is_rejected_before_normalization(self):
        (self.prefix / "bin/nested").mkdir()
        (self.prefix / "bin/python.real").symlink_to(Path(sys.executable).resolve())
        self.executable.unlink()
        self.executable.symlink_to(str(self.prefix / "bin/nested/../python.real"))
        self.old["host_runtime_snapshot"]()
        self.reject_new()
        self.evidence(
            {
                "case": "absolute-target-parent-component",
                "RED_old_checker": "ACCEPTED",
                "GREEN_new_checker": "CONTROL_HOST_RUNTIME_INVALID",
            }
        )

    def test_normal_admitted_venv_and_literal_double_dot_name_remain_valid(self):
        self.n["sys"] = sys
        snapshot = self.n["host_runtime_snapshot"]()
        self.assertEqual(snapshot["executable"], sys.executable)
        self.assertEqual(snapshot["prefix"], sys.prefix)
        self.assertEqual(snapshot["bin"], str(Path(sys.executable).parent))
        alias = self.prefix / "bin/python..name"
        alias.symlink_to(Path(sys.executable).resolve())
        self.executable.unlink()
        self.executable.symlink_to(alias.name)
        self.n["sys"] = types.SimpleNamespace(
            executable=str(self.executable),
            prefix=str(self.prefix),
            base_prefix=sys.base_prefix,
        )
        self.assertEqual(self.n["host_runtime_snapshot"]()["bin"], str(self.executable.parent))
        self.evidence(
            {
                "case": "normal-lexical-venv-positive",
                "admitted_80c_venv": "ACCEPTED",
                "lexical_executable_and_prefix_preserved": True,
                "literal_python_double_dot_name_without_parent_component": "ACCEPTED",
            }
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
