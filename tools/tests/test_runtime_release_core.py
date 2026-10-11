import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from runtime_release.core import (
    ReleaseError,
    atomic_write,
    canonical_bytes,
    read_private_json,
    read_ordinary,
)
from runtime_release import core


class CoreTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='posix','real NOFOLLOW descriptor swap requires Linux')
    def test_outer_a_inner_b_outer_a_rejected_before_read_and_fd_closed(self):
        with tempfile.TemporaryDirectory() as name:
            p=Path(name)/'a';other=Path(name)/'b';p.write_bytes(b'approved-a');other.write_bytes(b'unapproved-b')
            expected=core.file_identity(p.stat());opened=[];original=core.os.open
            def swap(path,*args,**kw):
                fd=original(other,*args,**kw);opened.append(fd);return fd
            with patch.object(core.os,'open',side_effect=swap),patch.object(core.os,'fdopen') as content:
                with self.assertRaisesRegex(ReleaseError,'INPUT_CHANGED'):
                    read_ordinary(p,expected_uid=None,expected_identity=expected)
                content.assert_not_called()
            with self.assertRaises(OSError):os.fstat(opened[0])
            self.assertEqual(read_ordinary(p,expected_uid=None),b'approved-a')

    def test_expected_identity_rejects_same_fd_mutation_during_read(self):
        with tempfile.TemporaryDirectory() as name:
            path=Path(name)/'value';path.write_bytes(b'synthetic');expected=core.file_identity(path.stat())
            original=core.os.fdopen
            class MutatingStream:
                def __init__(self,fd,mode):self.stream=original(fd,mode)
                def __enter__(self):return self
                def __exit__(self,*args):self.stream.close()
                def fileno(self):return self.stream.fileno()
                def read(self):
                    value=self.stream.read();path.write_bytes(b'same-fd-changed');return value
            with patch.object(core.os,'fdopen',side_effect=MutatingStream),self.assertRaisesRegex(ReleaseError,'INPUT_CHANGED'):
                read_ordinary(path,expected_uid=None,expected_identity=expected)

    def test_expected_fd_identity_rejects_before_content_read(self):
        with tempfile.TemporaryDirectory() as name:
            path=Path(name)/'expected';path.write_bytes(b'synthetic')
            expected=core.file_identity(path.stat())
            changed={key:getattr(path.stat(),key) for key in ('st_dev','st_ino','st_uid','st_gid','st_mode','st_nlink','st_mtime_ns','st_ctime_ns','st_size')}
            changed['st_ino']+=1
            with patch('runtime_release.core.os.fstat',return_value=SimpleNamespace(**changed)),patch('runtime_release.core.os.fdopen') as opened:
                with self.assertRaisesRegex(ReleaseError,'INPUT_CHANGED'):
                    read_ordinary(path,expected_uid=None,expected_identity=expected)
                opened.assert_not_called()
    def test_expected_identity_fields_and_types_are_strict(self):
        with tempfile.TemporaryDirectory() as name:
            p=Path(name)/'value';p.write_bytes(b'synthetic');expected=core.file_identity(p.stat())
            for invalid in ({}, {**expected,'extra':1},{**expected,'ino':True},{**expected,'ino':'1'}):
                with self.subTest(identity=invalid),self.assertRaisesRegex(ReleaseError,'EXPECTED_IDENTITY_INVALID'):
                    read_ordinary(p,expected_uid=None,expected_identity=invalid)
            self.assertEqual(read_ordinary(p,expected_uid=None,expected_identity=expected),b'synthetic')
    def test_ordinary_read_compares_consistent_path_and_descriptor_metadata(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)/'ordinary'
            path.write_bytes(b'first')
            path.write_bytes(b'changed')
            self.assertEqual(read_ordinary(path, expected_uid=None), b'changed')
            info = path.stat()
            attrs = {key: getattr(info, key) for key in (
                'st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns',
                'st_mode', 'st_uid', 'st_gid', 'st_nlink')}
            if hasattr(info, 'st_birthtime_ns'):
                attrs['st_birthtime_ns'] = info.st_birthtime_ns
            changed = SimpleNamespace(**{**attrs, 'st_ctime_ns': attrs['st_ctime_ns'] + 1})
            with patch('runtime_release.core.os.fstat', side_effect=[SimpleNamespace(**attrs), changed]):
                with self.assertRaisesRegex(ReleaseError, 'INPUT_CHANGED'):
                    read_ordinary(path, expected_uid=None)

    def test_error_contains_only_fixed_code(self):
        with self.assertRaises(ValueError):
            ReleaseError("secret=private")
        self.assertEqual(str(ReleaseError("INPUT_CHANGED")), "INPUT_CHANGED")

    def test_private_read_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            target = root / "target"
            target.write_text("{}")
            target.chmod(0o600)
            try:
                (root / "link").symlink_to(target)
            except OSError:
                self.skipTest(
                    "symlink creation unavailable locally; Linux gate required"
                )
            with self.assertRaisesRegex(ReleaseError, "UNSAFE_FILE"):
                read_private_json(
                    root / "link",
                    expected_uid=os.getuid() if hasattr(os, "getuid") else None,
                )

    def test_canonical_serialization_is_deterministic(self):
        self.assertEqual(canonical_bytes({"b": 2, "a": 1}), b'{"a":1,"b":2}\n')

    def test_atomic_compare_rejects_external_change(self):
        with tempfile.TemporaryDirectory() as name:
            p = Path(name) / "value"
            p.write_bytes(b"external")
            with self.assertRaisesRegex(ReleaseError, "INPUT_CHANGED"):
                atomic_write(p, b"target", expected=b"base")
            self.assertEqual(p.read_bytes(), b"external")

    @unittest.skipUnless(os.name == "posix", "real directory fsync requires Linux gate")
    def test_atomic_private_publication_and_no_replace(self):
        with tempfile.TemporaryDirectory() as name:
            p = Path(name) / "value"
            atomic_write(p, b'{"revision":1}', replace=False)
            self.assertEqual(json.loads(p.read_bytes()), {"revision": 1})
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            with self.assertRaisesRegex(ReleaseError, "TARGET_EXISTS"):
                atomic_write(p, b"replacement", replace=False)
            self.assertEqual(json.loads(p.read_bytes()), {"revision": 1})

    @unittest.skipUnless(os.name == "posix", "real directory fsync requires Linux gate")
    def test_unknown_publication_retains_effect_and_never_rolls_back(self):
        with tempfile.TemporaryDirectory() as name:
            p = Path(name) / "value"
            with patch(
                "runtime_release.core.fsync_directory", side_effect=OSError("injected")
            ):
                with self.assertRaisesRegex(ReleaseError, "PUBLICATION_UNKNOWN"):
                    atomic_write(p, b"target")
            self.assertEqual(p.read_bytes(), b"target")

    @unittest.skipUnless(
        os.name == "posix", "real no-replace publication requires Linux gate"
    )
    def test_no_replace_unlink_failure_after_link_is_unknown(self):
        with tempfile.TemporaryDirectory() as name:
            p = Path(name) / "value"
            original = Path.unlink
            failed = False

            def unlink(path, *args, **kwargs):
                nonlocal failed
                if path.name.endswith(".stage") and not failed:
                    failed = True
                    raise OSError("injected stage removal failure")
                return original(path, *args, **kwargs)

            with patch.object(Path, "unlink", unlink):
                with self.assertRaisesRegex(ReleaseError, "PUBLICATION_UNKNOWN"):
                    atomic_write(p, b"target", replace=False)
            self.assertEqual(p.read_bytes(), b"target")


if __name__ == "__main__":
    unittest.main()
