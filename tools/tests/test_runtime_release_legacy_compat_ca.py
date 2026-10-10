"""GOV-V2-04C G5 narrow secret consumer contract.

These tests intentionally import the proposed helper directly.  Until the
product implementation lands, collection is the expected RED ImportError.
The filesystem cases are POSIX-only because Windows metadata cannot prove the
root owner, link count, parent trust, or mode contract.
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from runtime_release.config import read_runtime_secret, validate_runtime_ca_bundle
from runtime_release.core import ReleaseError


CA_LOGICAL_NAME = "proxmox_ca_bundle.crt"
CA_TARGET = "/run/secrets/proxmox_ca_bundle.crt"
CA_ROLES = ("api", "proxmox-refresh-worker", "revoke-worker")
PASSWORD_LOGICAL_NAME = "app_db_password"
PASSWORD_TARGET = "/run/secrets/app_db_password"
PASSWORD_ROLE = "api"

# Synthetic public PEM structure only; no real certificate, key, credential,
# host path, or environment value is stored in the repository.
SYNTHETIC_CA_BUNDLE = b'-----BEGIN CERTIFICATE-----\nMIIDJzCCAg+gAwIBAgIUPqfGviPRAHz20KAFAinzG88BPx4wDQYJKoZIhvcNAQEL\nBQAwIjEgMB4GA1UEAwwXU3ludGhldGljIEdPVi1WMi0wNEMgQ0EwIBcNMjYxMDEw\nMjE1OTE0WhgPMjEyNjA5MTYyMTU5MTRaMCIxIDAeBgNVBAMMF1N5bnRoZXRpYyBH\nT1YtVjItMDRDIENBMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtrOz\nra64eLKmeFqqNQcxV5n9WKAnzeQajQuC9SfZdx4LqHDdV/CtIkfthS4mIyhYLvi9\nJuwmyCeF5utWfks7UzHzTgMAxzxujTCnzvJU9fS6qt5eSaOBCZjbikmBMpXRjgw8\n5fuwtUyb3vNZWlB5+HozTs08btAPsFeQdlM+VyMKMYCp+TK/DoiimvNoACg0CR8+\nU4QxQWFiDC2ak3ygqfOC0m2tUuxNTvBatWy66XVXhZowiOE91O15NNH4qtcboi4o\nwXanU/c5XjNmJdX9BsQYqzh0HfG7ZTT8EG1SnEa6/qblPSq8t/HJ5CGMZ1g3WGFT\nz9N0TyRcG/nzLhV/7wIDAQABo1MwUTAdBgNVHQ4EFgQUnfCkyA4X10rZb6Nkyudh\nbpPTIUIwHwYDVR0jBBgwFoAUnfCkyA4X10rZb6NkyudhbpPTIUIwDwYDVR0TAQH/\nBAUwAwEB/zANBgkqhkiG9w0BAQsFAAOCAQEAmiKViMdu6vogJCRnqujrJFEfJiVe\nBHfrFHUSmRe4MkIIaN7EN6uZw9Ioi7LN8P15kC3JKTzDWz5fFPwbMCOoghpXztNK\nJClOwOsF682XYWfUEfxQ8pi94ThxOotAENHdvPdGA81cD7f5GViA8Gcg6lJyPJlB\nxHk0/Pln9R3CSLHVNhy/tMR46XsUiYFVX50A2DewI0xqMjfrd3q7Rp9YZHMPPEsl\nJBNTlABXEK4aWLTmUeOmdLBXYVoZBpJenZqk6ApSBW01yI22dGjUiUaFA4Qi+abO\nXHRoI9qdBdcLbgAtdqWb4hRgLcLVbViqCrIBgumJ3cQagUxQ3ajJzZG+IA==\n-----END CERTIFICATE-----\n'
SYNTHETIC_PASSWORD = b"synthetic-password-value\n"


def _root_posix_test_node() -> bool:
    return os.name == "posix" and getattr(os, "geteuid", lambda: 1)() == 0


class CertificateContentTests(unittest.TestCase):
    def test_real_synthetic_certificate_and_bundle(self):
        validate_runtime_ca_bundle(SYNTHETIC_CA_BUNDLE)
        validate_runtime_ca_bundle(SYNTHETIC_CA_BUNDLE + SYNTHETIC_CA_BUNDLE)

    def test_non_certificate_or_private_material_rejected(self):
        for content in (
            SYNTHETIC_PASSWORD, b'',
            b'-----BEGIN CERTIFICATE-----\nnot-der\n-----END CERTIFICATE-----\n',
            SYNTHETIC_CA_BUNDLE + b'-----BEGIN PRIVATE KEY-----\nnot-a-key\n-----END PRIVATE KEY-----\n',
            SYNTHETIC_CA_BUNDLE + b'unapproved trailing data',
        ):
            with self.subTest(content_kind=content[:24]), self.assertRaises(ReleaseError):
                validate_runtime_ca_bundle(content)


@unittest.skipUnless(
    _root_posix_test_node(),
    "requires a root-owned POSIX test node; Windows metadata is PENDING, not PASS",
)
class RuntimeSecretCompatibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="remote-ops-g5-ca-")
        self.root = Path(self._temporary.name)
        self.root.chmod(0o700)
        self.path = self.root / CA_LOGICAL_NAME

    def tearDown(self) -> None:
        self._temporary.cleanup()

    def _write(self, data: bytes, mode: int = 0o644, path: Path | None = None) -> Path:
        target = path or self.path
        target.write_bytes(data)
        target.chmod(mode)
        return target

    def _read(
        self,
        path: Path | None = None,
        *,
        logical_name: str = CA_LOGICAL_NAME,
        role: str = "api",
        target: str = CA_TARGET,
    ) -> bytes:
        return read_runtime_secret(
            path or self.path,
            logical_name=logical_name,
            role=role,
            target=target,
        )

    def _assert_rejected(self, path: Path | None = None, **kwargs: str) -> None:
        with self.assertRaises(ReleaseError):
            self._read(path, **kwargs)

    def test_valid_ca_bundle_is_allowed_only_for_three_roles(self) -> None:
        self._write(SYNTHETIC_CA_BUNDLE, 0o644)
        for role in CA_ROLES:
            with self.subTest(role=role):
                self.assertEqual(
                    self._read(role=role),
                    SYNTHETIC_CA_BUNDLE,
                )

    def test_non_ca_password_requires_private_0600(self) -> None:
        path = self._write(SYNTHETIC_PASSWORD, 0o600, self.root / PASSWORD_LOGICAL_NAME)
        self.assertEqual(
            self._read(
                path,
                logical_name=PASSWORD_LOGICAL_NAME,
                role=PASSWORD_ROLE,
                target=PASSWORD_TARGET,
            ),
            SYNTHETIC_PASSWORD,
        )

    def test_password_content_cannot_use_ca_exception(self) -> None:
        self._write(SYNTHETIC_PASSWORD, 0o644)
        self._assert_rejected()

    def test_ca_requires_an_allowed_role(self) -> None:
        self._write(SYNTHETIC_CA_BUNDLE)
        self._assert_rejected(role="gateway")

    def test_ca_requires_the_exact_runtime_target(self) -> None:
        self._write(SYNTHETIC_CA_BUNDLE)
        self._assert_rejected(target="/run/secrets/other-ca.crt")

    def test_ca_rejects_private_key_material(self) -> None:
        self._write(
            SYNTHETIC_CA_BUNDLE
            + b"-----BEGIN PRIVATE KEY-----\nsynthetic-private-key\n"
            + b"-----END PRIVATE KEY-----\n"
        )
        self._assert_rejected()

    def test_ca_rejects_non_certificate_content(self) -> None:
        self._write(b"synthetic-password-value\n")
        self._assert_rejected()

    def test_ca_rejects_symlink(self) -> None:
        real = self.root / "real-ca.crt"
        self._write(SYNTHETIC_CA_BUNDLE, path=real)
        self.path.symlink_to(real)
        self._assert_rejected()

    def test_ca_rejects_multiple_links(self) -> None:
        self._write(SYNTHETIC_CA_BUNDLE)
        os.link(self.path, self.root / "ca-hardlink")
        self._assert_rejected()

    @unittest.skipUnless(
        _root_posix_test_node(),
        "requires POSIX root ownership mutation; Windows metadata is PENDING",
    )
    def test_ca_rejects_non_root_owner(self) -> None:
        self._write(SYNTHETIC_CA_BUNDLE)
        os.chown(self.path, 1234, 1234)
        self._assert_rejected()

    def test_ca_rejects_group_writable_parent_chain(self) -> None:
        parent = self.root / "group-writable"
        parent.mkdir(mode=0o770)
        parent.chmod(0o770)  # Exercise metadata independently of runner umask.
        path = self._write(SYNTHETIC_CA_BUNDLE, path=parent / CA_LOGICAL_NAME)
        self._assert_rejected(path)

    def test_ca_rejects_group_or_world_writable_file(self) -> None:
        for mode in (0o664, 0o646):
            with self.subTest(mode=oct(mode)):
                self._write(SYNTHETIC_CA_BUNDLE, mode)
                self._assert_rejected()

    def test_ca_rejects_any_execute_bit(self) -> None:
        self._write(SYNTHETIC_CA_BUNDLE, 0o744)
        self._assert_rejected()

    def test_non_ca_password_rejects_non_private_mode(self) -> None:
        path = self._write(SYNTHETIC_PASSWORD, 0o640, self.root / PASSWORD_LOGICAL_NAME)
        self._assert_rejected(
            path,
            logical_name=PASSWORD_LOGICAL_NAME,
            role=PASSWORD_ROLE,
            target=PASSWORD_TARGET,
        )


if __name__ == "__main__":
    unittest.main()
