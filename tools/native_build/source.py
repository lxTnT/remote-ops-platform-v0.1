from __future__ import annotations

import hashlib
import os
import json
import shutil
import stat
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .contracts import NativeBuildError, canonical_json, safe_relative_path, sha256_file


@dataclass(frozen=True)
class FrozenSource:
    root: Path
    context: Path
    archive: Path
    source_commit: str
    source_digest: str
    archive_digest: str
    tracked_files: tuple[str, ...] = ()


def _owner_marker(root: Path) -> Path:
    return root / ".native-source-owner.json"


def _write_owner_marker(
    root: Path,
    *,
    run_id: str,
    source_commit: str,
    source_digest: str,
    archive_digest: str,
    tracked_files: tuple[str, ...],
) -> None:
    marker = _owner_marker(root)
    payload = {
        "schema_version": 1,
        "run_id": run_id,
        "root": str(root),
        "source_commit": source_commit,
        "source_digest": source_digest,
        "archive_digest": archive_digest,
        "tracked_files": list(tracked_files),
    }
    try:
        with marker.open("xb") as stream:
            stream.write(canonical_json(payload))
            stream.flush()
            os.fsync(stream.fileno())
        marker.chmod(0o600)
    except (FileExistsError, OSError) as exc:
        raise NativeBuildError("SOURCE_OWNER_MARKER_FAILED", "unable to create the frozen source owner marker") from exc


def _ensure_safe_parent(root: Path, relative: str) -> Path:
    path = root.joinpath(*relative.split("/"))
    cursor = root
    for component in relative.split("/")[:-1]:
        cursor = cursor / component
        if cursor.exists() and cursor.is_symlink():
            raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "Git archive contains a symlink parent")
        cursor.mkdir(mode=0o755, exist_ok=True)
        cursor.chmod(0o755)
    return path


def _extract_git_archive(archive: Path, context: Path) -> None:
    try:
        with tarfile.open(archive, mode="r:") as stream:
            members = stream.getmembers()
            for member in members:
                relative = safe_relative_path(member.name.rstrip("/")) if member.name.rstrip("/") else ""
                if not relative:
                    continue
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "Git archive contains a link or device entry")
                target = _ensure_safe_parent(context, relative)
                if member.isdir():
                    target.mkdir(mode=0o755, exist_ok=False)
                    target.chmod(0o755)
                    continue
                if not member.isfile():
                    raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "Git archive contains an unsupported entry")
                if target.exists() or target.is_symlink():
                    raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "Git archive contains a duplicate path")
                source = stream.extractfile(member)
                if source is None:
                    raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "Git archive file cannot be read")
                with target.open("xb") as destination:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        destination.write(block)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
    except (tarfile.TarError, OSError) as exc:
        if isinstance(exc, NativeBuildError):
            raise
        raise NativeBuildError("SOURCE_ARCHIVE_INVALID", "unable to safely expand the frozen Git archive") from exc


_GENERATED_ROOTS = frozenset(
    {
        "target",
        "node_modules",
        "dist",
        ".native-build",
        "wheels",
        "__pycache__",
        ".pytest_cache",
    }
)


def _is_generated_relative(relative: str) -> bool:
    parts = relative.replace("\\", "/").split("/")
    return any(part in _GENERATED_ROOTS for part in parts)


def _tracked_file_paths(context: Path) -> tuple[str, ...]:
    paths: list[str] = []
    for path in context.rglob("*"):
        if path.is_symlink():
            raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "frozen source contains a symlink")
        if path.is_file():
            paths.append(path.relative_to(context).as_posix())
    return tuple(sorted(paths))


def archive_file_modes(archive: Path) -> dict[str, int]:
    """Executable semantics come from the protected Git archive, never host stat."""
    with tarfile.open(archive, "r:") as stream:
        return {safe_relative_path(m.name): 0o755 if m.mode & 0o111 else 0o644
                for m in stream.getmembers() if m.isfile()}


def _source_tree_digest(context: Path, tracked_files: Iterable[str] | None = None,
                        git_modes: dict[str, int] | None = None) -> str:
    digest = hashlib.sha256()
    digest.update(b"native-source-metadata-v1:directory=0755;owner=0:0;file=git-exec\n")
    paths = tuple(tracked_files) if tracked_files is not None else _tracked_file_paths(context)
    for relative in sorted(paths):
        try:
            path = context.joinpath(*relative.split("/"))
            info = path.lstat()
        except OSError as exc:
            raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen source file is unavailable") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen source file changed type")
        mode = git_modes[relative] if git_modes is not None else stat.S_IMODE(info.st_mode)
        if os.name == "posix" and stat.S_IMODE(info.st_mode) != mode:
            raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen Git file mode differs")
        for parent in path.parents:
            if parent == context:
                break
            parent_info = parent.lstat()
            if (not stat.S_ISDIR(parent_info.st_mode)
                or (os.name == "posix" and stat.S_IMODE(parent_info.st_mode) != 0o755)):
                raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen source directory type/mode differs")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(f"{mode:04o}".encode("ascii"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(sha256_file(path)))
        digest.update(b"\n")
    return digest.hexdigest()


def freeze_source(repository: Path, source_commit: str, run_root: Path, run_id: str = "unknown") -> FrozenSource:
    context_root = run_root / "source"
    context = context_root / "context"
    archive = context_root / "source.tar"
    try:
        context.mkdir(mode=0o700, parents=True, exist_ok=False)
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "archive",
                "--format=tar",
                f"--output={archive}",
                source_commit,
            ],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NativeBuildError("SOURCE_ARCHIVE_FAILED", "unable to create the frozen Git archive") from exc
    if result.returncode != 0 or not archive.is_file():
        raise NativeBuildError("SOURCE_ARCHIVE_FAILED", "git archive did not produce a source archive")
    _extract_git_archive(archive, context)
    tracked_files = _tracked_file_paths(context)
    digest = _source_tree_digest(context, tracked_files, archive_file_modes(archive))
    archive_digest = sha256_file(archive)
    _write_owner_marker(
        context_root,
        run_id=run_id,
        source_commit=source_commit,
        source_digest=digest,
        archive_digest=archive_digest,
        tracked_files=tracked_files,
    )
    return FrozenSource(
        root=context_root,
        context=context,
        archive=archive,
        source_commit=source_commit,
        source_digest=digest,
        archive_digest=archive_digest,
        tracked_files=tracked_files,
    )


def verify_frozen_source(
    *,
    root: Path,
    context: Path,
    archive: Path,
    run_root: Path,
    run_id: str,
    source_commit: str,
    source_digest: str,
    archive_digest: str,
) -> FrozenSource:
    expected_root = (run_root / "source").resolve()
    try:
        actual_root = root.resolve(strict=True)
        actual_context = context.resolve(strict=True)
        actual_archive = archive.resolve(strict=True)
    except OSError as exc:
        raise NativeBuildError("RESUME_SOURCE_INVALID", "frozen source path is unavailable") from exc
    if actual_root != expected_root or actual_context != actual_root / "context" or actual_archive != actual_root / "source.tar":
        raise NativeBuildError("RESUME_SOURCE_INVALID", "journal source path escaped the owned run root")
    for path in (root, context, archive):
        if path.is_symlink():
            raise NativeBuildError("RESUME_SOURCE_INVALID", "frozen source path contains a symlink")
    marker = _owner_marker(root)
    try:
        document = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NativeBuildError("RESUME_SOURCE_INVALID", "frozen source owner marker is unreadable") from exc
    tracked_files = tuple(document.get("tracked_files", ())) if isinstance(document, dict) else ()
    if not tracked_files or any(not isinstance(value, str) or not value for value in tracked_files):
        raise NativeBuildError("RESUME_SOURCE_INVALID", "frozen source owner marker lacks tracked file identity")
    expected = {
        "schema_version": 1,
        "run_id": run_id,
        "root": str(root),
        "source_commit": source_commit,
        "source_digest": source_digest,
        "archive_digest": archive_digest,
        "tracked_files": list(tracked_files),
    }
    if document != expected:
        raise NativeBuildError("RESUME_SOURCE_INVALID", "frozen source owner marker does not match the run receipt")
    tracked_set = set(tracked_files)
    for path in context.rglob("*"):
        relative = path.relative_to(context).as_posix()
        if path.is_symlink():
            if relative in tracked_set or not _is_generated_relative(relative):
                raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen source contains an unexpected symlink")
            continue
        if path.is_file() and relative not in tracked_set and not _is_generated_relative(relative):
            raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen source contains an unexpected file")
    if sha256_file(archive) != archive_digest or _source_tree_digest(context, tracked_files, archive_file_modes(archive)) != source_digest:
        raise NativeBuildError("RESUME_SOURCE_CHANGED", "frozen source bytes differ from the run receipt")
    return FrozenSource(
        root=root,
        context=context,
        archive=archive,
        source_commit=source_commit,
        source_digest=source_digest,
        archive_digest=archive_digest,
        tracked_files=tracked_files,
    )


def create_build_attempt(frozen: FrozenSource, run_root: Path, name: str) -> Path:
    """Copy frozen source into an owned per-stage build attempt directory.

    Build tools are allowed to write their normal outputs below this copy.  The
    frozen Git archive and its tracked digest remain untouched for resume.
    """

    if not name or any(part in {"", ".", ".."} for part in name.replace("\\", "/").split("/")):
        raise NativeBuildError("BUILD_ATTEMPT_INVALID", "build attempt name is unsafe")
    attempts = run_root / "attempts"
    attempts.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = attempts / name
    if destination.exists() or destination.is_symlink():
        raise NativeBuildError("BUILD_ATTEMPT_COLLISION", "build attempt directory already exists")
    try:
        shutil.copytree(frozen.context, destination, symlinks=False)
    except OSError as exc:
        raise NativeBuildError("BUILD_ATTEMPT_COPY_FAILED", "unable to create the build attempt copy") from exc
    destination.chmod(0o700)
    return destination


def _controlled_files(component_root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    if (component_root / 'ldap-dependencies.lock').is_file():
        result['ldap-dependencies.lock'] = sha256_file(component_root / 'ldap-dependencies.lock')
    wheelhouse = component_root / 'ldap-wheelhouse'
    if wheelhouse.is_dir():
        for path in sorted(wheelhouse.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise NativeBuildError('SOURCE_MANIFEST_UNSAFE', 'LDAP dependency input is not an ordinary file')
            result[path.relative_to(component_root).as_posix()] = sha256_file(path)
    for relative in ("pyproject.toml", "alembic.ini"):
        path = component_root / relative
        if not path.is_file() or path.is_symlink():
            raise NativeBuildError("SOURCE_MANIFEST_MISSING", f"controlled source file is missing: {relative}")
        result[relative] = sha256_file(path)
    for root_name in ("app", "alembic"):
        root = component_root / root_name
        if not root.is_dir() or root.is_symlink():
            raise NativeBuildError("SOURCE_MANIFEST_MISSING", f"controlled source tree is missing: {root_name}")
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise NativeBuildError("SOURCE_MANIFEST_UNSAFE", "controlled source tree contains a symlink")
            if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            result[path.relative_to(component_root).as_posix()] = sha256_file(path)
    return result


def write_source_manifest(
    context: Path,
    *,
    source_commit: str,
    component: str,
    entrypoint: str,
    destination: Path,
    runtime_env: str | None = None,
) -> dict[str, Any]:
    component_root = context / component
    entrypoint_path = context / entrypoint
    preflight_path = context / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh"
    for path, code in (
        (entrypoint_path, "SOURCE_MANIFEST_ENTRYPOINT_MISSING"),
        (preflight_path, "SOURCE_MANIFEST_PREFLIGHT_MISSING"),
    ):
        if not path.is_file() or path.is_symlink():
            raise NativeBuildError(code, f"required source file is missing: {path}")
    payload: dict[str, Any] = {
        "source_commit": source_commit,
        "component": component,
        "files": _controlled_files(component_root),
        "entrypoint_sha256": sha256_file(entrypoint_path),
        "fe01221_preflight_sha256": sha256_file(preflight_path),
    }
    if runtime_env is not None:
        runtime_env_path = context / runtime_env
        if not runtime_env_path.is_file() or runtime_env_path.is_symlink():
            raise NativeBuildError("SOURCE_MANIFEST_RUNTIME_ENV_MISSING", "runtime environment helper is missing")
        payload["runtime_env_sha256"] = sha256_file(runtime_env_path)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination.write_bytes(canonical_json(payload))
    destination.chmod(0o644)
    return payload


def source_file_list(context: Path) -> list[str]:
    return sorted(path.relative_to(context).as_posix() for path in context.rglob("*") if path.is_file())
