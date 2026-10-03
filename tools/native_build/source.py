from __future__ import annotations

import hashlib
import stat
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import NativeBuildError, canonical_json, safe_relative_path, sha256_file


@dataclass(frozen=True)
class FrozenSource:
    root: Path
    context: Path
    archive: Path
    source_commit: str
    source_digest: str


def _ensure_safe_parent(root: Path, relative: str) -> Path:
    path = root.joinpath(*relative.split("/"))
    cursor = root
    for component in relative.split("/")[:-1]:
        cursor = cursor / component
        if cursor.exists() and cursor.is_symlink():
            raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "Git archive contains a symlink parent")
        cursor.mkdir(mode=0o755, exist_ok=True)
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
                    target.mkdir(mode=member.mode & 0o7777 or 0o755, exist_ok=False)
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
                target.chmod(member.mode & 0o7777)
    except (tarfile.TarError, OSError) as exc:
        if isinstance(exc, NativeBuildError):
            raise
        raise NativeBuildError("SOURCE_ARCHIVE_INVALID", "unable to safely expand the frozen Git archive") from exc


def _source_tree_digest(context: Path) -> str:
    digest = hashlib.sha256()
    files: list[Path] = []
    for path in context.rglob("*"):
        if path.is_symlink():
            raise NativeBuildError("SOURCE_ARCHIVE_UNSAFE", "frozen source contains a symlink")
        if path.is_file():
            files.append(path)
    for path in sorted(files, key=lambda item: item.relative_to(context).as_posix()):
        relative = path.relative_to(context).as_posix()
        mode = stat.S_IMODE(path.stat().st_mode)
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(f"{mode:04o}".encode("ascii"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(sha256_file(path)))
        digest.update(b"\n")
    return digest.hexdigest()


def freeze_source(repository: Path, source_commit: str, run_root: Path) -> FrozenSource:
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
    digest = _source_tree_digest(context)
    return FrozenSource(
        root=context_root,
        context=context,
        archive=archive,
        source_commit=source_commit,
        source_digest=digest,
    )


def _controlled_files(component_root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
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
