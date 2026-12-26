"""Material assembly and verification for a V2 flat release directory.

This module owns only static material.  It never loads an image, starts a
Compose project, reads a secret, or writes a runtime configuration.  The
published result is therefore ``MATERIAL_READY`` and remains distinct from
the configuration worker's ``CONFIGURED`` state.
"""

from __future__ import annotations

import hashlib
import json
import ctypes
import errno
import os
import re
import stat
import subprocess
import tarfile
import tempfile
import uuid
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import ReleaseError, canonical_bytes, file_identity, fsync_directory, read_ordinary, sha256
from .config import LDAP_DIRECTORY_LOOKUP, LDAP_DIRECTORY_LOOKUP_MARKER
from .layout import Layout, resolve_layout


_SHA = re.compile(r"[0-9a-f]{40}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_PRODUCT_VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_ACCEPTED_NATIVE_STATES = {"PASS", "SUCCESS", "SUCCEEDED", "COMPLETE", "COMPLETED"}
_UNKNOWN_NATIVE_STATES = {"UNKNOWN", "RUNNING", "PENDING", "IN_PROGRESS", "INCOMPLETE"}
_IMAGE_SUFFIXES = ("api", "gateway", "frontend")
STOCK_GUACD_IMAGE = "guacamole/guacd:1.6.0"
GUACD_UPSTREAM = "1f664e08feae6e7d15d8146b78acab2e6fb470ae"
GUACD_PATCH = "gateway/guacd/shared-drive.patch"
_OFFICIAL_IMAGES = (
    "mysql:8.4",
    "mysql:8.0",
    "guacamole/guacamole:1.6.0",
    STOCK_GUACD_IMAGE,
    "nginx:1.27-alpine",
)
_STATIC_RESERVED = {
    "VERSION.json",
    "RELEASE-NOTES.md",
    "MANIFEST-SHA256.txt",
    "SOURCE-COMMIT.txt",
}
_DYNAMIC_FILES = {".env", "docker-compose.yml"}
_DYNAMIC_DIRS = {"config", "journal", "private", ".runtime", ".material"}
_LEGACY_RUNTIME_RELEASE_FILES = tuple(
    f"tools/runtime_release/{name}.py"
    for name in (
        "__init__",
        "core",
        "layout",
        "material",
        "config",
        "config_continuation",
        "locks",
        "owner",
        "operations",
        "application",
        "legacy",
        "cli",
        "c2_shared",
        "c2_config",
        "c2_producer",
        "onboarding",
        "onboarding_service",
        "schema_native",
        "schema_versions",
        "schema_transition",
        "source_material",
    )
) + ("backend/app/registration_source.py", "backend/app/catalog_inventory.py", "backend/app/onboarding_contract.py")
_CONFIRM_RUNTIME_RELEASE_FILES = _LEGACY_RUNTIME_RELEASE_FILES + (
    "tools/runtime_release/deploy_confirmation.py",
)
_RUNTIME_RELEASE_FILES = _CONFIRM_RUNTIME_RELEASE_FILES + (
    "tools/runtime_release/artifact_proof.py", "tools/runtime_release/off_worker.py",
    "tools/runtime_release/asset_store.py",
    "tools/runtime_release/https_store.py",
    "tools/runtime_release/https_ingress.py",
    "tools/runtime_release/https_service.py",
)
_LEGACY_DEPLOY_SCRIPT_FILES = (
    "deploy/p2-003/scripts/remoteops",
    "deploy/p2-003/scripts/resource-onboarding-install.sh",
    "deploy/p2-003/scripts/p2-003e-generate-catalog.py",
    "deploy/p2-003/scripts/runtime-layout.py",
    "deploy/p2-003/scripts/layout_common.sh",
    "deploy/p2-003/scripts/app-entrypoint.sh",
    "deploy/p2-003/scripts/gateway-entrypoint.sh",
    "deploy/p2-003/scripts/guacamole-entrypoint.sh",
    "deploy/p2-003/scripts/runtime-env.sh",
    "deploy/p2-003/scripts/ubuntu-preflight.sh",
    "deploy/p2-003/scripts/ubuntu-deploy.sh",
    "deploy/p2-003/scripts/ubuntu-validate.sh",
    "deploy/p2-003/scripts/fe012-21-contract-preflight.sh",
    "deploy/p2-003/scripts/p2-003e-precheck.sh",
    "deploy/p2-003/scripts/p2-003e-record-readiness.sh",
    "deploy/p2-003/scripts/proxmox-refresh-control.sh",
    "deploy/p2-003/scripts/proxmox-refresh-env.py",
    "deploy/p2-003/scripts/verify-guacamole-catalog-binding.sh",
    "deploy/p2-003/scripts/validate-extension-jar.sh",
    "deploy/p2-003/scripts/bind-extension-jar.sh",
    "deploy/p2-003/scripts/rollback.sh",
    "deploy/p2-003/scripts/validate-image-provenance.sh",
    "deploy/p2-003/scripts/validate-network-policy.py",
    "deploy/p2-003/scripts/validate-browser-origin.py",
    "deploy/p2-003/scripts/validate-nginx-browser.py",
    "deploy/p2-003/scripts/validate-egress-evidence.sh",
)
_DEPLOY_SCRIPT_FILES = _LEGACY_DEPLOY_SCRIPT_FILES + ("deploy/p2-003/scripts/vm-power-service.py",)
_DEPLOY_STATIC_FILES = (
    "deploy/vm-power/docker-compose.yml",
    "deploy/p2-003/systemd/remote-ops-vm-power@.service",
    "deploy/p2-003/systemd/remote-ops-https.service",
    "deploy/p2-003/systemd/remote-ops-resource-onboarding.service",
    "deploy/p2-003/docker-compose.yml",
    "deploy/p2-003/.env.example",
    "deploy/p2-003/Dockerfile.app",
    "deploy/p2-003/Dockerfile.gateway",
    "deploy/p2-003/nginx/README.md",
    "deploy/p2-003/nginx/remote-ops-p2-003-http.conf.template",
    "deploy/p2-003/nginx/remote-ops-p2-003.conf.template",
)
_FIXED_SOURCE_FILES = _RUNTIME_RELEASE_FILES + _DEPLOY_SCRIPT_FILES + _DEPLOY_STATIC_FILES + ('tools/artifact-revocations.json',)
_LEGACY_FIXED_STATIC_MATERIALS = tuple(
    [
        *(f"scripts/{Path(relative).name}" for relative in _LEGACY_DEPLOY_SCRIPT_FILES),
        *(f"scripts/runtime_release/{Path(relative).name}" for relative in _LEGACY_RUNTIME_RELEASE_FILES),
        "templates/docker-compose.yml",
        "templates/.env.example",
        "systemd/remote-ops-resource-onboarding.service",
        "Dockerfile.app",
        "Dockerfile.gateway",
        "nginx/README.md",
        "nginx/remote-ops-p2-003-http.conf.template",
        "nginx/remote-ops-p2-003.conf.template",
    ]
)
_CONFIRM_MATERIALS_PROFILE = "flat-v2-deploy-confirm-v1"
_CONFIRM_FIXED_STATIC_MATERIALS = _LEGACY_FIXED_STATIC_MATERIALS + (
    "scripts/runtime_release/deploy_confirmation.py",
)
_ARTIFACT_MATERIALS_PROFILE = 'flat-v2-artifacts-v2'
_ARTIFACT_FIXED_STATIC_MATERIALS = _CONFIRM_FIXED_STATIC_MATERIALS + ('scripts/runtime_release/artifact_proof.py','artifact-revocations.json')
_OFF_WORKER_MATERIALS_PROFILE = 'flat-v2-off-worker-v1'
_OFF_WORKER_STATIC_MATERIALS = _ARTIFACT_FIXED_STATIC_MATERIALS + ('scripts/runtime_release/off_worker.py',)
_POWER_STATIC_MATERIALS = _OFF_WORKER_STATIC_MATERIALS + (
    "scripts/vm-power-service.py", "templates/vm-power-compose.yml", "systemd/remote-ops-vm-power@.service",
)
_ASSET_STATIC_MATERIALS = _POWER_STATIC_MATERIALS + ("scripts/runtime_release/asset_store.py",)
_STATIC_MATERIALS_PROFILE = 'flat-v2-sealed-v1'
_HTTPS_FILES = (
    "scripts/runtime_release/https_store.py", "scripts/runtime_release/https_ingress.py",
    "scripts/runtime_release/https_service.py", "systemd/remote-ops-https.service",
)
_FIXED_STATIC_MATERIALS = _ASSET_STATIC_MATERIALS + _HTTPS_FILES


def _expected_static_materials(record: Mapping[str, Any]) -> list[str]:
    """Two exact closures, never an arbitrary caller-supplied file list."""
    if "static_materials_profile" not in record:
        return sorted(_LEGACY_FIXED_STATIC_MATERIALS)
    if record['static_materials_profile']==_CONFIRM_MATERIALS_PROFILE:
        return sorted(_CONFIRM_FIXED_STATIC_MATERIALS)
    if record['static_materials_profile']==_ARTIFACT_MATERIALS_PROFILE:
        return sorted(_ARTIFACT_FIXED_STATIC_MATERIALS)
    if record['static_materials_profile'] == _OFF_WORKER_MATERIALS_PROFILE:
        return sorted(_OFF_WORKER_STATIC_MATERIALS)
    if record['static_materials_profile'] == 'flat-v2-vm-power-v1':
        return sorted(_POWER_STATIC_MATERIALS)
    if record['static_materials_profile'] == 'flat-v2-asset-store-v1':
        return sorted(_ASSET_STATIC_MATERIALS)
    if record["static_materials_profile"] in ('flat-v2-https-v1', _STATIC_MATERIALS_PROFILE):
        return sorted(_FIXED_STATIC_MATERIALS)
    _fail("VERSION_STATIC_MATERIALS_INVALID")
    raise AssertionError


def _fail(code: str) -> None:
    raise ReleaseError(code)


def _path(value: str | os.PathLike[str]) -> Path:
    return Path(value)


def _assert_source_chain(path: Path) -> None:
    current = path
    while current != current.parent:
        try:
            if stat.S_ISLNK(current.lstat().st_mode):
                _fail("MATERIAL_SOURCE_SYMLINK")
        except OSError:
            _fail("MATERIAL_SOURCE_MISSING")
        current = current.parent


def _ordinary(path: Path) -> bytes:
    _assert_source_chain(path)
    # NTFS updates ``st_ctime_ns`` on a first read for some files created by
    # the local test harness.  The shared core intentionally treats that as a
    # Linux identity change.  Keep the same no-symlink/nlink/size/mtime checks
    # for Windows-local preparation; the authoritative fsync and POSIX gate
    # remains the isolated Linux validation.
    if os.name == "nt":
        try:
            before = path.lstat()
            if (
                not stat.S_ISREG(before.st_mode)
                or stat.S_ISLNK(before.st_mode)
                or before.st_nlink != 1
            ):
                _fail("UNSAFE_FILE")
            fd = os.open(path, os.O_RDONLY)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    _fail("INPUT_CHANGED")
                payload = stream.read()
                after = os.fstat(stream.fileno())
            current = path.lstat()

            def identity(value):
                return (
                    value.st_dev,
                    value.st_ino,
                    value.st_size,
                    value.st_mtime_ns,
                    value.st_mode,
                )

            if identity(before) != identity(after) or identity(after) != identity(
                current
            ):
                _fail("INPUT_CHANGED")
            return payload
        except ReleaseError:
            raise
        except OSError:
            _fail("MATERIAL_SOURCE_READ_FAILED")
    try:
        return read_ordinary(path, expected_uid=None)
    except ReleaseError:
        raise
    except OSError:
        _fail("MATERIAL_SOURCE_READ_FAILED")
    raise AssertionError  # pragma: no cover


def _text_bytes(payload: bytes, *, code: str = "MATERIAL_CRLF") -> bytes:
    if b"\r" in payload:
        _fail(code)
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError:
        _fail("MATERIAL_ENCODING_INVALID")
    return payload


def _valid_relative(value: str) -> str:
    path = Path(value)
    if not value or path.is_absolute() or path.as_posix() != value:
        _fail("MATERIAL_PATH_INVALID")
    if any(part in {"", ".", ".."} for part in path.parts):
        _fail("MATERIAL_PATH_INVALID")
    return value


def _assert_safe_dir(path: Path, *, create: bool = False, mode: int = 0o755) -> None:
    if path.exists():
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _fail("MATERIAL_PATH_UNSAFE")
        return
    if not create:
        _fail("MATERIAL_PATH_MISSING")
    parent = path.parent
    if parent != path:
        _assert_safe_dir(parent, create=True, mode=mode)
    try:
        path.mkdir(mode=mode, exist_ok=False)
    except FileExistsError:
        _assert_safe_dir(path, create=False, mode=mode)
    except OSError:
        _fail("MATERIAL_STAGE_FAILED")


def _file_mode(source: Path, *, executable: bool | None = None) -> int:
    try:
        mode = stat.S_IMODE(source.lstat().st_mode)
    except OSError:
        _fail("MATERIAL_SOURCE_READ_FAILED")
    if os.name == "posix" and mode & 0o022:
        _fail("MATERIAL_SOURCE_PERMISSIONS")
    if executable is None:
        executable = bool(mode & stat.S_IXUSR)
    return 0o755 if executable else 0o644


def _write_file(path: Path, payload: bytes, mode: int) -> None:
    parent = path.parent
    _assert_safe_dir(parent, create=True, mode=0o755)
    if path.exists() or path.is_symlink():
        _fail("MATERIAL_STAGE_COLLISION")
    try:
        fd = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            mode,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), mode)
            else:  # pragma: no cover - Windows fallback
                path.chmod(mode)
            os.fsync(stream.fileno())
    except ReleaseError:
        raise
    except OSError:
        _fail("MATERIAL_STAGE_FAILED")


def _copy_file(
    source: Path,
    destination: Path,
    *,
    text: bool = False,
    executable: bool | None = None,
) -> None:
    payload = _ordinary(source)
    if text:
        _text_bytes(payload)
    _write_file(destination, payload, _file_mode(source, executable=executable))


def _parse_sha_line(payload: bytes, expected_name: str, code: str) -> str:
    _text_bytes(payload)
    lines = [line for line in payload.decode("utf-8").splitlines() if line]
    if len(lines) != 1:
        _fail(code)
    match = re.fullmatch(r"([0-9a-fA-F]{64})  ([^\r\n]+)", lines[0])
    if match is None or match.group(2) != expected_name:
        _fail(code)
    return match.group(1).lower()


def _read_json(path: Path) -> Any:
    raw = _ordinary(path)
    _text_bytes(raw)
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        _fail("MATERIAL_JSON_INVALID")


def _native_path(record: Mapping[str, Any], output: Path) -> Path:
    for key in ("output_directory", "output_dir", "root", "path"):
        value = record.get(key)
        if isinstance(value, (str, os.PathLike)):
            candidate = Path(value)
            if candidate.is_file() and candidate.name == "result.json":
                return candidate.parent
            return candidate
    return output


def _load_native(
    native_result: Mapping[str, Any] | str | os.PathLike[str],
) -> tuple[dict[str, Any], Path]:
    if isinstance(native_result, Mapping):
        record = dict(native_result)
        nested = record.get("result")
        if isinstance(nested, Mapping):
            record = {**dict(nested), **record}
        output = _native_path(record, Path.cwd())
    else:
        supplied = Path(native_result)
        if supplied.is_file() and supplied.name == "result.json":
            output = supplied.parent
        elif supplied.is_dir():
            output = supplied
        else:
            _fail("NATIVE_RESULT_MISSING")
        record = {}
        result_path = output / "result.json"
        if result_path.is_file():
            value = _read_json(result_path)
            if not isinstance(value, dict):
                _fail("NATIVE_RESULT_INVALID")
            record = value
    if not output.is_absolute():
        output = Path.cwd() / output
    _assert_source_chain(output)
    if not output.is_dir() or output.is_symlink():
        _fail("NATIVE_RESULT_MISSING")
    status = str(record.get("status", record.get("result", ""))).upper()
    phases = record.get("phase_results")
    # NativeCandidateBuilder writes a receipt journal rather than a separate
    # status field.  A complete phase graph is the producer's success result.
    if not status and isinstance(phases, Mapping):
        status = "COMPLETE"
    if not status:
        _fail("NATIVE_RESULT_INVALID")
    if status in _UNKNOWN_NATIVE_STATES:
        _fail("NATIVE_RESULT_UNKNOWN")
    if status and status not in _ACCEPTED_NATIVE_STATES:
        _fail("NATIVE_RESULT_FAILED")
    if isinstance(phases, Mapping):
        required = ("SOURCE", "JAR", "IMAGES", "EXPORT_VALIDATE")
        for phase in required:
            value = phases.get(phase)
            if not isinstance(value, Mapping):
                _fail("NATIVE_RESULT_INCOMPLETE")
            state = str(value.get("state", "")).upper()
            if state in _UNKNOWN_NATIVE_STATES:
                _fail("NATIVE_RESULT_UNKNOWN")
            if state not in _ACCEPTED_NATIVE_STATES:
                _fail("NATIVE_RESULT_INCOMPLETE")
        publish = phases.get("PUBLISH")
        if isinstance(publish, Mapping):
            publish_state = str(publish.get("state", "")).upper()
            if publish_state in _UNKNOWN_NATIVE_STATES:
                _fail("NATIVE_RESULT_UNKNOWN")
            if publish_state and publish_state not in _ACCEPTED_NATIVE_STATES:
                _fail("NATIVE_RESULT_INCOMPLETE")
    return record, output


def _native_image_tag(record: Mapping[str, Any]) -> str | None:
    explicit = record.get("image_tag", record.get("tag"))
    if isinstance(explicit, str) and explicit:
        return explicit
    artifacts = record.get("artifacts")
    if not isinstance(artifacts, list):
        return None
    tags: set[str] = set()
    for item in artifacts:
        if not isinstance(item, Mapping) or item.get("kind") not in {
            "image",
            "image-archive",
        }:
            continue
        image = item.get("image")
        if isinstance(image, str) and image.startswith("remote-ops/api:"):
            tags.add(image.split(":", 1)[1])
    return tags.pop() if len(tags) == 1 else None


def _native_jar_receipt(record: Mapping[str, Any]) -> Mapping[str, Any]:
    if record.get('t2_manifest') is not None:
        exported=record.get('phase_results',{}).get('EXPORT_VALIDATE',{}).get('jar')
        if isinstance(exported,Mapping):return exported
    direct = record.get("jar")
    if isinstance(direct, Mapping):
        return direct
    artifacts = record.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if isinstance(item, Mapping) and item.get("kind") in {"jar", "jar-export"}:
                return item
    return {}


def _native_source_receipt(record: Mapping[str, Any]) -> Mapping[str, Any]:
    phases = record.get("phase_results")
    if isinstance(phases, Mapping) and isinstance(phases.get("SOURCE"), Mapping):
        source = phases["SOURCE"].get("source")
        if isinstance(source, Mapping):
            return source
    source = record.get("source")
    return source if isinstance(source, Mapping) else {}


def _validate_native_jar_sidecar(record, validation, raw, output, jar_path, jar_hash, expected_source, rows):
    if record.get('t2_manifest') is not None:
        from . import artifact_proof as proof
        try:
            doc=proof.decode(_ordinary(output/proof.PROOF_FILE));entries=proof.validate_document(doc,expected_source,rows,
                root=output,jar_path=jar_path,revoked=proof.revocations(_ordinary(output/proof.REVOCATIONS_FILE)))
            proof.validate_native_binding(doc,record)
            proof.validate_sidecar(validation,expected_source,entries['guacamole-extension-jar']['artifact_source_commit'],jar_hash,input_identity=record['input_digest'])
            entry=entries['guacamole-extension-jar'];proof.require(validation['build_status']==entry['build_status'])
            if entry['reused_from_package'] is not None:proof.require(validation['origin_validation_sha256']==entry['reused_from_package']['validation_sha256'])
            exported=record['phase_results']['EXPORT_VALIDATE']
            proof.require(exported['jar']=={'path':jar_path.relative_to(output).as_posix(),'sha256':jar_hash,'validation':validation})
            proof.require(exported['manifest']==rows and record['status']=='COMPLETE' and record['cleanup_state']=='COMPLETE'
                and record['input_digest']==proof.digest(canonical_bytes(record['input_snapshot'])))
            for relative,digest in exported['public_file_hashes'].items():proof.require(sha256(_ordinary(output/relative))==digest)
        except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('NATIVE_T2_JAR_INVALID')
        return
    """Consume NativeCandidateBuilder schema1, bound to its completed graph."""
    def require(value):
        if not value:
            _fail("NATIVE_JAR_VALIDATION_INVALID")

    require(isinstance(validation, dict) and set(validation) == {
        "schema_version", "source_commit", "sha256", "source_receipt"})
    require(type(validation["schema_version"]) is int and validation["schema_version"] == 1)
    require(validation["source_commit"] == expected_source and validation["sha256"] == jar_hash)
    receipt = validation["source_receipt"]
    fields = {"image", "image_id", "path", "sha256", "reports", "surefire_tests",
              "surefire_skipped", "source_path", "validation_path", "jar_sha256_path"}
    require(isinstance(receipt, dict) and set(receipt) == fields)
    require(isinstance(receipt["image"], str) and bool(receipt["image"])
            and isinstance(receipt["image_id"], str) and _IMAGE_ID.fullmatch(receipt["image_id"]))
    for name in ("reports", "surefire_tests", "surefire_skipped"):
        require(type(receipt[name]) is int and receipt[name] >= 0)
    require(receipt["reports"] > 0 and receipt["surefire_tests"] > 0
            and receipt["surefire_skipped"] <= receipt["surefire_tests"])
    relative = jar_path.relative_to(output).as_posix()
    require(receipt["path"] == relative and receipt["sha256"] == jar_hash
            and receipt["validation_path"] == "jar/validation.json"
            and receipt["jar_sha256_path"] == "jar/JAR.sha256")
    source_path = receipt["source_path"]
    require(isinstance(source_path, str) and bool(source_path) and "\\" not in source_path
            and not Path(source_path).is_absolute() and Path(source_path).as_posix() == source_path
            and not any(part in {".", ".."} for part in source_path.split("/")))
    require({"schema_version", "source_commit", "status", "cleanup_state", "publication_state",
             "output_published", "primary_failure", "input_snapshot", "input_digest", "run_id",
             "phase_results", "artifacts"} <= set(record))
    require(record["source_commit"] == expected_source
            and type(record.get("schema_version")) is int and record["schema_version"] == 1
            and record.get("status") == "COMPLETE" and record.get("cleanup_state") == "COMPLETE"
            and record.get("publication_state") == "published" and record.get("output_published") is True
            and record.get("primary_failure") is None)
    run = record.get("run_id")
    require(isinstance(run, str) and re.fullmatch(r"[0-9a-f]{32}", run))
    snapshot = record.get("input_snapshot")
    require(isinstance(snapshot, dict) and snapshot.get("source_commit") == expected_source
            and sha256(canonical_bytes(snapshot)) == record.get("input_digest"))
    phases = record.get("phase_results")
    require(isinstance(phases, dict))
    for name in ("SOURCE", "JAR", "IMAGES", "EXPORT_VALIDATE", "PUBLISH"):
        require(isinstance(phases.get(name), dict) and phases[name].get("state") == "COMPLETE")
    require(phases["PUBLISH"].get("output") == str(output))
    original = phases["JAR"].get("artifact")
    require(isinstance(original, dict))
    for name in ("image", "image_id", "sha256", "reports", "surefire_tests", "surefire_skipped"):
        require(type(original.get(name)) is type(receipt[name]) and original[name] == receipt[name])
    require(isinstance(original.get("path"), str)
            and original["path"].replace("\\", "/").endswith("/" + source_path))
    require(any(part.endswith(".native-run-" + run)
                for part in original["path"].replace("\\", "/").split("/")))
    exported = phases["EXPORT_VALIDATE"]
    expected_export = {"path": relative, "sha256": jar_hash, "validation": validation}
    require(exported.get("jar") == expected_export and exported.get("manifest") == rows)
    hashes = exported.get("public_file_hashes")
    require(isinstance(hashes, dict))
    for name in ("MANIFEST.json", "MANIFEST.sha256", "ARCHIVES.sha256", "SOURCE-COMMIT.txt",
                 relative, "jar/JAR.sha256", "jar/validation.json"):
        payload = raw if name == "jar/validation.json" else _ordinary(output / name)
        require(hashes.get(name) == sha256(payload))
    artifacts = record.get("artifacts")
    require(isinstance(artifacts, list))
    published = [item for item in artifacts if isinstance(item, dict) and item.get("kind") == "jar"]
    export_rows = [item for item in artifacts if isinstance(item, dict) and item.get("kind") == "jar-export"]
    require(len(published) == 1 and len(export_rows) == 1)
    require(published[0].get("published") is True
            and {key: value for key, value in published[0].items() if key not in {"kind", "published"}} == receipt)
    require({key: value for key, value in export_rows[0].items() if key != "kind"} == expected_export)


def _guacd_manifest_row(
    rows: list[dict[str, Any]],
    tag: str,
    error_code: str,
) -> dict[str, Any] | None:
    stock = {
        *(f"remote-ops/{name}:{tag}" for name in _IMAGE_SUFFIXES),
        *_OFFICIAL_IMAGES,
    }
    patched_name = f"remote-ops/guacd:{tag}"
    images = {str(row.get("image", "")) for row in rows}
    if images == stock and all("patch_sha256" not in row for row in rows):
        return None
    if images != (stock - {STOCK_GUACD_IMAGE}) | {patched_name}:
        _fail(error_code)
    if any("patch_sha256" in row for row in rows if row.get("image") != patched_name):
        _fail(error_code)
    patched = next(row for row in rows if row.get("image") == patched_name)
    if (
        patched.get("build_mode") != "guacd-patched"
        or patched.get("repo_digest") != ""
        or patched.get("baseline_reference") != STOCK_GUACD_IMAGE
        or patched.get("baseline_original_revision") != GUACD_UPSTREAM
        or not _IMAGE_ID.fullmatch(str(patched.get("image_id", "")))
        or not _IMAGE_ID.fullmatch(str(patched.get("baseline_image_id", "")))
        or patched.get("image_id") == patched.get("baseline_image_id")
        or not _HEX64.fullmatch(str(patched.get("patch_sha256", "")))
    ):
        _fail(error_code)
    return patched


def _verify_guacd_native_binding(record: Mapping[str, Any], row: Mapping[str, Any]) -> None:
    snapshot = record.get("input_snapshot", {})
    columns = (
        "image_id", "platform", "build_mode", "baseline_image_id",
        "baseline_original_revision", "baseline_reference", "patch_sha256",
    )
    try:
        receipt = snapshot["official_images"][row["image"]]
        inspect = receipt["inspect"]
        labels = inspect["Config"]["Labels"]
        matches = (
            snapshot["patched_guacd_image_id"] == row["image_id"]
            and all(receipt.get(column) == row[column] for column in columns)
            and inspect["Id"] == row["image_id"]
            and inspect["Architecture"] == "amd64"
            and inspect["Os"] == "linux"
            and row["image"] in inspect["RepoTags"]
            and labels["org.opencontainers.image.revision"] == GUACD_UPSTREAM
            and labels["org.remoteops.guacd.shared-drive.patch-sha256"] == row["patch_sha256"]
            and labels["org.remoteops.guacd.base-image-id"] == row["baseline_image_id"]
        )
    except (TypeError, KeyError, AttributeError):
        matches = False
    if not matches:
        _fail("NATIVE_GUACD_INPUT_MISMATCH")


def _verify_guacd_patch_source(
    source_root: Path, source_context: Path, source_commit: str, patch_sha256: str
) -> None:
    if (source_root / ".git").exists():
        try:
            checked = subprocess.run(
                ["git", "-C", str(source_root), "show", f"{source_commit}:{GUACD_PATCH}"],
                capture_output=True, timeout=30, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            _fail("GUACD_PATCH_SOURCE_MISMATCH")
        if checked.returncode != 0:
            _fail("GUACD_PATCH_SOURCE_MISMATCH")
        patch = checked.stdout
    else:
        patch = _ordinary(source_context / GUACD_PATCH)
    if not patch or sha256(patch) != patch_sha256:
        _fail("GUACD_PATCH_SOURCE_MISMATCH")


def _validate_native(
    record: Mapping[str, Any], output: Path, expected_source: str
) -> dict[str, Any]:
    if not _SHA.fullmatch(expected_source):
        _fail("SOURCE_COMMIT_INVALID")
    record_source = record.get("source_commit")
    if record_source is not None and record_source != expected_source:
        _fail("NATIVE_RESULT_SOURCE_MISMATCH")
    source_receipt = _native_source_receipt(record)
    source_digest = source_receipt.get("source_digest")
    archive_digest = source_receipt.get("archive_digest")
    if (
        not isinstance(source_digest, str)
        or not _HEX64.fullmatch(source_digest)
        or not isinstance(archive_digest, str)
        or not _HEX64.fullmatch(archive_digest)
    ):
        _fail("NATIVE_SOURCE_RECEIPT_MISSING")
    source_file = output / "SOURCE-COMMIT.txt"
    if (
        not source_file.is_file()
        or _ordinary(source_file).decode("ascii", "strict").strip() != expected_source
    ):
        _fail("NATIVE_SOURCE_MISMATCH")
    tag = _native_image_tag(record)
    if not isinstance(tag, str) or not _TAG.fullmatch(tag):
        _fail("NATIVE_TAG_INVALID")
    artifacts = record.get("artifacts")
    if isinstance(artifacts, list):
        artifact_tags = {
            item["image"].split(":", 1)[1]
            for item in artifacts
            if isinstance(item, Mapping)
            and item.get("kind") in {"image", "image-archive"}
            and isinstance(item.get("image"), str)
            and item["image"].startswith("remote-ops/")
            and ":" in item["image"]
        }
        if artifact_tags and artifact_tags != {tag}:
            _fail("NATIVE_RESULT_TAG_MISMATCH")
    run_id = record.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        _fail("NATIVE_RUN_ID_MISSING")
    input_digest = record.get("input_digest")
    if not isinstance(input_digest, str) or not _HEX64.fullmatch(input_digest):
        _fail("NATIVE_INPUT_DIGEST_INVALID")
    for alias, canonical, code in (
        ("native_run_id", run_id, "NATIVE_RUN_ID_MISMATCH"),
        ("native_input_digest", input_digest, "NATIVE_INPUT_DIGEST_MISMATCH"),
        ("input_snapshot_digest", input_digest, "NATIVE_INPUT_DIGEST_MISMATCH"),
    ):
        if alias in record and (type(record[alias]) is not str or record[alias] != canonical):
            _fail(code)
    allowed_root_entries = {
        "MANIFEST.json",
        "MANIFEST.sha256",
        "ARCHIVES.sha256",
        "SOURCE-COMMIT.txt",
        "result.json",
    }
    t2_entries=None;t2_doc=None;t2_revocation_raw=None
    if 't2_manifest' in record:
        from . import artifact_proof as proof
        try:
            summary=record['t2_manifest'];proof.exact(summary,{'path','sha256'});proof.require(summary['path']==proof.PROOF_FILE)
            raw=proof.read_file(output/proof.PROOF_FILE);proof.require(proof.digest(raw)==summary['sha256'])
            hashes=record['phase_results']['EXPORT_VALIDATE']['public_file_hashes'];proof.require(hashes[proof.PROOF_FILE]==summary['sha256'])
            t2_doc=proof.decode(raw);t2_revocation_raw=proof.read_file(output/proof.REVOCATIONS_FILE)
            proof.require(proof.digest(t2_revocation_raw)==hashes[proof.REVOCATIONS_FILE])
            proof.require(record['input_snapshot']['reuse']['mode'] in {'shadow','auto'})
            allowed_root_entries.update({proof.PROOF_FILE,proof.REVOCATIONS_FILE})
        except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('NATIVE_T2_PROOF_INVALID')
    elif (output/'ARTIFACT-MANIFEST-V2.json').exists() or (output/'artifact-revocations.json').exists() or record.get('input_snapshot',{}).get('reuse') is not None:_fail('NATIVE_T2_UNDECLARED')
    for entry in output.iterdir():
        if (
            entry.is_symlink()
            or (
                entry.is_file()
                and entry.name not in allowed_root_entries
                and entry.suffix != ".tar"
            )
            or (entry.is_dir() and entry.name != "jar")
        ):
            _fail("NATIVE_EXTRA_FILE")
    manifest_path = output / "MANIFEST.json"
    manifest_raw = _ordinary(manifest_path) if manifest_path.is_file() else b""
    _text_bytes(manifest_raw)
    try:
        rows = json.loads(manifest_raw)
    except (TypeError, ValueError):
        _fail("NATIVE_MANIFEST_INVALID")
    if (
        not isinstance(rows, list)
        or len(rows) != 8
        or any(not isinstance(row, dict) for row in rows)
    ):
        _fail("NATIVE_MANIFEST_INVALID")
    patched_guacd = _guacd_manifest_row(rows, tag, "NATIVE_MANIFEST_INVALID")
    if patched_guacd is not None:
        if t2_doc is not None or record.get("validation_profile", "native") != "native":
            _fail("NATIVE_GUACD_PROFILE_UNSUPPORTED")
        _verify_guacd_native_binding(record, patched_guacd)
    if t2_doc is not None:
        try:t2_entries=proof.validate_document(t2_doc,expected_source,rows,root=output,revoked=proof.revocations(t2_revocation_raw))
        except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('NATIVE_T2_PROOF_INVALID')
    archives: set[str] = set()
    for row in rows:
        row_source = str(row.get("source_commit", ""))
        if row_source != expected_source or row.get("platform") != "linux/amd64":
            _fail("NATIVE_SOURCE_MISMATCH")
        image_id = str(row.get("image_id", ""))
        if not _IMAGE_ID.fullmatch(image_id):
            _fail("NATIVE_IMAGE_ID_INVALID")
        archive_name = str(row.get("archive", ""))
        if (
            not archive_name
            or Path(archive_name).name != archive_name
            or not archive_name.endswith(".tar")
        ):
            _fail("NATIVE_ARCHIVE_INVALID")
        if archive_name in archives:
            _fail("NATIVE_ARCHIVE_INVALID")
        archives.add(archive_name)
        archive_path = output / archive_name
        if not archive_path.is_file() or archive_path.is_symlink():
            _fail("NATIVE_ARCHIVE_MISSING")
        expected_hash = str(row.get("sha256", "")).lower()
        if (
            not _HEX64.fullmatch(expected_hash)
            or sha256(_ordinary(archive_path)) != expected_hash
        ):
            _fail("NATIVE_ARCHIVE_HASH_MISMATCH")
    actual_archives = {
        entry.name
        for entry in output.iterdir()
        if entry.is_file() and entry.suffix == ".tar"
    }
    if actual_archives != archives:
        _fail("NATIVE_EXTRA_FILE")
    if _parse_sha_line(
        _ordinary(output / "MANIFEST.sha256"),
        "MANIFEST.json",
        "NATIVE_MANIFEST_HASH_INVALID",
    ) != sha256(manifest_raw):
        _fail("NATIVE_MANIFEST_HASH_MISMATCH")
    archive_lines = (
        _text_bytes(_ordinary(output / "ARCHIVES.sha256")).decode("utf-8").splitlines()
    )
    expected_archive_lines = [f"{row['sha256']}  {row['archive']}" for row in rows]
    if archive_lines != expected_archive_lines:
        _fail("NATIVE_ARCHIVE_HASH_INVALID")

    jar_record = _native_jar_receipt(record)
    jar_value = jar_record.get("path") if isinstance(jar_record, Mapping) else None
    jar_path = (
        Path(jar_value)
        if isinstance(jar_value, (str, os.PathLike))
        else output / "jar" / "remote-ops-guacamole-extension-0.1.0.jar"
    )
    if not jar_path.is_absolute():
        jar_path = output / jar_path
    if not jar_path.is_file() or jar_path.is_symlink():
        _fail("NATIVE_JAR_MISSING")
    jar_root = jar_path.parent
    for entry in jar_root.iterdir():
        if (
            entry.is_symlink()
            or (
                entry.is_file()
                and entry.name not in {jar_path.name, "JAR.sha256", "validation.json"}
            )
            or entry.is_dir()
        ):
            _fail("NATIVE_EXTRA_FILE")
    jar_raw = _ordinary(jar_path)
    jar_hash = sha256(jar_raw)
    if isinstance(jar_record, Mapping):
        if jar_record.get("source_commit") not in {None, expected_source}:
            _fail("NATIVE_RESULT_JAR_MISMATCH")
        if jar_record.get("sha256") not in {None, jar_hash}:
            _fail("NATIVE_RESULT_JAR_MISMATCH")
    for key in ("jar_sha256", "extension_jar_sha256"):
        if record.get(key) not in {None, jar_hash}:
            _fail("NATIVE_RESULT_JAR_MISMATCH")
    sidecar = jar_path.parent / "JAR.sha256"
    if (
        _parse_sha_line(_ordinary(sidecar), jar_path.name, "NATIVE_JAR_HASH_INVALID")
        != jar_hash
    ):
        _fail("NATIVE_JAR_HASH_MISMATCH")
    try:
        with zipfile.ZipFile(jar_path) as archive:
            names = archive.namelist()
            manifest_names = [
                name for name in names if name.lower() == "meta-inf/manifest.mf"
            ]
            if len(manifest_names) != 1:
                _fail("NATIVE_JAR_INVALID")
            jar_manifest = archive.read(manifest_names[0]).decode("utf-8")
            if re.findall(
                r"(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$", jar_manifest
            ) != [t2_entries['guacamole-extension-jar']['artifact_source_commit'] if t2_entries else expected_source]:
                _fail("NATIVE_JAR_SOURCE_MISMATCH")
    except ReleaseError:
        raise
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError):
        _fail("NATIVE_JAR_INVALID")
    validation_path = jar_path.parent / "validation.json"
    if not validation_path.is_file():
        _fail("NATIVE_JAR_VALIDATION_INVALID")
    validation_raw = _ordinary(validation_path)
    validation = _read_json(validation_path)
    _validate_native_jar_sidecar(record, validation, validation_raw, output, jar_path,
                                jar_hash, expected_source, rows)
    return {
        "run_id": run_id,
        "input_digest": input_digest,
        "tag": tag,
        "source_commit": expected_source,
        "manifest_sha256": sha256(manifest_raw),
        "manifest_rows": rows,
        "patched_guacd": patched_guacd,
        "archives": tuple(sorted(archives)),
        "jar_path": jar_path,
        "jar_sha256": jar_hash,
        "validation_path": validation_path if validation_path.is_file() else None,
        "source_digest": source_digest,
        "archive_digest": archive_digest,
        "source_receipt": dict(source_receipt),
        't2_document':t2_doc,'t2_revocation_raw':t2_revocation_raw,
    }


def _static_sources(
    source_root: Path | None, supplied: Mapping[str, Any] | None
) -> dict[str, tuple[Path | None, bytes | None, bool]]:
    result: dict[str, tuple[Path | None, bytes | None, bool]] = {}
    if supplied is not None:
        if not isinstance(supplied, Mapping):
            _fail("STATIC_SET_INVALID")
        for target, source in supplied.items():
            target = _valid_relative(str(target))
            if target in _STATIC_RESERVED or target in {"MANIFEST-SHA256.txt"}:
                _fail("STATIC_SET_INVALID")
            if not (
                target.startswith("scripts/")
                or target.startswith("templates/")
                or target.startswith("nginx/")
                or target in {"Dockerfile.app", "Dockerfile.gateway"}
            ):
                _fail("STATIC_SET_EXTRA")
            if isinstance(source, (bytes, bytearray)):
                result[target] = (
                    None,
                    bytes(source),
                    target.endswith((".sh", ".py", ".ps1", ".psm1")),
                )
            else:
                result[target] = (
                    Path(source),
                    None,
                    target.endswith((".sh", ".py", ".ps1", ".psm1")),
                )
        return result
    if source_root is None:
        _fail("STATIC_SOURCE_ROOT_MISSING")
    result['artifact-revocations.json']=(source_root/'tools/artifact-revocations.json',None,False)
    deploy = source_root / "deploy" / "p2-003"
    if not deploy.is_dir():
        _fail("STATIC_SOURCE_ROOT_MISSING")
    scripts = deploy / "scripts"
    if not scripts.is_dir():
        _fail("STATIC_SOURCE_MISSING")
    for relative in _DEPLOY_SCRIPT_FILES:
        path = source_root / relative
        if not path.is_file() or path.is_symlink():
            _fail("STATIC_SOURCE_MISSING")
        script_relative = Path(relative).relative_to("deploy/p2-003/scripts")
        result[(Path("scripts") / script_relative).as_posix()] = (
            path,
            None,
            path.suffix in {".sh", ".py"} or path.name == "remoteops",
        )
    for relative in _RUNTIME_RELEASE_FILES:
        path = source_root / relative
        if not path.is_file() or path.is_symlink():
            _fail("STATIC_SOURCE_MISSING")
        result[(Path("scripts/runtime_release") / Path(relative).name).as_posix()] = (
            path,
            None,
            True,
        )
    for relative in _DEPLOY_STATIC_FILES:
        path = source_root / relative
        if not path.is_file() or path.is_symlink():
            _fail("STATIC_SOURCE_MISSING")
        relative_path = Path(relative)
        if relative_path.parts[-2:] == ("p2-003", "docker-compose.yml"):
            target = Path("templates/docker-compose.yml")
        elif relative == "deploy/vm-power/docker-compose.yml":
            target = Path("templates/vm-power-compose.yml")
        elif relative_path.parts[-2:] == ("p2-003", ".env.example"):
            target = Path("templates/.env.example")
        elif relative_path.name in {"Dockerfile.app", "Dockerfile.gateway"}:
            target = Path(relative_path.name)
        elif relative_path.parent.name == "systemd":
            target = Path("systemd") / relative_path.name
        else:
            target = Path("nginx") / relative_path.relative_to("deploy/p2-003/nginx")
        result[target.as_posix()] = (path, None, False)
    if not result:
        _fail("STATIC_SOURCE_MISSING")
    return result


def _derive_db_schema_contract(source_root: Path) -> list[dict[str, Any]]:
    """Derive migration heads from the fixed source tree.

    The release caller may not hand-write or silently replace this identity.
    Both application and Gateway migration directories are part of the V2
    source contract; their heads are computed from revision/down-revision
    edges in the fixed commit.
    """
    contract: list[dict[str, Any]] = []
    for service, relative in (
        ("backend", "backend/alembic/versions"),
        ("gateway", "gateway/alembic/versions"),
    ):
        directory = source_root / relative
        if not directory.is_dir() or directory.is_symlink():
            _fail("DB_SCHEMA_CONTRACT_MISSING")
        revisions: set[str] = set()
        graph: dict[str, str | None] = {}
        predecessors: set[str] = set()
        for path in sorted(directory.glob("*.py")):
            text = _ordinary(path).decode("utf-8")
            revision_match = re.search(
                r"(?m)^revision(?:\s*:\s*[^=]+)?\s*=\s*['\"]([^'\"]+)['\"]", text
            )
            if revision_match is None:
                continue
            revision = revision_match.group(1)
            if revision in revisions:
                _fail('DB_SCHEMA_CONTRACT_INVALID')
            revisions.add(revision)
            down_match = re.search(
                r"(?m)^down_revision(?:\s*:\s*[^=]+)?\s*=\s*(['\"])([^'\"]+)\1", text
            )
            if down_match is not None:
                predecessors.add(down_match.group(2))
            graph[revision] = down_match.group(2) if down_match is not None else None
        heads = sorted(revisions - predecessors)
        if not heads:
            _fail("DB_SCHEMA_CONTRACT_INVALID")
        contract.append(
            {"service": service, "migration_path": relative, "heads": heads,
             "revisions": dict(sorted(graph.items()))}
        )
    return contract


def _source_consumed_paths(source_root: Path) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    for relative in _FIXED_SOURCE_FILES:
        path = source_root / relative
        if not path.is_file() or path.is_symlink():
            _fail("SOURCE_MANIFEST_INPUT_MISSING")
        entries.append((relative, path))
    for directory, prefix in (
        (source_root / "backend" / "alembic" / "versions", "backend/alembic/versions"),
        (source_root / "gateway" / "alembic" / "versions", "gateway/alembic/versions"),
    ):
        if not directory.is_dir() or directory.is_symlink():
            _fail("SOURCE_MANIFEST_INPUT_MISSING")
        for path in sorted(directory.rglob("*")):
            if (
                path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix != ".pyc"
            ):
                entries.append(
                    ((Path(prefix) / path.relative_to(directory)).as_posix(), path)
                )
    return entries


def _source_manifest_rows(source_root: Path) -> dict[str, str]:
    return {
        relative: sha256(_ordinary(path))
        for relative, path in _source_consumed_paths(source_root)
    }


def _safe_archive_relative(value: str) -> str:
    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith("/"):
        _fail("SOURCE_ARCHIVE_UNSAFE")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        _fail("SOURCE_ARCHIVE_UNSAFE")
    return "/".join(parts)


def _archive_modes_and_files(archive: Path) -> tuple[dict[str, int], tuple[str, ...]]:
    modes: dict[str, int] = {}
    kinds: dict[str, str] = {}
    try:
        with tarfile.open(archive, "r:") as stream:
            for member in stream.getmembers():
                relative = _safe_archive_relative(member.name.rstrip("/"))
                if not relative:
                    continue
                if relative in kinds:
                    _fail("SOURCE_ARCHIVE_DUPLICATE")
                parts = relative.split("/")
                if any(
                    "/".join(parts[:index]) in kinds
                    and kinds["/".join(parts[:index])] != "dir"
                    for index in range(1, len(parts))
                ):
                    _fail("SOURCE_ARCHIVE_UNSAFE")
                if member.isdir():
                    if any(existing.startswith(relative + "/") for existing in kinds):
                        _fail("SOURCE_ARCHIVE_UNSAFE")
                    kinds[relative] = "dir"
                    continue
                if (
                    not member.isfile()
                    or member.issym()
                    or member.islnk()
                    or member.isdev()
                    or member.isfifo()
                ):
                    _fail("SOURCE_ARCHIVE_UNSAFE")
                if any(existing.startswith(relative + "/") for existing in kinds):
                    _fail("SOURCE_ARCHIVE_UNSAFE")
                kinds[relative] = "file"
                modes[relative] = 0o755 if member.mode & 0o111 else 0o644
    except (OSError, tarfile.TarError):
        _fail("SOURCE_ARCHIVE_INVALID")
    if not modes:
        _fail("SOURCE_ARCHIVE_EMPTY")
    return modes, tuple(sorted(modes))


def _source_tree_digest(
    source_root: Path, tracked_files: tuple[str, ...], modes: Mapping[str, int]
) -> str:
    digest = hashlib.sha256()
    digest.update(b"native-source-metadata-v1:directory=0755;owner=0:0;file=git-exec\n")
    for relative in sorted(tracked_files):
        path = source_root.joinpath(*relative.split("/"))
        if not path.is_file() or path.is_symlink():
            _fail("SOURCE_TREE_INVALID")
        mode = modes.get(relative)
        if mode not in {0o644, 0o755}:
            _fail("SOURCE_TREE_MODE_INVALID")
        if os.name == "posix" and stat.S_IMODE(path.lstat().st_mode) != mode:
            _fail("SOURCE_TREE_MODE_INVALID")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(f"{mode:04o}".encode("ascii"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(sha256(_ordinary(path))))
        digest.update(b"\n")
    return digest.hexdigest()


def _resolve_source_context(source_root: Path, receipt: Mapping[str, Any]) -> Path:
    root = source_root
    context = receipt.get("context")
    if isinstance(context, (str, os.PathLike)):
        candidate = Path(context)
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_symlink() or not candidate.is_dir():
            _fail("SOURCE_CONTEXT_MISMATCH")
        try:
            candidate_resolved = candidate.resolve(strict=True)
            root_resolved = root.resolve(strict=True)
        except OSError:
            _fail("SOURCE_CONTEXT_MISMATCH")
        allowed = {root_resolved}
        nested = root / "context"
        if nested.is_dir() and not nested.is_symlink():
            try:
                allowed.add(nested.resolve(strict=True))
            except OSError:
                _fail("SOURCE_CONTEXT_MISMATCH")
        if candidate_resolved not in allowed:
            _fail("SOURCE_CONTEXT_MISMATCH")
        return candidate
    nested = root / "context"
    if nested.is_dir() and not nested.is_symlink():
        return nested
    return root


def _verify_archive_source(
    source_root: Path,
    receipt: Mapping[str, Any],
    source_digest: str,
    archive_digest: str,
) -> None:
    archive_value = receipt.get("archive")
    archive = (
        Path(archive_value)
        if isinstance(archive_value, (str, os.PathLike))
        else source_root.parent / "source.tar"
    )
    if not archive.is_file():
        fallback = source_root.parent / "source.tar"
        archive = fallback if fallback.is_file() else archive
    if not archive.is_file() or sha256(_ordinary(archive)) != archive_digest:
        _fail("SOURCE_ARCHIVE_RECEIPT_MISMATCH")
    modes, tracked = _archive_modes_and_files(archive)
    receipt_files = receipt.get("tracked_files")
    if isinstance(receipt_files, list) and receipt_files:
        if tuple(sorted(receipt_files)) != tracked:
            _fail("SOURCE_TREE_RECEIPT_MISMATCH")
        tracked = tuple(sorted(receipt_files))
    context = _resolve_source_context(source_root, receipt)
    if _source_tree_digest(context, tracked, modes) != source_digest:
        _fail("SOURCE_TREE_RECEIPT_MISMATCH")


def _verify_git_worktree_consumed_bytes(
    source_root: Path, archive_context: Path, tracked_files: tuple[str, ...]
) -> None:
    archived = set(tracked_files)
    for relative, actual in _source_consumed_paths(source_root):
        if relative not in archived:
            _fail("SOURCE_TREE_RECEIPT_MISMATCH")
        frozen = archive_context.joinpath(*relative.split("/"))
        if (
            not frozen.is_file()
            or frozen.is_symlink()
            or sha256(_ordinary(actual)) != sha256(_ordinary(frozen))
        ):
            _fail("SOURCE_TREE_RECEIPT_MISMATCH")


def _verify_git_archive(
    source_root: Path, source_commit: str, source_digest: str, archive_digest: str
) -> None:
    with tempfile.TemporaryDirectory(prefix="remote-ops-source-verify-") as name:
        archive = Path(name) / "source.tar"
        try:
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(source_root),
                    "archive",
                    "--format=tar",
                    f"--output={archive}",
                    source_commit,
                ],
                check=False,
                capture_output=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError):
            _fail("SOURCE_ARCHIVE_BINDING_UNAVAILABLE")
        if (
            result.returncode != 0
            or not archive.is_file()
            or sha256(_ordinary(archive)) != archive_digest
        ):
            _fail("SOURCE_ARCHIVE_RECEIPT_MISMATCH")
        modes, tracked = _archive_modes_and_files(archive)
        context = Path(name) / "context"
        context.mkdir(mode=0o755)
        try:
            with tarfile.open(archive, "r:") as stream:
                for member in stream.getmembers():
                    relative = member.name.rstrip("/")
                    if not relative or member.isdir():
                        if relative:
                            context.joinpath(*relative.split("/")).mkdir(
                                mode=0o755, parents=True, exist_ok=True
                            )
                        continue
                    target = context.joinpath(*relative.split("/"))
                    target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                    source = stream.extractfile(member)
                    if source is None:
                        _fail("SOURCE_ARCHIVE_INVALID")
                    target.write_bytes(source.read())
                    target.chmod(modes[relative])
        except (OSError, tarfile.TarError):
            _fail("SOURCE_ARCHIVE_INVALID")
        if _source_tree_digest(context, tracked, modes) != source_digest:
            _fail("SOURCE_TREE_RECEIPT_MISMATCH")
        _verify_git_worktree_consumed_bytes(source_root, context, tracked)


def _verify_source_binding(
    source_root: Path,
    source_commit: str,
    source_digest: str,
    archive_digest: str,
    source_receipt: Mapping[str, Any],
) -> str:
    """Bind source bytes to a clean Git HEAD or a frozen source marker."""
    if (source_root / ".git").exists():
        try:
            head = subprocess.run(
                ["git", "-C", str(source_root), "rev-parse", "HEAD"],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            status = subprocess.run(
                [
                    "git",
                    "-C",
                    str(source_root),
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            _fail("SOURCE_ROOT_BINDING_UNAVAILABLE")
        if head.returncode != 0 or head.stdout.strip().lower() != source_commit:
            _fail("SOURCE_ROOT_COMMIT_MISMATCH")
        if status.returncode != 0:
            _fail("SOURCE_ROOT_BINDING_UNAVAILABLE")
        if status.stdout.strip():
            _fail("SOURCE_ROOT_DIRTY")
        _verify_git_archive(source_root, source_commit, source_digest, archive_digest)
        return sha256(canonical_bytes(_source_manifest_rows(source_root)))
    context = _resolve_source_context(source_root, source_receipt)
    metadata_root = source_root
    marker = metadata_root / "SOURCE-COMMIT.txt"
    if not marker.is_file() and context != source_root:
        metadata_root = context
        marker = metadata_root / "SOURCE-COMMIT.txt"
    if (
        not marker.is_file()
        or _text_bytes(_ordinary(marker), code="SOURCE_ROOT_MARKER_CRLF")
        .decode("ascii", "strict")
        .strip()
        != source_commit
    ):
        _fail("SOURCE_ROOT_BINDING_MISSING")
    manifest = metadata_root / "SOURCE-MANIFEST-SHA256.txt"
    if not manifest.is_file():
        _fail("SOURCE_MANIFEST_MISSING")
    _verify_archive_source(source_root, source_receipt, source_digest, archive_digest)
    declared: dict[str, str] = {}
    for line in (
        _text_bytes(_ordinary(manifest), code="SOURCE_MANIFEST_CRLF")
        .decode("ascii")
        .splitlines()
    ):
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
        if match is None or match.group(2) in declared:
            _fail("SOURCE_MANIFEST_INVALID")
        declared[match.group(2)] = match.group(1)
    expected = _source_manifest_rows(context)
    if declared != expected:
        _fail("SOURCE_MANIFEST_SET_MISMATCH")
    manifest_digest = sha256(canonical_bytes(expected))
    return manifest_digest


def _material_bytes(
    value: str | bytes | os.PathLike[str], *, code: str = "MATERIAL_CRLF"
) -> bytes:
    if isinstance(value, bytes):
        payload = value
    elif isinstance(value, str):
        payload = value.encode("utf-8")
    else:
        payload = _ordinary(Path(value))
    return _text_bytes(payload, code=code)


def _manifest_bytes(root: Path) -> bytes:
    rows: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        if (
            relative == "MANIFEST-SHA256.txt"
            or relative in _DYNAMIC_FILES
            or relative.split("/", 1)[0] in _DYNAMIC_DIRS
        ):
            continue
        rows[relative] = sha256(_ordinary(path))
    lines = [
        f"{rows[relative]}  {relative}"
        for relative in sorted(rows, key=lambda value: value.casefold())
    ]
    return ("\n".join(lines) + "\n").encode("ascii")


def _verify_image_set(
    layout: Layout, expected_source: str, expected_tag: str, version_record: Mapping[str, Any]
) -> None:
    image_root = layout.root / "offline-images"
    if not image_root.is_dir():
        _fail("MATERIAL_IMAGES_MISSING")
    manifest = _read_json(image_root / "MANIFEST.json")
    if (
        not isinstance(manifest, list)
        or len(manifest) != 8
        or any(not isinstance(row, dict) for row in manifest)
    ):
        _fail("MATERIAL_IMAGES_INVALID")
    patched_guacd = _guacd_manifest_row(manifest, expected_tag, "MATERIAL_IMAGES_INVALID")
    if patched_guacd is None:
        if "guacd_image" in version_record:
            _fail("VERSION_GUACD_IMAGE_INVALID")
    elif (
        version_record.get("guacd_image") != patched_guacd["image"]
        or "artifact_manifest" in version_record
    ):
        _fail("VERSION_GUACD_IMAGE_INVALID")
    archives: set[str] = set()
    for row in manifest:
        if (
            not isinstance(row, dict)
            or row.get("source_commit") != expected_source
            or row.get("platform") != "linux/amd64"
        ):
            _fail("MATERIAL_IMAGES_INVALID")
        archive = str(row.get("archive", ""))
        if archive in archives or Path(archive).name != archive:
            _fail("MATERIAL_IMAGES_INVALID")
        archives.add(archive)
        path = image_root / archive
        if (
            not path.is_file()
            or path.is_symlink()
            or sha256(_ordinary(path)) != str(row.get("sha256", "")).lower()
        ):
            _fail("MATERIAL_IMAGES_INVALID")
    if set(path.name for path in image_root.iterdir() if path.is_file()) != archives | {
        "MANIFEST.json",
        "MANIFEST.sha256",
        "ARCHIVES.sha256",
        "SOURCE-COMMIT.txt",
        "PACKAGE-PROVENANCE.txt",
    }:
        _fail("MATERIAL_IMAGES_EXTRA_FILE")
    source = (
        _text_bytes(_ordinary(image_root / "SOURCE-COMMIT.txt")).decode("utf-8").strip()
    )
    if source != expected_source:
        _fail("MATERIAL_IMAGES_SOURCE_MISMATCH")
    provenance = _text_bytes(_ordinary(image_root / "PACKAGE-PROVENANCE.txt"))
    if provenance != f"source_commit={expected_source}\n".encode("ascii"):
        _fail("MATERIAL_PROVENANCE_INVALID")
    if _parse_sha_line(
        _ordinary(image_root / "MANIFEST.sha256"),
        "MANIFEST.json",
        "MATERIAL_IMAGES_INVALID",
    ) != sha256(_ordinary(image_root / "MANIFEST.json")):
        _fail("MATERIAL_IMAGES_INVALID")


def _guac_runtime_image(compose: Path) -> str | None:
    """Read the two literal Guacamole database image declarations."""
    text = _text_bytes(_ordinary(compose)).decode("utf-8")
    services = re.search(r"(?ms)^services:[ \t]*\n(.*?)(?=^[\w-]+:|\Z)", text)
    if services is None:
        return None
    declarations = re.findall(
        r"(?ms)^  (guac-db|guac-db-init):([^\n]*)\n(.*?)(?=^  [\w-]+:|\Z)",
        services.group(1),
    )
    if not declarations:
        return None
    if len(declarations) != 2 or {name for name, _, _ in declarations} != {"guac-db", "guac-db-init"}:
        _fail("MATERIAL_GUAC_DB_IMAGE_INVALID")
    images = []
    for _, header, body in declarations:
        image = re.findall(r"(?m)^    image:[ \t]*([^\n]+)$", body)
        if header.strip() or len(image) != 1:
            _fail("MATERIAL_GUAC_DB_IMAGE_INVALID")
        images.append(image[0].strip())
    if images == ["mysql:8.0", "mysql:8.0"]:
        return None
    if images != ["mysql:8.4", "mysql:8.4"]:
        _fail("MATERIAL_GUAC_DB_IMAGE_INVALID")
    return "mysql:8.4"


def _verify_jar(layout: Layout, expected_source: str) -> tuple[str, Path | None]:
    if layout.version_record.get('artifact_manifest') is not None:
        from . import artifact_proof as proof
        try:expected_source=proof.artifact_source(layout.root,'guacamole-extension-jar')
        except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('MATERIAL_T2_PROOF_INVALID')
    extensions = layout.root / "extensions"
    jar = extensions / "remote-ops-guacamole.jar"
    sidecar = extensions / "remote-ops-guacamole.jar.sha256"
    if not jar.is_file() or jar.is_symlink() or not sidecar.is_file():
        _fail("MATERIAL_JAR_MISSING")
    jar_hash = sha256(_ordinary(jar))
    if (
        _parse_sha_line(_ordinary(sidecar), jar.name, "MATERIAL_JAR_INVALID")
        != jar_hash
    ):
        _fail("MATERIAL_JAR_HASH_MISMATCH")
    try:
        with zipfile.ZipFile(jar) as archive:
            names = [
                name
                for name in archive.namelist()
                if name.lower() == "meta-inf/manifest.mf"
            ]
            if len(names) != 1:
                _fail("MATERIAL_JAR_INVALID")
            manifest = archive.read(names[0]).decode("utf-8")
            if re.findall(
                r"(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$", manifest
            ) != [expected_source]:
                _fail("MATERIAL_JAR_SOURCE_MISMATCH")
    except ReleaseError:
        raise
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError):
        _fail("MATERIAL_JAR_INVALID")
    validation = extensions / "remote-ops-guacamole.jar.validation.json"
    if validation.exists():
        value = _read_json(validation)
        if isinstance(value,dict) and value.get('schema_version')==2:
            if layout.version_record.get('artifact_manifest') is None:_fail('MATERIAL_T2_UNDECLARED')
            try:proof.validate_sidecar(value,layout.source_commit,expected_source,jar_hash)
            except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('MATERIAL_T2_PROOF_INVALID')
        elif not isinstance(value, dict) or value.get("source_commit") not in {
            None,
            expected_source,
        }:
            _fail("MATERIAL_JAR_VALIDATION_INVALID")
    return jar_hash, validation if validation.exists() else None


@dataclass(frozen=True)
class ReleaseResult(Mapping[str, Any]):
    status: str
    root: Path
    layout: Layout
    version_record: Mapping[str, Any]
    manifest: Mapping[str, str]
    configured: bool = False

    @property
    def version(self) -> str | None:
        return self.version_record.get("product_version")

    @property
    def state(self) -> str:
        return self.status

    def __getitem__(self, key: str) -> Any:
        values = {
            "status": self.status,
            "state": self.status,
            "root": self.root,
            "layout": self.layout,
            "version": self.version_record.get("product_version"),
            "version_record": self.version_record,
            "manifest": self.manifest,
            "configured": self.configured,
        }
        if key not in values:
            raise KeyError(key)
        return values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(
            (
                "status",
                "state",
                "root",
                "layout",
                "version",
                "version_record",
                "manifest",
                "configured",
            )
        )

    def __len__(self) -> int:
        return 8


def verified_guacamole_image(verified: ReleaseResult) -> Mapping[str, Any]:
    """Re-read the one official row through an already verified material binding."""
    from .application import _trusted_file
    import hashlib
    root = verified.layout.root
    source = verified.layout.source_commit
    if (verified.status != 'MATERIAL_READY' or verified.root != root
            or verified.version_record.get('source_commit') != source):
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    relative = 'offline-images/MANIFEST.json'
    path = _trusted_file(root / relative)
    expected = file_identity(path.lstat())
    raw = read_ordinary(path, expected_identity=expected)
    if (sha256(raw) != verified.manifest.get(relative)
            or sha256(raw) != verified.version_record.get('image_manifest', {}).get('sha256')):
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    rows = json.loads(raw)
    selected = [row for row in rows if isinstance(row, dict)
                and row.get('image') == 'guacamole/guacamole:1.6.0']
    if len(selected) != 1:
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    row = selected[0]
    if row.get('source_commit') != source or not _IMAGE_ID.fullmatch(str(row.get('image_id', ''))):
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    archive_name = row.get('archive')
    if not isinstance(archive_name, str) or Path(archive_name).name != archive_name:
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    archive_relative = 'offline-images/' + archive_name
    if verified.manifest.get(archive_relative) != row.get('sha256'):
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    archive = _trusted_file(root / archive_relative)
    identity = file_identity(archive.lstat())
    fd = os.open(archive, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        if file_identity(os.fstat(fd)) != identity:
            _fail('INPUT_CHANGED')
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, 'rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        after = file_identity(os.fstat(stream.fileno()))
    if digest != row['sha256'] or after != identity or file_identity(archive.lstat()) != identity:
        _fail('MATERIAL_GUAC_BINDING_INVALID')
    if file_identity(_trusted_file(path).lstat()) != expected:
        _fail('INPUT_CHANGED')
    return dict(row)


def verify_release(
    root: str | os.PathLike[str],
    *,
    expected_source: str | None = None,
    expected_version: str | None = None,
) -> ReleaseResult:
    layout = resolve_layout(
        root, expected_source=expected_source, expected_version=expected_version
    )
    if layout.source_commit is None:
        _fail("SOURCE_COMMIT_MISSING")
    record = layout.version_record
    if record.get("schema_version") != 2 or record.get("layout") != "flat-v2":
        _fail("VERSION_INVALID")
    native_run_id = record.get("native_run_id")
    native_input_digest = record.get("native_input_digest")
    if not isinstance(native_run_id, str) or not native_run_id:
        _fail("VERSION_NATIVE_RUN_ID_INVALID")
    if not isinstance(native_input_digest, str) or not _HEX64.fullmatch(
        native_input_digest
    ):
        _fail("VERSION_NATIVE_INPUT_DIGEST_INVALID")
    source_manifest_digest = record.get("source_manifest_digest")
    if not isinstance(source_manifest_digest, str) or not _HEX64.fullmatch(
        source_manifest_digest
    ):
        _fail("VERSION_SOURCE_MANIFEST_DIGEST_INVALID")
    for field, code in (
        ("source_tree_digest", "VERSION_SOURCE_TREE_DIGEST_INVALID"),
        ("source_archive_digest", "VERSION_SOURCE_ARCHIVE_DIGEST_INVALID"),
    ):
        if not isinstance(record.get(field), str) or not _HEX64.fullmatch(
            record[field]
        ):
            _fail(code)
    tag = str(record.get("image_tag", record.get("native_image_tag", "")))
    if not _TAG.fullmatch(tag):
        _fail("VERSION_NATIVE_TAG_INVALID")
    image_summary = record.get("image_manifest")
    if (
        not isinstance(image_summary, Mapping)
        or image_summary.get("path") != "offline-images/MANIFEST.json"
        or image_summary.get("count") != 8
    ):
        _fail("VERSION_IMAGE_SUMMARY_INVALID")
    schema_contract = record.get("required_db_schemas")
    if (
        not isinstance(schema_contract, list)
        or not schema_contract
        or any(
            not isinstance(item, Mapping)
            or not isinstance(item.get("service"), str)
            or not isinstance(item.get("migration_path"), str)
            or not isinstance(item.get("heads"), list)
            or not item.get("heads")
            for item in schema_contract
        )
    ):
        _fail("VERSION_DB_SCHEMA_CONTRACT_INVALID")
    for contract in schema_contract:
        graph = contract.get("revisions")
        if graph is None:
            if contract["heads"] in (
                ["20261016_0025"], ["20261019_0026"], ["20261029_0027"],
                ["20261121_0028"], ["20261124_0029"], ["20261125_0030"], ["20261126_0031"], ["20261126_0032"], ["20261127_0033"], ["20261127_0034"], ["20261127_0035"], ["20261127_0036"], ["20261204_0037"], ["20261208_0038"], ["20261222_0039"], ["20261224_0040"], ["20261226_0041"],
                ["0004_fe010_collaboration"],
            ):
                _fail("VERSION_DB_SCHEMA_CONTRACT_INVALID")
            continue
        if not isinstance(graph, dict) or not graph or any(
            not isinstance(k, str) or (v is not None and not isinstance(v, str))
            for k, v in graph.items()
        ):
            _fail("VERSION_DB_SCHEMA_CONTRACT_INVALID")
        if sorted(set(graph) - {v for v in graph.values() if v is not None}) != contract["heads"]:
            _fail("VERSION_DB_SCHEMA_CONTRACT_INVALID")
        for revision in graph:
            seen = set()
            cursor = revision
            while cursor is not None:
                if cursor in seen or cursor not in graph:
                    _fail("VERSION_DB_SCHEMA_CONTRACT_INVALID")
                seen.add(cursor)
                cursor = graph[cursor]
    expected_materials = _expected_static_materials(record)
    roles = record.get("static_material_roles")
    materials = record.get("static_materials")
    if roles != expected_materials or materials != expected_materials:
        _fail("VERSION_STATIC_MATERIALS_INVALID")
    _verify_image_set(layout, layout.source_commit, tag, record)
    template = _ordinary(layout.root / "templates/docker-compose.yml").decode("utf-8")
    if LDAP_DIRECTORY_LOOKUP_MARKER in template.splitlines():
        if record.get("ldap_login_lookup") != LDAP_DIRECTORY_LOOKUP:
            _fail("MATERIAL_LDAP_LOGIN_MODE_INVALID")
    elif "ldap_login_lookup" in record:
        _fail("MATERIAL_LDAP_LOGIN_MODE_INVALID")
    guac_db_image = _guac_runtime_image(layout.root / "templates" / "docker-compose.yml")
    if record.get("guac_db_image") != guac_db_image or (
        guac_db_image is None and "guac_db_image" in record
    ):
        _fail("MATERIAL_GUAC_DB_IMAGE_INVALID")
    jar_hash, validation = _verify_jar(layout, layout.source_commit)
    jar_record = record.get("jar", record.get("jar_summary", {}))
    if isinstance(jar_record, Mapping) and jar_record.get("sha256") not in {
        None,
        jar_hash,
    }:
        _fail("MATERIAL_JAR_HASH_MISMATCH")
    image_manifest = _read_json(layout.root / "offline-images" / "MANIFEST.json")
    archive_names = {
        str(item["archive"])
        for item in image_manifest
        if isinstance(item, Mapping) and isinstance(item.get("archive"), str)
    }
    expected_manifest = {
        "VERSION.json",
        "RELEASE-NOTES.md",
        "SOURCE-COMMIT.txt",
        *expected_materials,
        "offline-images/MANIFEST.json",
        "offline-images/MANIFEST.sha256",
        "offline-images/ARCHIVES.sha256",
        "offline-images/SOURCE-COMMIT.txt",
        "offline-images/PACKAGE-PROVENANCE.txt",
        "extensions/remote-ops-guacamole.jar",
        "extensions/remote-ops-guacamole.jar.sha256",
        *(f"offline-images/{name}" for name in archive_names),
    }
    if validation is not None:
        expected_manifest.add("extensions/remote-ops-guacamole.jar.validation.json")
    if 'artifact_manifest' in record:
        expected_manifest.add('ARTIFACT-MANIFEST-V2.json')
        from . import artifact_proof as proof
        try:proof.load_runtime(layout.root)
        except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('MATERIAL_T2_PROOF_INVALID')
    if set(layout.manifest) != expected_manifest:
        _fail("MATERIAL_MANIFEST_SET_MISMATCH")
    for relative in layout.manifest:
        path = layout.root / relative
        if relative.endswith(
            (
                ".sh",
                ".py",
                ".ps1",
                ".psm1",
                ".yml",
                ".yaml",
                ".json",
                ".md",
                ".template",
                ".txt",
            )
        ):
            _text_bytes(_ordinary(path))
        mode = stat.S_IMODE(path.lstat().st_mode)
        if os.name == "posix" and mode & 0o022:
            _fail("MATERIAL_PERMISSIONS_INVALID")
    return ReleaseResult("MATERIAL_READY", layout.root, layout, record, layout.manifest)


def prepare_release(
    native_result: Mapping[str, Any] | str | os.PathLike[str],
    *,
    output_root: str | os.PathLike[str],
    source_commit: str,
    version: str,
    source_root: str | os.PathLike[str] | None = None,
    change_notes: str | bytes | os.PathLike[str],
    native_run_id: str | None = None,
    native_input_digest: str | None = None,
) -> ReleaseResult:
    if not _SHA.fullmatch(source_commit):
        _fail("SOURCE_COMMIT_INVALID")
    if not isinstance(version, str) or not _PRODUCT_VERSION.fullmatch(version):
        _fail("VERSION_INVALID")
    record, native_root = _load_native(native_result)
    native = _validate_native(record, native_root, source_commit)
    if native_run_id is not None and native_run_id != native["run_id"]:
        _fail("NATIVE_RUN_ID_MISMATCH")
    if (
        native_input_digest is not None
        and native_input_digest != native["input_digest"]
    ):
        _fail("NATIVE_INPUT_DIGEST_MISMATCH")
    source_root_path = Path(source_root) if source_root is not None else None
    if source_root_path is None:
        _fail("DB_SCHEMA_CONTRACT_SOURCE_MISSING")
    source_context = (
        source_root_path
        if (source_root_path / ".git").exists()
        else _resolve_source_context(source_root_path, native["source_receipt"])
    )
    source_manifest_digest = _verify_source_binding(
        source_root_path,
        source_commit,
        native["source_digest"],
        native["archive_digest"],
        native["source_receipt"],
    )
    patched_guacd = native["patched_guacd"]
    if patched_guacd is not None:
        _verify_guacd_patch_source(
            source_root_path, source_context, source_commit, patched_guacd["patch_sha256"]
        )
    if native['t2_document'] is not None:
        from . import artifact_proof as proof
        try:
            expected_inputs={role:proof.archive_inputs(Path(native['source_receipt']['archive']),role) for role in proof.ROLES}
            proof.validate_document(native['t2_document'],source_commit,native['manifest_rows'],root=native_root,
                jar_path=native['jar_path'],inputs=expected_inputs,revoked=proof.revocations(native['t2_revocation_raw']))
            proof.require(_ordinary(source_context/'tools/artifact-revocations.json')==native['t2_revocation_raw'])
        except (proof.ProofError,OSError,ValueError,KeyError,TypeError):_fail('NATIVE_T2_INPUT_MISMATCH')
    db_schema_contract = _derive_db_schema_contract(source_context)
    static = _static_sources(source_context, None)
    for target, (source, payload, _executable) in static.items():
        if source is not None and (not source.is_file() or source.is_symlink()):
            _fail("STATIC_SOURCE_MISSING")
        if payload is None and source is None:
            _fail("STATIC_SOURCE_MISSING")
    notes = _material_bytes(change_notes)
    input_digest = native["input_digest"]
    roles = sorted(static)
    version_record: dict[str, Any] = {
        "schema_version": 2,
        "product_version": version,
        "version": version,
        "layout": "flat-v2",
        "source_commit": source_commit,
        "native_run_id": native["run_id"],
        "native_input_digest": input_digest,
        "source_manifest_digest": source_manifest_digest,
        "source_tree_digest": native["source_digest"],
        "source_archive_digest": native["archive_digest"],
        "image_tag": native["tag"],
        "image_manifest": {
            "path": "offline-images/MANIFEST.json",
            "sha256": native["manifest_sha256"],
            "count": 8,
        },
        "jar": {
            "path": "extensions/remote-ops-guacamole.jar",
            "sha256": native["jar_sha256"],
            "source_commit": source_commit,
        },
        "config_schema_version": 2,
        "required_db_schemas": db_schema_contract,
        "static_materials_profile": _STATIC_MATERIALS_PROFILE,
        "static_material_roles": roles,
        "static_materials": sorted(static),
    }
    if patched_guacd is not None:
        version_record["guacd_image"] = patched_guacd["image"]
    template = _ordinary(source_context / "deploy/p2-003/docker-compose.yml").decode("utf-8")
    if LDAP_DIRECTORY_LOOKUP_MARKER in template.splitlines():
        version_record["ldap_login_lookup"] = LDAP_DIRECTORY_LOOKUP
    guac_db_image = _guac_runtime_image(source_context / "deploy" / "p2-003" / "docker-compose.yml")
    if guac_db_image is not None:
        version_record["guac_db_image"] = guac_db_image
    if native['t2_document'] is not None:
        version_record['artifact_manifest']={'path':'ARTIFACT-MANIFEST-V2.json','sha256':sha256(_ordinary(native_root/'ARTIFACT-MANIFEST-V2.json'))}
    parent = Path(output_root).parent
    target = Path(output_root)
    if not target.is_absolute():
        target = Path.cwd() / target
    if target.exists() or target.is_symlink():
        _fail("TARGET_EXISTS")
    _assert_safe_dir(parent, create=True, mode=0o755)
    stage = parent / f".{target.name}.material-stage-{uuid.uuid4().hex}"
    _assert_safe_dir(stage, create=True, mode=0o700)
    try:
        _write_file(stage / "VERSION.json", canonical_bytes(version_record), 0o644)
        if native['t2_document'] is not None:
            _copy_file(native_root/'ARTIFACT-MANIFEST-V2.json',stage/'ARTIFACT-MANIFEST-V2.json',text=True,executable=False)
        _write_file(stage / "RELEASE-NOTES.md", notes, 0o644)
        _write_file(
            stage / "SOURCE-COMMIT.txt", (source_commit + "\n").encode("ascii"), 0o644
        )
        for target_name, (source, payload, executable) in static.items():
            if payload is None:
                assert source is not None
                _copy_file(
                    source, stage / target_name, text=True, executable=executable
                )
            else:
                _write_file(
                    stage / target_name,
                    _text_bytes(payload),
                    0o755 if executable else 0o644,
                )
        image_root = stage / "offline-images"
        _assert_safe_dir(image_root, create=True, mode=0o755)
        for relative in (
            "MANIFEST.json",
            "MANIFEST.sha256",
            "ARCHIVES.sha256",
            "SOURCE-COMMIT.txt",
        ):
            _copy_file(
                native_root / relative,
                image_root / relative,
                text=True,
                executable=False,
            )
        _write_file(
            image_root / "PACKAGE-PROVENANCE.txt",
            f"source_commit={source_commit}\n".encode("ascii"),
            0o644,
        )
        for archive in native["archives"]:
            _copy_file(
                native_root / archive,
                image_root / archive,
                text=False,
                executable=False,
            )
        extension_root = stage / "extensions"
        _assert_safe_dir(extension_root, create=True, mode=0o755)
        _copy_file(
            native["jar_path"],
            extension_root / "remote-ops-guacamole.jar",
            text=False,
            executable=False,
        )
        _write_file(
            extension_root / "remote-ops-guacamole.jar.sha256",
            f"{native['jar_sha256']}  remote-ops-guacamole.jar\n".encode("ascii"),
            0o644,
        )
        if native["validation_path"] is not None:
            _copy_file(
                native["validation_path"],
                extension_root / "remote-ops-guacamole.jar.validation.json",
                text=True,
                executable=False,
            )
        manifest_payload = _manifest_bytes(stage)
        _write_file(stage / "MANIFEST-SHA256.txt", manifest_payload, 0o644)
        verify_release(stage, expected_source=source_commit, expected_version=version)
        try:
            stage.chmod(0o755)
        except OSError:
            _fail("MATERIAL_STAGE_FAILED")
        if target.exists() or target.is_symlink():
            _fail("TARGET_EXISTS")
        try:
            _rename_no_replace(stage, target)
        except ReleaseError:
            raise
        except OSError:
            _fail("PUBLICATION_UNKNOWN")
        try:
            fsync_directory(parent)
        except OSError:
            _fail("PUBLICATION_UNKNOWN")
    except ReleaseError as exc:
        if exc.code != "PUBLICATION_UNKNOWN" and stage.exists():
            _remove_tree(stage)
        raise
    except OSError:
        if stage.exists():
            _remove_tree(stage)
        _fail("MATERIAL_STAGE_FAILED")
    return verify_release(
        target, expected_source=source_commit, expected_version=version
    )


def _remove_tree(path: Path) -> None:
    # This cleanup is restricted to the private stage created above.  It is
    # never used for a target release directory or an input path.
    if not path.exists() or path.is_symlink():
        return
    for child in sorted(
        path.rglob("*"), key=lambda item: len(item.parts), reverse=True
    ):
        try:
            if child.is_symlink() or child.is_file():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        except OSError:
            pass
    try:
        path.rmdir()
    except OSError:
        pass


def _rename_no_replace(source: Path, target: Path) -> None:
    """Atomically publish a directory without replacing an existing target."""
    if os.name == "posix":
        try:
            if _renameat2_noreplace(source, target):
                return
        except OSError as exc:
            if exc.errno not in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP}:
                raise
    os.rename(source, target)


def _renameat2_noreplace(source: Path, target: Path) -> bool:
    """Return false only when the host lacks renameat2."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2")
    except AttributeError:
        return False
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    result = renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error == errno.EEXIST:
        _fail("TARGET_EXISTS")
    raise OSError(error, os.strerror(error))


__all__ = ["ReleaseError", "ReleaseResult", "prepare_release", "verify_release"]
