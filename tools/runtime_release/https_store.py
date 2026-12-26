"""Private immutable HTTPS material. Only the caller owns active/draft pointers.

Host interface:
    store = HttpsStore(root: Path, ca_file: Path | None = None, *, openssl="/usr/bin/openssl")
    store.presets() -> list[str]                     # root/presets/<alias>.key
    store.authority() -> public pinned-CA projection and PEM
    store.inspect(host, cert_path, key_path, version="") -> Entry (dns=IP or UNKNOWN)
    store.save(payload, current_cert: Path, current_key: Path) -> Entry
    store.entry(version) -> Entry                    # revalidate stored version
    store.paths(version) -> tuple[Path, Path]          # chain, key, after integrity check
    store.restore(version) -> Entry                  # fresh private copy, no publication
    store.discard(version) -> None                   # caller checks unreferenced first
    fingerprint: SHA-256 of leaf DER, 64 lowercase hex without separators.
    dates: YYYY-MM-DDTHH:MM:SSZ (UTC seconds).
    Default version for inspect() = fingerprint[:32]. Trailing roots are omitted
    from saved fullchain after validating intermediate order, never trusted by input.
All malformed material raises ReleaseError("HTTPS_INVALID_INPUT"); hostname,
trust, validity, usage and key mismatches are returned in Entry.checks and
must block publication. Filesystem failures use HTTPS_UNAVAILABLE.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import ssl
import stat
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from .core import ReleaseError, canonical_bytes, fsync_directory, read_ordinary, sha256

INVALID = "HTTPS_INVALID_INPUT"
UNAVAILABLE = "HTTPS_UNAVAILABLE"
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
VERSION = re.compile(r"[0-9a-f]{32}")
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
CERT = "server.fullchain.pem"
KEY = "server.key"
META = "identity.json"
MAX_CERT = 128 * 1024
MAX_KEY = 32 * 1024
PEM = re.compile(
    rb"-----BEGIN (CERTIFICATE|(?:RSA |EC )?PRIVATE KEY)-----\n"
    rb"([A-Za-z0-9+/=\n]+)\n-----END \1-----"
)


def _require(valid, code=INVALID):
    if not valid:
        raise ReleaseError(code)


def _public(method):
    """Never serialize a path, command output or raw material in an RPC failure."""
    @wraps(method)
    def safe(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ReleaseError as exc:
            code = INVALID if exc.code == INVALID else UNAVAILABLE
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            code = UNAVAILABLE
        raise ReleaseError(code)

    return safe


def _utc(timestamp=None):
    value = datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _directory(path, *, create=False, private=True):
    _require(path.is_absolute() and ".." not in path.parts, UNAVAILABLE)
    for parent in reversed(path.parents):
        info = parent.lstat()
        _require(stat.S_ISDIR(info.st_mode) and not parent.is_symlink(), UNAVAILABLE)
        if os.name == "posix":
            _require(info.st_uid == 0 and (
                not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX
            ), UNAVAILABLE)
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode) and not path.is_symlink(), UNAVAILABLE)
    if os.name == "posix":
        _require(info.st_uid == 0 and not info.st_mode & 0o022, UNAVAILABLE)
        if private:
            _require(stat.S_IMODE(info.st_mode) == 0o700, UNAVAILABLE)


def _read(path, maximum, *, public=False):
    path = Path(path)
    _directory(path.parent, private=False)
    info = path.lstat()
    _require(0 < info.st_size <= maximum, UNAVAILABLE)
    if os.name == "posix":
        _require(not info.st_mode & 0o022, UNAVAILABLE)
    return read_ordinary(path, private=not public)


def _sync(path):
    if os.name == "posix":
        fsync_directory(path)


def _write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                           getattr(os, "O_BINARY", 0), 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _host(host):
    _require(isinstance(host, str) and host.isascii() and 0 < len(host) <= 253)
    try:
        return str(ipaddress.IPv4Address(host)), True
    except ValueError:
        _require(not re.fullmatch(r"[0-9.]+", host))
        _require(all(LABEL.fullmatch(part) for part in host.split(".")))
        return host.lower(), False


def _blocks(data, *, key=False):
    if type(data) is str:
        _require(data.isascii())
        data = data.encode("ascii")
    _require(type(data) is bytes and 0 < len(data) <= (MAX_KEY if key else MAX_CERT))
    rest = data.replace(b"\r\n", b"\n").strip()
    result = []
    while rest:
        match = PEM.match(rest)
        _require(match and (match[1] != b"CERTIFICATE") == key and len(result) < (1 if key else 10))
        try:
            der = base64.b64decode(match[2].replace(b"\n", b""), validate=True)
        except ValueError:
            raise ReleaseError(INVALID) from None
        _require(der and base64.b64encode(der) == match[2].replace(b"\n", b""))
        # A definite, minimally encoded ASN.1 sequence with no trailing material.
        _require(len(der) > 2 and der[0] == 0x30)
        width = der[1] & 127 if der[1] >= 128 else 0
        _require(der[1] != 128 and width <= 3 and (not width or der[2] != 0))
        length = int.from_bytes(der[2:2 + width], "big") if width else der[1]
        _require(length + 2 + width == len(der) and (not width or length >= 128))
        result.append((match[0] + b"\n", der))
        rest = rest[match.end():].lstrip()
    _require(result)
    return result


def _name(items):
    for group in items:
        for label, value in group:
            if label == "commonName":
                if not value.isprintable() or re.search(r"[/\\]|-----|PRIVATE KEY", value, re.I):
                    return None
                return value[:200] or None
    return None


def _matches(host, is_ip, names):
    for family, value in names:
        if is_ip and family == "IP Address" and host == value:
            return True
        if not is_ip and family == "DNS":
            target = value.lower()
            if target == host or (
                target.startswith("*.") and target.count(".") >= 2
                and target[1:] == host[host.find("."):] and "." in host
            ):
                return True
    return False


class HttpsStore:
    """The caller serializes operations and owns the set of referenced versions."""

    def __init__(self, root, ca_file=None, *, openssl="/usr/bin/openssl", ca_digest=None):
        self.root = Path(root)
        self.ca_file = Path(ca_file) if ca_file else None
        self.ca_digest = ca_digest
        self.openssl = Path(openssl)
        self.versions = self.root / "versions"
        self.preset_dir = self.root / "presets"

    def _prepare(self):
        _directory(self.root, create=True)
        _directory(self.versions, create=True)
        _directory(self.preset_dir, create=True)

    def _run(self, *args, data=b"", check=True):
        _require(self.openssl.is_absolute(), UNAVAILABLE)
        result = subprocess.run(
            [str(self.openssl), *map(str, args)], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
            env={k: v for k, v in os.environ.items()
                 if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP"}} | {"LC_ALL": "C"},
        )
        if not check:
            return result.returncode == 0
        _require(result.returncode == 0 and result.stdout)
        return result.stdout

    def _validate(self, host, cert, key, version="", created=None):
        host, is_ip = _host(host)
        parts = _blocks(cert)
        key = _blocks(key, key=True)[0][0]
        _require(len(set(der for _, der in parts)) == len(parts))
        checks = []
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            temp = Path(folder)
            decoded = []
            for i, (pem, _) in enumerate(parts):
                path = temp / f"cert-{i}.pem"
                _write(path, pem)
                try:
                    decoded.append(ssl._ssl._test_decode_cert(str(path)))
                except (ValueError, ssl.SSLError):
                    raise ReleaseError(INVALID) from None
            leaf = decoded[0]
            leaf_path = temp / "cert-0.pem"
            if any(a["issuer"] != b["subject"] for a, b in zip(decoded, decoded[1:])):
                checks.append("CHAIN_INVALID")
            # Servers present intermediates, never the self-issued trust anchor.
            if (not checks and len(parts) > 1
                    and decoded[-1]["subject"] == decoded[-1]["issuer"]):
                parts.pop()
            names = leaf.get("subjectAltName", ())
            domains = [v for k, v in names if k in ("DNS", "IP Address")]
            _require(len(domains) <= 512 and all(
                len(v) <= 255 and re.fullmatch(r"(?:\*\.)?[A-Za-z0-9_.:-]+", v)
                for v in domains))
            public_key = self._run("x509", "-in", leaf_path, "-noout", "-pubkey")
            supplied = self._run("pkey", "-passin", "pass:", "-check", "-noout",
                                 data=key, check=False)
            _require(supplied)
            supplied = self._run("pkey", "-passin", "pass:", "-pubout", data=key)
            if public_key != supplied:
                checks.append("KEY_MISMATCH")
            if not _matches(host, is_ip, names):
                checks.append("NAME_MISMATCH")
            now = time.time()
            expires = ssl.cert_time_to_seconds(leaf["notAfter"])
            if now >= expires:
                checks.append("EXPIRED")
            if now < ssl.cert_time_to_seconds(leaf["notBefore"]):
                checks.append("NOT_YET_VALID")
            purpose = self._run("x509", "-in", leaf_path, "-noout", "-purpose")
            if not re.search(rb"(?m)^SSL server : Yes\r?$", purpose) or re.search(
                rb"(?m)^SSL server CA : Yes\r?$", purpose
            ):
                checks.append("INVALID_USAGE")
            chain = b"".join(block for block, _ in parts[1:])
            options = ["verify", "-purpose", "sslserver", "-auth_level", "2", "-attime", str(int(now))]
            if chain:
                _write(temp / "intermediates.pem", chain)
                options.extend(["-untrusted", temp / "intermediates.pem"])
            # Both paths require independent trust. Never supply a caller-controlled
            # certificate to -trusted/-CAfile, including an uploaded final root.
            trusted = self._run(*options, leaf_path, check=False)
            if not trusted and self.ca_file:
                anchor = _read(self.ca_file, MAX_CERT, public=True)
                _write(temp / "pinned.pem", anchor)
                trusted = self._run(*options, "-trusted", temp / "pinned.pem", leaf_path, check=False)
            if not trusted and "CHAIN_INVALID" not in checks:
                checks.append("CHAIN_INVALID")
        fingerprint = sha256(parts[0][1])
        entry = dict(
            version=version or fingerprint[:32], host=host, observed_at=_utc(now),
            expires_at=_utc(expires), issuer=_name(leaf["issuer"]), subject=_name(leaf["subject"]),
            fingerprint=fingerprint, domains=domains,
            dns="IP" if is_ip else "UNKNOWN", checks=checks, created_at=created,
        )
        return entry, parts[0][0] + chain, key

    def authority(self):
        """Return a bounded public projection, or an unavailable marker."""
        self._prepare()
        try:
            _require(self.ca_file is not None and self.ca_file.is_absolute())
            raw = _read(self.ca_file, MAX_CERT, public=True)
            _require(self.ca_digest is None or sha256(raw) == self.ca_digest)
            parts = _blocks(raw)
            _require(len(parts) == 1)
            with tempfile.TemporaryDirectory(dir=self.root) as folder:
                path = Path(folder) / "ca.pem"
                _write(path, parts[0][0])
                try:
                    decoded = ssl._ssl._test_decode_cert(str(path))
                except (ValueError, ssl.SSLError):
                    decoded = None
                now = time.time()
                if decoded is None:
                    return dict(subject=None, issuer=None, observed_at=None, expires_at=None,
                                fingerprint=None, checks=["UNAVAILABLE"], certificate_pem="")
                expires = ssl.cert_time_to_seconds(decoded["notAfter"])
                checks = []
                if now >= expires:
                    checks.append("EXPIRED")
                if now < ssl.cert_time_to_seconds(decoded["notBefore"]):
                    checks.append("NOT_YET_VALID")
                text = self._run("x509", "-in", path, "-noout", "-ext", "basicConstraints")
                if (
                    b"CA:TRUE" not in text
                    or decoded["subject"] != decoded["issuer"]
                    or not self._run("verify", "-trusted", path, "-check_ss_sig", "-no_check_time",
                                     "-auth_level", "2", path, check=False)
                ):
                    checks.append("INVALID_USAGE")
            return dict(
                subject=_name(decoded["subject"]), issuer=_name(decoded["issuer"]),
                observed_at=_utc(now), expires_at=_utc(expires),
                fingerprint=sha256(parts[0][1]), checks=checks,
                certificate_pem=parts[0][0].decode("ascii") if not checks else "",
            )
        except (ReleaseError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            return dict(subject=None, issuer=None, observed_at=None, expires_at=None,
                        fingerprint=None, checks=["UNAVAILABLE"], certificate_pem="")

    @_public
    def inspect(self, host, cert_path, key_path, version=""):
        self._prepare()
        return self._validate(host, _read(cert_path, MAX_CERT, public=True),
                              _read(key_path, MAX_KEY), version)[0]

    @_public
    def presets(self):
        self._prepare()
        aliases = []
        for path in self.preset_dir.glob("*.key"):
            if not ALIAS.fullmatch(path.stem):
                continue
            try:
                _blocks(_read(path, MAX_KEY), key=True)
            except (ReleaseError, OSError):
                continue
            aliases.append(path.stem)
        return sorted(aliases)

    @_public
    def save(self, payload, current_cert, current_key):
        self._prepare()
        _require(isinstance(payload, dict) and "host" in payload)
        cert = payload.get("certificate_pem")
        if cert is None:
            cert = _read(current_cert, MAX_CERT, public=True)
        mode = payload.get("key_mode")
        preset = payload.get("preset")
        upload = payload.get("private_key_pem")
        if mode == "CURRENT" and preset is None and upload is None:
            key = _read(current_key, MAX_KEY)
        elif mode == "UPLOAD" and preset is None and type(upload) is str:
            key = upload
        elif mode == "PRESET" and upload is None and type(preset) is str and ALIAS.fullmatch(preset):
            _require(preset in self.presets())
            key = _read(self.preset_dir / f"{preset}.key", MAX_KEY)
        else:
            raise ReleaseError(INVALID)
        return self._store(payload["host"], cert, key)

    def _store(self, host, cert, key):
        created = _utc()
        entry, cert, key = self._validate(host, cert, key, created=created)
        meta = dict(host=entry["host"], created_at=created, nonce=uuid.uuid4().hex,
                    cert=sha256(cert), key=sha256(key))
        data = canonical_bytes(meta)
        version = sha256(data)[:32]
        stage = self.versions / (".pending-" + meta["nonce"])
        stage.mkdir(mode=0o700)
        try:
            _write(stage / CERT, cert)
            _write(stage / KEY, key)
            _write(stage / META, data)
            _sync(stage)
            dest = self.versions / version
            _require(not dest.exists() and not dest.is_symlink(), UNAVAILABLE)
            stage.rename(dest)
            _sync(self.versions)
        finally:
            if stage.exists():
                self._remove(stage)
        return {**entry, "version": version}

    def _load(self, version):
        self._prepare()
        _require(type(version) is str and VERSION.fullmatch(version))
        directory = self.versions / version
        _directory(directory)
        raw = _read(directory / META, 4096)
        _require(sha256(raw)[:32] == version, UNAVAILABLE)
        meta = json.loads(raw)
        cert = _read(directory / CERT, MAX_CERT)
        key = _read(directory / KEY, MAX_KEY)
        _require(sha256(key) == meta["key"] and sha256(cert) == meta["cert"], UNAVAILABLE)
        return meta, cert, key

    @_public
    def paths(self, version):
        self._load(version)
        directory = self.versions / version
        return directory / CERT, directory / KEY

    @_public
    def entry(self, version):
        meta, cert, key = self._load(version)
        return self._validate(meta["host"], cert, key, version, meta["created_at"])[0]

    @_public
    def restore(self, version):
        meta, cert, key = self._load(version)
        return self._store(meta["host"], cert, key)

    @staticmethod
    def _remove(folder):
        for name in (KEY, CERT, META):
            (folder / name).unlink(missing_ok=True)
        folder.rmdir()

    @_public
    def discard(self, version):
        self._load(version)
        self._remove(self.versions / version)
        _sync(self.versions)
