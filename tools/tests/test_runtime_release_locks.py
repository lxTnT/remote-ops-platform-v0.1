from __future__ import annotations

import json
import os
import tempfile
import unittest
import sys
from pathlib import Path

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.locks import (  # noqa: E402
    HighMutex,
    LockBusyError,
    ParentJoinError,
    verify_parent_join,
)


class LockTests(unittest.TestCase):
    def test_high_mutex_is_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run" / "operations.lock"
            with HighMutex(path) as held:
                self.assertIsInstance(held.fd, int)
                with self.assertRaises(LockBusyError):
                    with HighMutex(path):
                        pass

    @unittest.skipUnless(os.name == "posix", "real inherited FD check is POSIX-only")
    def test_parent_join_requires_inherited_fd_and_trusted_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = root / "operations.lock"
            journal = root / "op.json"
            journal.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "operation_id": "op-1",
                        "phase": "PREPARED",
                        "status": "IN_PROGRESS",
                    }
                ),
                encoding="utf-8",
            )
            journal.chmod(0o600)
            with HighMutex(lock) as held:
                joined = verify_parent_join(
                    held.fd,
                    lock_path=lock,
                    journal_path=journal,
                    operation_id="op-1",
                    parent_pid=os.getpid(),
                )
                self.assertTrue(joined)
                with self.assertRaises(ParentJoinError):
                    verify_parent_join(
                        held.fd,
                        lock_path=lock,
                        journal_path=journal,
                        operation_id="wrong",
                        parent_pid=os.getpid(),
                    )

    def test_lock_order_is_high_then_control(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with HighMutex(root / "high.lock") as high:
                with high.control(root / "control.lock") as control:
                    self.assertEqual(high.order, 1)
                    self.assertEqual(control.order, 2)


if __name__ == "__main__":
    unittest.main()
