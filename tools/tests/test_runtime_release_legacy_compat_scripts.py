"""Narrow GOV-V2-04C G2 tests for the immutable legacy shell seam.

These cases exercise the real ``legacy_script_argv`` and
``LegacySubprocessActionAdapter`` behavior.  They intentionally require the
authorized POSIX compatibility scope; Windows metadata cannot stand in for
the owner/link/mode/interpreter checks.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from runtime_release.core import ReleaseError
from runtime_release.operations import LegacySubprocessActionAdapter, legacy_script_argv


AUTHORIZED_SCOPE = (
    os.name == "posix"
    and os.environ.get("REMOTEOPS_TEST_ISOLATED") == "GOV-V2-04C"
    and Path("/usr/bin/bash").is_file()
)


def _script_bytes(*, status_code: str = "STATUS_OK") -> bytes:
    return (
        "#!/bin/bash\n"
        "set -eu\n"
        "case \"${1-}\" in\n"
        "  status)\n"
        "    printf '%s\\n' 'RESULT: PASS' 'CODE: "
        + status_code
        + "' 'FENCE_STATE: CONFIRMED_TRUE' 'RESIDUAL_PRESENT: false'\n"
        "    ;;\n"
        "  *)\n"
        "    printf '%s\\n' 'RESULT: PASS' 'CODE: CONTROL_CHANGED' 'FENCE_STATE: CONFIRMED_TRUE'\n"
        "    ;;\n"
        "esac\n"
    ).encode("utf-8")


@unittest.skipUnless(
    AUTHORIZED_SCOPE,
    "requires the authorized GOV-V2-04C POSIX node with /usr/bin/bash",
)
class LegacyScriptArgvTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="remote-ops-g2-scripts-")
        self.root = Path(self._temporary.name)
        self.root.chmod(0o700)
        self.script = self.root / "proxmox-refresh-control.sh"
        self._write_script()

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _write_script(self, data: bytes | None = None, mode: int = 0o600) -> None:
        self.script.write_bytes(data if data is not None else _script_bytes())
        self.script.chmod(mode)

    def _adapter(self) -> LegacySubprocessActionAdapter:
        return LegacySubprocessActionAdapter(
            root=self.root,
            project="synthetic",
            control_script=self.script,
            worker_projection=lambda *_: "RUNNING",
            admission_reader=lambda fields: fields.get("FENCE_STATE") == "CONFIRMED_TRUE",
        )

    def test_real_0600_script_runs_through_fixed_bash(self) -> None:
        argv = legacy_script_argv(self.script, "status")
        self.assertEqual(argv[0], "/usr/bin/bash")
        self.assertEqual(argv[1], str(self.script))
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("RESULT: PASS", completed.stdout)

    def test_adapter_status_uses_real_bash_argv_and_allowlisted_action(self) -> None:
        adapter = self._adapter()
        outcome = adapter._control("status", reason="STATUS")
        self.assertEqual(outcome.status, "PASS")
        self.assertEqual(outcome.code, "STATUS_OK")
        self.assertEqual(adapter.last_argv[:2], ["/usr/bin/bash", str(self.script)])
        with self.assertRaisesRegex(ReleaseError, "CONTROL_ACTION_INVALID"):
            adapter._control_argv("observation", "STATUS")

    def test_lock_gate_rejects_mutation_without_parent_lock(self) -> None:
        adapter = self._adapter()
        outcome = adapter.disable(reason="MAINTENANCE_DISABLE")
        self.assertEqual(outcome.status, "FAIL")
        self.assertEqual(outcome.code, "LEGACY_PARENT_LOCK_REQUIRED")
        self.assertEqual(adapter.last_argv, [])

    def test_changed_script_bytes_are_rejected_by_adapter_digest(self) -> None:
        adapter = self._adapter()
        self._write_script(_script_bytes() + b"# changed\n")
        with self.assertRaisesRegex(ReleaseError, "LEGACY_SCRIPT_DRIFT"):
            adapter._control("status", reason="STATUS")

    def test_symlink_script_is_rejected(self) -> None:
        real = self.root / "real-control.sh"
        real.write_bytes(_script_bytes())
        real.chmod(0o600)
        self.script.unlink()
        self.script.symlink_to(real)
        with self.assertRaisesRegex(ReleaseError, "LEGACY_SCRIPT_UNTRUSTED"):
            legacy_script_argv(self.script, "status")
        with self.assertRaisesRegex(ReleaseError, "LEGACY_SCRIPT_UNTRUSTED"):
            LegacySubprocessActionAdapter(
                root=self.root,
                project="synthetic",
                control_script=self.script,
            )

    def test_directory_script_is_rejected(self) -> None:
        self.script.unlink()
        self.script.mkdir(mode=0o700)
        with self.assertRaisesRegex(ReleaseError, "LEGACY_SCRIPT_UNTRUSTED"):
            legacy_script_argv(self.script, "status")

    def test_group_or_world_writable_script_is_rejected(self) -> None:
        for mode in (0o620, 0o602):
            with self.subTest(mode=oct(mode)):
                self._write_script(mode=mode)
                with self.assertRaisesRegex(ReleaseError, "LEGACY_SCRIPT_UNTRUSTED"):
                    legacy_script_argv(self.script, "status")

    def test_nonexecutable_interpreter_is_rejected_with_narrow_metadata_patch(self) -> None:
        from runtime_release import application

        real_trusted_file = application._trusted_file

        def reject_bash(path, *, code="VERSION_ROOT_INVALID"):
            if Path(path) == Path("/usr/bin/bash"):
                raise ReleaseError("LEGACY_BASH_UNTRUSTED")
            return real_trusted_file(path, code=code)

        with patch("runtime_release.application._trusted_file", side_effect=reject_bash):
            with self.assertRaisesRegex(ReleaseError, "LEGACY_BASH_UNTRUSTED"):
                legacy_script_argv(self.script, "status")

    def test_nul_and_non_string_arguments_are_rejected(self) -> None:
        for argument in ("bad\0argument", 7):
            with self.subTest(argument_type=type(argument).__name__), self.assertRaisesRegex(
                ReleaseError, "LEGACY_SCRIPT_ARGUMENT_INVALID"
            ):
                legacy_script_argv(self.script, argument)

    def test_replaced_interpreter_bytes_rejected_after_adapter_binding(self) -> None:
        from runtime_release import application
        adapter = self._adapter()
        replacement = self.root / 'replacement-bash'
        replacement.write_bytes(b'#!/bin/sh\nexit 0\n')
        replacement.chmod(0o700)
        trusted = application._trusted_file
        def swap(path, **kwargs):
            return replacement if Path(path) == Path('/usr/bin/bash') else trusted(path, **kwargs)
        with patch.object(application, '_trusted_file', side_effect=swap):
            with self.assertRaisesRegex(ReleaseError, 'LEGACY_BASH_DRIFT'):
                adapter._control_argv('status', 'STATUS')

    def test_expected_digest_binds_the_original_script_bytes(self) -> None:
        digest = hashlib.sha256(self.script.read_bytes()).hexdigest()
        self.assertEqual(legacy_script_argv(self.script, "status", expected_sha256=digest)[0], "/usr/bin/bash")
        with self.assertRaisesRegex(ReleaseError, "LEGACY_SCRIPT_DRIFT"):
            legacy_script_argv(self.script, "status", expected_sha256="0" * 64)


if __name__ == "__main__":
    unittest.main()
