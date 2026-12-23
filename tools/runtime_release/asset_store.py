"""Versioned, host-owned connection overrides. The catalog remains the allowlist."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

from .core import ReleaseError

DIRECTORY = Path("/var/lib/remote-ops/asset-configs")
INDEX_AAD = b"remoteops-index-v1"
STORE_MOUNT = "/run/remote-ops/assets"
KEY_MOUNT = "/run/secrets/remote_ops_asset_key"
LIMIT = 2 * 1024 * 1024


def require(valid):
    if not valid:
        raise ReleaseError("ASSET_STORE_UNVERIFIED")


def identity(connection):
    require(isinstance(connection, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,255}", connection))
    return hashlib.sha256(connection.encode()).hexdigest()


def version(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f-]{36}", value))
    require(str(uuid.UUID(value)) == value)
    return value


def record_bytes(raw, connection):
    identity(connection)
    prefix = ("connection." + connection + ".").encode()
    rows = []
    for row in re.split(rb"\r\n?|\n", raw):
        line = row.lstrip(b" \t\f")
        if not line or line.startswith((b"#", b"!")):
            continue
        key, separator, value = line.partition(b"=")
        key = key.rstrip(b" \t\f")
        require(separator and re.fullmatch(rb"connection\.[A-Za-z0-9._-]+", key))
        if key == prefix + b"protocol" or key.startswith(prefix + b"parameter."):
            rows.append(key + b"=" + value.lstrip(b" \t\f"))
    require(rows and len(rows) <= 8)
    return b"\n".join(rows) + b"\n"


def _sync(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _publish(path, data, *, shared=True, replace=False):
    temp = path.parent / ("." + uuid.uuid4().hex)
    try:
        with temp.open("xb") as stream:
            if os.name == "posix":
                if shared and os.geteuid() == 0:
                    os.fchown(stream.fileno(), 0, 1001)
                os.fchmod(stream.fileno(), 0o640 if shared else 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temp, path)
        else:
            os.link(temp, path)
            temp.unlink()
        _sync(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def _cipher(key):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise ReleaseError("ASSET_ENCRYPTION_UNAVAILABLE") from None
    require(len(key) == 32)
    return AESGCM(key)


def seal(key, data, aad):
    nonce = secrets.token_bytes(12)
    return nonce + _cipher(key).encrypt(nonce, data, aad)


def unseal(key, data, aad):
    cipher = _cipher(key)
    from cryptography.exceptions import InvalidTag
    require(28 <= len(data) <= LIMIT)
    try:
        return cipher.decrypt(data[:12], data[12:], aad)
    except InvalidTag:
        raise ReleaseError("ASSET_STORE_UNVERIFIED") from None


class AssetStore:
    def __init__(self, project, *, parent=DIRECTORY):
        require(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project))
        self.root = parent / project
        self.records = self.root / "records"
        self.key_file = self.root / "key"
        self.index_file = self.records / "index.bin"
        self.production = parent == DIRECTORY

    def initialize(self):
        key = secrets.token_bytes(32)
        encrypted = seal(key, b"", INDEX_AAD)
        self.root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(self.root.parent.resolve() == self.root.parent)
        if self.production:
            self._check(self.root.parent, 0o700, directory=True)
        if self.root.exists():
            self.index()
            return
        self.root.mkdir(mode=0o700)
        self.records.mkdir(mode=0o700)
        if os.name == "posix":
            if self.production:
                os.chown(self.records, 0, 1001)
            self.records.chmod(0o750)
        _publish(self.key_file, key)
        _publish(self.index_file, encrypted)
        _sync(self.root.parent)
        self.index()

    def _check(self, path, mode, *, directory=False):
        info = path.lstat()
        require(path.resolve() == path)
        if directory:
            require(stat.S_ISDIR(info.st_mode))
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= LIMIT)
        if self.production:
            require(info.st_uid == 0 and stat.S_IMODE(info.st_mode) == mode)
            if mode & 0o070:
                require(info.st_gid == 1001)

    def _key(self):
        self._check(self.root, 0o700, directory=True)
        self._check(self.records, 0o750, directory=True)
        self._check(self.key_file, 0o640)
        return self.key_file.read_bytes()

    def index(self):
        key = self._key()
        self._check(self.index_file, 0o640)
        raw = unseal(key, self.index_file.read_bytes(), INDEX_AAD)
        result = {}
        for line in raw.decode("ascii").splitlines():
            name, _, value = line.partition("=")
            require(re.fullmatch("[0-9a-f]{64}", name) and name not in result)
            result[name] = version(value)
        return result

    @contextmanager
    def writer(self):
        if not self.production:
            yield
            return
        import fcntl
        from .locks import DEFAULT_HIGH_LOCK_PATH
        self._key()
        with Path(DEFAULT_HIGH_LOCK_PATH).open("rb") as gate:
            self._check(Path(DEFAULT_HIGH_LOCK_PATH), 0o600)
            fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
            descriptor = os.open(self.root / "publish.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
            finally:
                os.close(descriptor)

    def _aad(self, connection, operation):
        return f"remoteops-asset-v1:{identity(connection)}:{version(operation)}".encode()

    def load(self, connection, operation):
        path = self.records / (version(operation) + ".bin")
        self._check(path, 0o640)
        data = unseal(self._key(), path.read_bytes(), self._aad(connection, operation))
        require(data == record_bytes(data, connection))
        return data

    def effective(self, raw, connection):
        original = record_bytes(raw, connection)
        operation = self.index().get(identity(connection))
        if not operation:
            return original, None
        current = self.load(connection, operation)
        for suffix in (".protocol=", ".parameter.security=", ".parameter.ignore-cert="):
            field = ("connection." + connection + suffix).encode()
            require([line for line in current.splitlines() if line.startswith(field)] ==
                    [line for line in original.splitlines() if line.startswith(field)])
        return current, operation

    def stage(self, connection, operation, raw):
        path = self.records / (version(operation) + ".bin")
        require(raw == record_bytes(raw, connection))
        if not path.exists():
            _publish(path, seal(self._key(), raw, self._aad(connection, operation)))
        require(self.load(connection, operation) == raw)

    def publish(self, connection, previous, operation):
        entries = self.index()
        name = identity(connection)
        require(entries.get(name) == previous)
        self.load(connection, operation)
        entries[name] = operation
        data = "".join(f"{key}={value}\n" for key, value in sorted(entries.items())).encode()
        require(len(data) + 28 <= LIMIT)
        _publish(self.index_file, seal(self._key(), data, INDEX_AAD), replace=True)
        require(self.index() == entries)


def main(argv):
    parser = argparse.ArgumentParser(prog="remoteops asset-store")
    parser.add_argument("action", choices=("initialize", "verify", "export-rollback"))
    parser.add_argument("--project", required=True)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        os.umask(0o077)
        require(os.geteuid() == 0)
        store = AssetStore(args.project)
        if args.action == "initialize":
            store.initialize()
        else:
            from .core import read_ordinary
            require(args.catalog and args.catalog.is_absolute())
            if args.action == "verify":
                raw = read_ordinary(args.catalog, private=True)
                before = store.index()
                merged_catalog(store, raw)
                require(before == store.index() and raw == read_ordinary(args.catalog, private=True))
            else:
                with store.writer():
                    raw = read_ordinary(args.catalog, private=True)
                    merged = merged_catalog(store, raw)
                    require(args.output and args.output.is_absolute())
                    store._check(args.output.parent, 0o700, directory=True)
                    _publish(args.output, merged, shared=False)
        print("ASSET_STORE_READY")
        return 0
    except (OSError, ValueError, ReleaseError):
        print("ASSET_STORE_UNVERIFIED")
        return 1


def merged_catalog(store, raw):
    from .c2_shared import catalog
    from .onboarding import _connection_values
    entries = store.index()
    records = []
    original = catalog.parse_catalog_inventory(raw)
    for name in original.records:
        data, operation = store.effective(raw, name)
        _connection_values(data, name, "TEST_DEDICATED_EXCEPTION")
        if operation:
            require(entries.pop(identity(name), None) == operation)
        records.append(data)
    require(records and not entries)
    output = b"".join(records)
    require(catalog.parse_catalog_inventory(output).connection_ids == original.connection_ids)
    return output
