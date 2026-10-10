#!/usr/bin/env python3
"""Print the verified V2 runtime layout for shell consumers.

The installed copy is self-contained because a release directory does not
carry the development ``tools`` tree.  During source-tree tests it delegates
to the canonical ``tools.runtime_release.layout`` implementation so the two
copies are checked through the same interface.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path


def _error(code: str) -> "NoReturn":
    print(f"RUNTIME_LAYOUT_ERROR={code}", file=sys.stderr)
    raise SystemExit(1)


def _safe_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode) and info.st_nlink == 1


def _safe_dir(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _safe_chain(path: Path) -> None:
    current = path
    while current != current.parent:
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                _error("LAYOUT_SYMLINK")
        except OSError:
            _error("LAYOUT_MISSING")
        current = current.parent


def _safe_read(path: Path) -> bytes:
    if not _safe_file(path):
        _error("LAYOUT_FILE_INVALID")
    try:
        return path.read_bytes()
    except OSError:
        _error("LAYOUT_READ_FAILED")
    raise AssertionError


def _flat(root: Path, expected_source: str | None, expected_version: str | None) -> dict[str, object]:
    required = (root / "scripts", root / "VERSION.json", root / "MANIFEST-SHA256.txt", root / "SOURCE-COMMIT.txt")
    if not _safe_dir(required[0]) or not all(_safe_file(path) for path in required[1:]):
        _error("LAYOUT_INCOMPLETE")
    try:
        version = json.loads(_safe_read(root / "VERSION.json").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        _error("VERSION_INVALID")
    if not isinstance(version, dict) or version.get("schema_version") != 2 or version.get("layout") != "flat-v2":
        _error("VERSION_INVALID")
    source_bytes = _safe_read(root / "SOURCE-COMMIT.txt")
    if b"\r" in source_bytes:
        _error("LAYOUT_CRLF")
    source = source_bytes.decode("ascii", "strict").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", source) or version.get("source_commit") != source:
        _error("SOURCE_COMMIT_MISMATCH")
    if expected_source is not None and expected_source != source:
        _error("SOURCE_COMMIT_MISMATCH")
    actual_version = str(version.get("product_version", version.get("version", "")))
    if not actual_version or expected_version is not None and actual_version != expected_version:
        _error("VERSION_MISMATCH")
    declared: dict[str, str] = {}
    manifest_bytes = _safe_read(root / "MANIFEST-SHA256.txt")
    if b"\r" in manifest_bytes:
        _error("LAYOUT_CRLF")
    for line in manifest_bytes.decode("ascii", "strict").splitlines():
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if match is None or match.group(2) in declared or match.group(2) == "MANIFEST-SHA256.txt":
            _error("MANIFEST_INVALID")
        relative = Path(match.group(2))
        if relative.is_absolute() or relative.as_posix() != match.group(2) or any(part in {"", ".", ".."} for part in relative.parts):
            _error("MANIFEST_PATH_INVALID")
        declared[match.group(2)] = match.group(1)
    if not declared:
        _error("MANIFEST_INVALID")
    for relative, expected_hash in declared.items():
        path = root / relative
        if not _safe_file(path) or hashlib.sha256(_safe_read(path)).hexdigest() != expected_hash:
            _error("MANIFEST_HASH_MISMATCH")
    dynamic_files = {".env", "docker-compose.yml"}
    dynamic_dirs = {"config", "journal", "private", ".runtime", ".material"}
    for path in root.rglob("*"):
        if path.is_symlink() or path.is_dir():
            if path.is_symlink():
                _error("LAYOUT_SYMLINK")
            continue
        relative = path.relative_to(root).as_posix()
        if relative == "MANIFEST-SHA256.txt" or relative in declared or relative in dynamic_files:
            continue
        if relative.split("/", 1)[0] in dynamic_dirs:
            continue
        _error("MANIFEST_EXTRA_FILE")
    return {
        "kind": "flat-v2",
        "root": str(root),
        "runtime_root": str(root),
        "script_root": str(root / "scripts"),
        "version": actual_version,
        "source_commit": source,
        "manifest": str(root / "MANIFEST-SHA256.txt"),
        "version_path": str(root / "VERSION.json"),
        "manifest_path": str(root / "MANIFEST-SHA256.txt"),
    }


def _legacy(runtime_root: Path, expected_source: str | None) -> dict[str, object]:
    if runtime_root.name != "p2-003" or runtime_root.parent.name != "deploy" or not _safe_dir(runtime_root / "scripts"):
        _error("LEGACY_LAYOUT_INVALID")
    package = runtime_root.parent.parent
    source_path = package / "SOURCE-COMMIT.txt"
    source = None
    if source_path.exists():
        raw = _safe_read(source_path)
        if b"\r" in raw:
            _error("LAYOUT_CRLF")
        source = raw.decode("ascii", "strict").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", source):
            _error("SOURCE_COMMIT_INVALID")
    if expected_source is not None and source != expected_source:
        _error("SOURCE_COMMIT_MISMATCH")
    return {
        "kind": "legacy",
        "root": str(package),
        "runtime_root": str(runtime_root),
        "script_root": str(runtime_root / "scripts"),
        "version": None,
        "source_commit": source,
        "manifest": None,
        "version_path": None,
        "manifest_path": None,
    }


def resolve(value: str, *, allow_legacy: bool, expected_source: str | None, expected_version: str | None) -> dict[str, object]:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    _safe_chain(candidate)
    if candidate.is_file():
        if candidate.parent.name != "scripts":
            candidate = candidate.parent
        elif candidate.parent.parent.name == "p2-003":
            candidate = candidate.parent.parent
        else:
            candidate = candidate.parent.parent
    elif candidate.is_dir():
        if candidate.name == "scripts":
            candidate = candidate.parent
    else:
        _error("LAYOUT_MISSING")
    if candidate.name == "p2-003" and candidate.parent.name == "deploy":
        if not allow_legacy:
            _error("LEGACY_LAYOUT_NOT_ALLOWED")
        return _legacy(candidate, expected_source)
    return _flat(candidate, expected_source, expected_version)


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("path", nargs="?", default=str(Path(__file__).resolve()))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--allow-legacy", action="store_true")
    parser.add_argument("--expected-source")
    parser.add_argument("--expected-version")
    args = parser.parse_args()
    try:
        repository = Path(__file__).resolve().parents[3]
        tools_path = repository / "tools"
        if tools_path.is_dir() and str(tools_path) not in sys.path:
            sys.path.insert(0, str(tools_path))
        from runtime_release.layout import resolve_layout

        layout = resolve_layout(
            args.path,
            allow_legacy=args.allow_legacy,
            expected_source=args.expected_source,
            expected_version=args.expected_version,
        )
        result = {
            "kind": layout.kind,
            "root": str(layout.root),
            "runtime_root": str(layout.runtime_root),
            "script_root": str(layout.script_root),
            "version": layout.version,
            "source_commit": layout.source_commit,
            "manifest": str(layout.manifest_path) if layout.is_flat else None,
            "version_path": str(layout.version_path) if layout.is_flat else None,
            "manifest_path": str(layout.manifest_path) if layout.is_flat else None,
        }
    except (ImportError, AttributeError):
        result = resolve(
            args.path,
            allow_legacy=args.allow_legacy,
            expected_source=args.expected_source,
            expected_version=args.expected_version,
        )
    except Exception as exc:
        code = getattr(exc, "code", None)
        _error(code if isinstance(code, str) else "LAYOUT_INVALID")
    print(json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
