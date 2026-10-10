"""Trusted version-root discovery for the V2 runtime layout.

The layout module is deliberately small at its seam.  It turns an entrypoint
or a directory into a verified :class:`Layout`; callers do not need to repeat
the flat/legacy path rules or inspect a manifest themselves.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .core import ReleaseError as _ReleaseError, sha256


class LayoutError(_ReleaseError):
    """A layout cannot be trusted for runtime path resolution."""


_SHA = re.compile(r"[0-9a-f]{40}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_DYNAMIC_ROOT_FILES = {".env", "docker-compose.yml"}
_DYNAMIC_DIRS = {"config", "journal", "private", ".runtime", ".material"}


def _fail(code: str) -> None:
    raise LayoutError(code)


def _is_regular(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return (
        stat.S_ISREG(info.st_mode)
        and not stat.S_ISLNK(info.st_mode)
        and info.st_nlink == 1
    )


def _is_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _safe_existing(path: Path, *, directory: bool = False) -> Path:
    """Resolve *path* while rejecting symlinked ancestors and leaves."""

    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    # lstat every existing component.  ``Path.resolve`` alone would silently
    # accept a symlink and make a later sibling check meaningless.
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current = current / part
        try:
            info = current.lstat()
        except OSError:
            _fail("LAYOUT_MISSING")
        if stat.S_ISLNK(info.st_mode):
            _fail("LAYOUT_SYMLINK")
        if current != candidate and not stat.S_ISDIR(info.st_mode):
            _fail("LAYOUT_PARENT_INVALID")
    if directory:
        if not _is_directory(candidate):
            _fail("LAYOUT_ROOT_INVALID")
    elif not _is_regular(candidate):
        _fail("LAYOUT_FILE_INVALID")
    return candidate


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        _fail("LAYOUT_READ_FAILED")
    raise AssertionError  # pragma: no cover


def _read_utf8(path: Path, *, ascii_only: bool = False) -> str:
    payload = _read_bytes(path)
    if b"\r" in payload:
        _fail("LAYOUT_CRLF")
    try:
        text = payload.decode("ascii" if ascii_only else "utf-8")
    except UnicodeDecodeError:
        _fail("LAYOUT_ENCODING_INVALID")
    return text


def _validate_manifest(root: Path) -> tuple[dict[str, str], dict[str, Any], str]:
    version_path = root / "VERSION.json"
    source_path = root / "SOURCE-COMMIT.txt"
    manifest_path = root / "MANIFEST-SHA256.txt"
    for required in (version_path, source_path, manifest_path):
        if not _is_regular(required):
            _fail("LAYOUT_STATIC_MISSING")
    version_text = _read_utf8(version_path)
    try:
        version = json.loads(version_text)
    except (TypeError, ValueError):
        _fail("VERSION_INVALID")
    if not isinstance(version, dict) or version.get("schema_version") != 2:
        _fail("VERSION_INVALID")
    if version.get("layout") != "flat-v2":
        _fail("VERSION_LAYOUT_INVALID")
    product_version = version.get("product_version", version.get("version"))
    if not isinstance(product_version, str) or not product_version:
        _fail("VERSION_INVALID")
    source = _read_utf8(source_path, ascii_only=True).strip()
    if not _SHA.fullmatch(source):
        _fail("SOURCE_COMMIT_INVALID")
    if version.get("source_commit") != source:
        _fail("SOURCE_COMMIT_MISMATCH")

    manifest: dict[str, str] = {}
    for line in _read_utf8(manifest_path, ascii_only=True).splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if match is None:
            _fail("MANIFEST_INVALID")
        digest, relative = match.groups()
        relative_path = Path(relative)
        if relative_path.is_absolute() or relative_path.as_posix() != relative:
            _fail("MANIFEST_PATH_INVALID")
        if relative in manifest or relative == "MANIFEST-SHA256.txt":
            _fail("MANIFEST_DUPLICATE")
        if any(part in {"", ".", ".."} for part in relative_path.parts):
            _fail("MANIFEST_PATH_INVALID")
        manifest[relative] = digest
    if not manifest:
        _fail("MANIFEST_INVALID")
    for relative, expected in manifest.items():
        path = root / relative
        if not _is_regular(path):
            _fail("MANIFEST_MISSING_FILE")
        if sha256(_read_bytes(path)) != expected:
            _fail("MANIFEST_HASH_MISMATCH")
    _validate_no_extra_files(root, set(manifest))
    return manifest, version, source


def _validate_no_extra_files(root: Path, declared: set[str]) -> None:
    for candidate in root.rglob("*"):
        relative = candidate.relative_to(root).as_posix()
        if candidate.is_symlink():
            _fail("LAYOUT_SYMLINK")
        if candidate.is_dir():
            continue
        if relative == "MANIFEST-SHA256.txt" or relative in declared:
            continue
        first = relative.split("/", 1)[0]
        if first in _DYNAMIC_DIRS or relative in _DYNAMIC_ROOT_FILES:
            continue
        _fail("MANIFEST_EXTRA_FILE")


@dataclass(frozen=True)
class Layout:
    """Verified paths for a flat-v2 or explicitly selected legacy package."""

    root: Path
    kind: str
    version: str | None
    source_commit: str | None
    script_root: Path
    runtime_root: Path
    manifest: Mapping[str, str]
    version_record: Mapping[str, Any]

    @property
    def is_flat(self) -> bool:
        return self.kind == "flat-v2"

    @property
    def package_root(self) -> Path:
        return self.root

    @property
    def is_legacy(self) -> bool:
        return self.kind == "legacy"

    @property
    def extensions_root(self) -> Path:
        return self.root / "extensions"

    @property
    def offline_images_root(self) -> Path:
        return self.root / "offline-images"

    @property
    def version_path(self) -> Path:
        return self.root / "VERSION.json"

    @property
    def manifest_path(self) -> Path:
        return self.root / "MANIFEST-SHA256.txt"

    def path(self, relative: str | os.PathLike[str]) -> Path:
        candidate = Path(relative)
        if candidate.is_absolute() or candidate.as_posix() != str(relative).replace(
            "\\", "/"
        ):
            _fail("LAYOUT_PATH_INVALID")
        if any(part in {"", ".", ".."} for part in candidate.parts):
            _fail("LAYOUT_PATH_INVALID")
        if self.is_legacy and (candidate.parts[0:1] == ("scripts",)):
            return self.script_root / Path(*candidate.parts[1:])
        return self.root / candidate

    def __getitem__(self, key: str) -> Any:
        aliases = {
            "package_root": self.root,
            "root": self.root,
            "runtime_root": self.runtime_root,
            "script_root": self.script_root,
            "kind": self.kind,
            "version": self.version,
            "source_commit": self.source_commit,
            "manifest": self.manifest,
        }
        if key not in aliases:
            raise KeyError(key)
        return aliases[key]


def _candidate_from_input(value: str | os.PathLike[str]) -> tuple[Path, bool]:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    if candidate.exists() and candidate.is_file():
        candidate = _safe_existing(candidate)
        if candidate.parent.name != "scripts":
            return candidate.parent, False
        if candidate.parent.parent.name == "p2-003":
            return candidate.parent.parent, True
        return candidate.parent.parent, False
    candidate = _safe_existing(candidate, directory=True)
    if candidate.name == "scripts":
        candidate = candidate.parent
    if candidate.name == "p2-003" and candidate.parent.name == "deploy":
        return candidate, True
    return candidate, False


def _resolve_legacy(runtime_root: Path, *, expected_source: str | None) -> Layout:
    if runtime_root.name != "p2-003" or runtime_root.parent.name != "deploy":
        _fail("LEGACY_LAYOUT_INVALID")
    package = runtime_root.parent.parent
    _safe_existing(package, directory=True)
    deploy = runtime_root.parent
    if not _is_directory(deploy) or not _is_directory(runtime_root / "scripts"):
        _fail("LEGACY_LAYOUT_INVALID")
    # Legacy consumers are allowed to inspect only the package's own direct
    # p2-003 tree.  A symlinked sibling or a nested deploy path is rejected by
    # the component checks above; sibling packages remain valid rollback data.
    source_path = package / "SOURCE-COMMIT.txt"
    source = None
    if source_path.exists():
        if not _is_regular(source_path):
            _fail("LEGACY_PACKAGE_INVALID")
        source = _read_utf8(source_path, ascii_only=True).strip()
        if not _SHA.fullmatch(source):
            _fail("SOURCE_COMMIT_INVALID")
        if expected_source is not None and source != expected_source:
            _fail("SOURCE_COMMIT_MISMATCH")
    elif expected_source is not None:
        _fail("SOURCE_COMMIT_MISSING")
    return Layout(
        root=package,
        kind="legacy",
        version=None,
        source_commit=source,
        script_root=runtime_root / "scripts",
        runtime_root=runtime_root,
        manifest={},
        version_record={},
    )


def resolve_layout(
    script_or_root: str | os.PathLike[str],
    *,
    expected_source: str | None = None,
    expected_version: str | None = None,
    allow_legacy: bool = False,
) -> Layout:
    """Return a verified layout for an entrypoint or package root.

    Legacy resolution is opt-in.  Without ``allow_legacy`` a path under
    ``deploy/p2-003`` is rejected even when the legacy files are otherwise
    well formed, preventing accidental fallback from a flat-v2 package.
    """

    root, legacy = _candidate_from_input(script_or_root)
    if legacy:
        if not allow_legacy:
            _fail("LEGACY_LAYOUT_NOT_ALLOWED")
        return _resolve_legacy(root, expected_source=expected_source)
    root = _safe_existing(root, directory=True)
    flat_markers = (
        root / "scripts",
        root / "VERSION.json",
        root / "MANIFEST-SHA256.txt",
    )
    if not all(
        _is_directory(flat_markers[0])
        if marker == flat_markers[0]
        else _is_regular(marker)
        for marker in flat_markers
    ):
        # A directory that looks like a package but is incomplete should fail
        # as a flat layout; it must not silently become a legacy path.
        if (
            (root / "scripts").exists()
            or (root / "VERSION.json").exists()
            or (root / "MANIFEST-SHA256.txt").exists()
        ):
            _fail("LAYOUT_INCOMPLETE")
        _fail("LAYOUT_NOT_FOUND")
    manifest, version_record, source = _validate_manifest(root)
    actual_version = str(
        version_record.get("product_version", version_record.get("version", ""))
    )
    if expected_source is not None:
        if not _SHA.fullmatch(expected_source) or source != expected_source:
            _fail("SOURCE_COMMIT_MISMATCH")
    if expected_version is not None and actual_version != expected_version:
        _fail("VERSION_MISMATCH")
    return Layout(
        root=root,
        kind="flat-v2",
        version=actual_version,
        source_commit=source,
        script_root=root / "scripts",
        runtime_root=root,
        manifest=manifest,
        version_record=version_record,
    )


__all__ = ["Layout", "LayoutError", "resolve_layout"]
