"""R2 deterministic input expectations, independent of candidate image contents."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from .contracts import NativeBuildError, canonical_json, sha256_file


def _file(path: Path, mode: int) -> dict[str, Any]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise NativeBuildError(
            "NATIVE_EXPECTED_SOURCE_UNSAFE",
            "expected source is not a single ordinary file",
        )
    return {
        "kind": "file",
        "mode": mode,
        "uid": 0,
        "gid": 0,
        "sha256": sha256_file(path),
    }


def _directories(result: dict[str, dict[str, Any]], path: str, root: str) -> None:
    current = PurePosixPath(path).parent
    boundary = PurePosixPath(root)
    while current == boundary or boundary in current.parents:
        result[str(current)] = {
            "kind": "directory",
            "mode": 0o755,
            "uid": 0,
            "gid": 0,
            "sha256": None,
        }
        if current == boundary:
            break
        current = current.parent


def source_expected(
    component_root: Path,
    modes: Mapping[str, int],
    manifest: Path,
    special: Mapping[str, tuple[Path, int]],
    workspace: str,
    manifest_target: str,
) -> dict[str, dict[str, Any]]:
    document = json.loads(manifest.read_bytes())
    controlled = document.get("files", {})
    if (
        not modes
        or not isinstance(controlled, dict)
        or not controlled
        or not set(controlled) <= set(modes)
    ):
        raise NativeBuildError(
            "NATIVE_EXPECTED_SOURCE_INCOMPLETE",
            "frozen source set does not cover the manifest",
        )
    result = {}
    for relative, mode in modes.items():
        if (
            mode not in {0o644, 0o755}
            or PurePosixPath(relative).is_absolute()
            or ".." in PurePosixPath(relative).parts
        ):
            raise NativeBuildError(
                "NATIVE_EXPECTED_SOURCE_UNSAFE", "frozen Git file mode/path is invalid"
            )
        target = workspace + "/" + relative
        metadata = _file(component_root / relative, mode)
        if relative in controlled and metadata["sha256"] != controlled[relative]:
            raise NativeBuildError(
                "NATIVE_EXPECTED_SOURCE_CHANGED",
                "generated manifest differs from frozen bytes",
            )
        result[target] = metadata
        _directories(result, target, workspace)
    for target, (source, mode) in special.items():
        result[target] = _file(source, mode)
    result[manifest_target] = {
        "kind": "file",
        "mode": 0o644,
        "uid": 0,
        "gid": 0,
        "semantic_sha256": hashlib.sha256(canonical_json(document)).hexdigest(),
    }
    return result


def frontend_expected(
    dist: Path, nginx: Path, baseline_rows: Iterable[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    if dist.is_symlink() or not dist.is_dir():
        raise NativeBuildError(
            "FRONTEND_OUTPUT_UNSAFE", "dist root is not an ordinary directory"
        )
    result = {}
    for row in baseline_rows:
        path = str(row["path"])
        if (
            path != "/usr/share/nginx/html"
            and not path.startswith("/usr/share/nginx/html/")
            and path not in {"/etc/nginx/nginx.conf", "/etc/nginx/conf.d/default.conf"}
        ):
            raise NativeBuildError(
                "FRONTEND_BASELINE_VIEW_INVALID",
                "baseline probe contains an unexpected path",
            )
        if path in result or row.get("kind") not in {"file", "directory"}:
            raise NativeBuildError(
                "FRONTEND_BASELINE_VIEW_INVALID", "baseline probe type/path is invalid"
            )
        if row["kind"] == "file" and (row.get("nlink") != 1 or not row.get("sha256")):
            raise NativeBuildError(
                "FRONTEND_BASELINE_VIEW_INVALID",
                "baseline public file is linked or unbound",
            )
        if (
            path in {"/etc/nginx/nginx.conf", "/etc/nginx/conf.d/default.conf"}
            and row["kind"] != "file"
        ):
            raise NativeBuildError(
                "FRONTEND_BASELINE_VIEW_INVALID", "baseline config is not a file"
            )
        if path == "/usr/share/nginx/html" and row["kind"] != "directory":
            raise NativeBuildError(
                "FRONTEND_BASELINE_VIEW_INVALID",
                "baseline public root is not a directory",
            )
        result[path] = {k: row.get(k) for k in ["kind", "mode", "uid", "gid", "sha256"]}
        if path.startswith("/usr/share/nginx/html"):
            result[path].update(
                mode=0o755 if row["kind"] == "directory" else 0o644, uid=0, gid=0
            )
    if (
        not {
            "/usr/share/nginx/html",
            "/etc/nginx/nginx.conf",
            "/etc/nginx/conf.d/default.conf",
        }
        <= result.keys()
    ):
        raise NativeBuildError(
            "FRONTEND_BASELINE_VIEW_INVALID",
            "baseline configuration/public root is missing",
        )
    files = list(dist.rglob("*"))
    if not (dist / "index.html").is_file():
        raise NativeBuildError("FRONTEND_OUTPUT_INVALID", "built dist index is missing")
    for source in files:
        target = "/usr/share/nginx/html/" + source.relative_to(dist).as_posix()
        if source.is_symlink():
            raise NativeBuildError("FRONTEND_OUTPUT_UNSAFE", "dist contains a link")
        if target in result and result[target]["kind"] != (
            "directory" if source.is_dir() else "file"
        ):
            raise NativeBuildError(
                "FRONTEND_OUTPUT_UNSAFE", "dist conflicts with baseline path type"
            )
        if source.is_dir():
            result[target] = {
                "kind": "directory",
                "mode": 0o755,
                "uid": 0,
                "gid": 0,
                "sha256": None,
            }
        else:
            result[target] = _file(source, 0o644)
            _directories(result, target, "/usr/share/nginx/html")
    result["/etc/nginx/conf.d/default.conf"] = _file(nginx, 0o644)
    return result


def validate_view(
    rows: Iterable[Mapping[str, Any]], expected: Mapping[str, Mapping[str, Any]]
) -> None:
    actual = {}
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("path"), str):
            raise NativeBuildError(
                "NATIVE_FINAL_VIEW_MISMATCH", "final view row/path is malformed"
            )
        path = row.get("path")
        if path in actual:
            raise NativeBuildError(
                "NATIVE_FINAL_VIEW_MISMATCH", "final view contains duplicate paths"
            )
        actual[path] = row
    if set(actual) != set(expected):
        raise NativeBuildError(
            "NATIVE_FINAL_VIEW_MISMATCH", "final path set differs from frozen inputs"
        )
    for path, target in expected.items():
        row = actual[path]
        if any(row.get(k) != target[k] for k in ("kind", "mode", "uid", "gid")):
            raise NativeBuildError(
                "NATIVE_FINAL_VIEW_MISMATCH", "final type/mode/owner differs"
            )
        nlink = row.get("nlink")
        if (
            type(nlink) is not int
            or nlink < 1
            or (target["kind"] == "file" and nlink != 1)
        ):
            raise NativeBuildError(
                "NATIVE_FINAL_VIEW_MISMATCH", "final link count is not valid"
            )
        for key in ("sha256", "semantic_sha256"):
            if target.get(key) is not None and row.get(key) != target[key]:
                raise NativeBuildError(
                    "NATIVE_FINAL_VIEW_MISMATCH",
                    "final bytes/manifest differ from frozen inputs",
                )


def validate_frontend_config(
    baseline: Mapping[str, Any], actual: Mapping[str, Any], source_commit: str
) -> None:
    before, after = baseline.get("Config", {}), actual.get("Config", {})
    for key in (set(before) | set(after)) - {"Labels", "ExposedPorts", "Healthcheck"}:
        if before.get(key) != after.get(key):
            raise NativeBuildError(
                "FRONTEND_CONFIG_MISMATCH",
                "inherited frontend default configuration changed",
            )
    exposed = dict(before.get("ExposedPorts") or {})
    exposed["8080/tcp"] = {}
    if after.get("ExposedPorts") != exposed:
        raise NativeBuildError(
            "FRONTEND_CONFIG_MISMATCH", "frontend exposed ports differ"
        )
    health = after.get("Healthcheck") or {}
    expected_health = {
        "Test": ["CMD-SHELL", "wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1"],
        "Interval": 10000000000,
        "Timeout": 3000000000,
        "Retries": 12,
    }
    if (
        set(health) - (set(expected_health) | {"StartPeriod", "StartInterval"})
        or any(health.get(k) != v for k, v in expected_health.items())
        or any(health.get(k, 0) != 0 for k in ("StartPeriod", "StartInterval"))
    ):
        raise NativeBuildError(
            "FRONTEND_CONFIG_MISMATCH", "frontend health configuration differs"
        )
    labels = dict(before.get("Labels") or {})
    labels.update(
        {
            "org.opencontainers.image.title": "RemoteOps frontend",
            "org.opencontainers.image.description": "Frozen Vue production frontend",
            "org.opencontainers.image.revision": source_commit,
            "com.remoteops.build.mode": "online",
        }
    )
    if after.get("Labels") != labels:
        raise NativeBuildError("FRONTEND_CONFIG_MISMATCH", "frontend labels differ")
    basefs, finalfs = baseline.get("RootFS", {}), actual.get("RootFS", {})
    prefix, layers = basefs.get("Layers"), finalfs.get("Layers")
    if (
        not isinstance(prefix, list)
        or not prefix
        or not isinstance(layers, list)
        or basefs.get("Type") != finalfs.get("Type")
        or layers[: len(prefix)] != prefix
        or len(layers) <= len(prefix)
    ):
        raise NativeBuildError(
            "FRONTEND_CONFIG_MISMATCH", "frontend baseline RootFS prefix changed"
        )
