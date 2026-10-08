"""FE-012-20 R1 isolated Linux entrypoint assets.

L1-L5 nodes use unchanged production Bash/Python entrypoints and a strict
Docker command adapter. L2 executes the actual trusted-reader helper extracted
from the frozen control wrapper. Marker-retaining L3/L5 cases require their
own disposable container. Profile B cases use the real read-only SQLAlchemy
host-schema preflight; only Docker responses are synthetic. Synthetic egress
evidence is test-only and is never company approval.
"""

from __future__ import annotations

import ast
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from fixtures.fe01220_isolated.docker_adapter import (
    DENIED_EXIT,
    PLAN_SCHEMA,
    redact_argv,
    resolve_response,
)
from fixtures.fe01220_isolated.guard import (
    FIXTURE_HASH_PATHS,
    FROZEN_SOURCE_SHA,
    IsolationContext,
    IsolationGuardError,
    load_authorized_profile,
    validate_profile_b_database_urls,
    validate_proof_document,
    verify_proof_hashes,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = ROOT / "backend" / "tests" / "fixtures" / "fe01220_isolated"
SOURCE_MANIFEST = FIXTURE_ROOT / "source_sha256.json"
CONTROL_SOURCE_PATHS = (
    "deploy/p2-003/Dockerfile.app",
    "deploy/p2-003/Dockerfile.gateway",
    "deploy/p2-003/docker-compose.yml",
    "deploy/p2-003/nginx/remote-ops-p2-003-http.conf.template",
    "deploy/p2-003/scripts/app-entrypoint.sh",
    "deploy/p2-003/scripts/bind-extension-jar.sh",
    "deploy/p2-003/scripts/fe012-21-contract-preflight.sh",
    "deploy/p2-003/scripts/gateway-entrypoint.sh",
    "deploy/p2-003/scripts/guacamole-entrypoint.sh",
    "deploy/p2-003/scripts/proxmox-refresh-control.sh",
    "deploy/p2-003/scripts/rollback.sh",
    "deploy/p2-003/scripts/runtime-env.sh",
    "deploy/p2-003/scripts/ubuntu-deploy.sh",
    "deploy/p2-003/scripts/ubuntu-preflight.sh",
    "deploy/p2-003/scripts/ubuntu-validate.sh",
    "deploy/p2-003/scripts/validate-egress-evidence.sh",
    "deploy/p2-003/scripts/validate-browser-origin.py",
    "deploy/p2-003/scripts/validate-extension-jar.sh",
    "deploy/p2-003/scripts/validate-image-provenance.sh",
    "deploy/p2-003/scripts/validate-nginx-browser.py",
    "deploy/p2-003/scripts/validate-network-policy.py",
)
CONTROL_IMAGE = "remote-ops/api:r1-isolated-test"
CONTROL_IMAGE_ID = "sha256:" + "a" * 64
GATEWAY_IMAGE = "remote-ops/gateway:r1-isolated-test"
LEGACY_R2_SOURCE_SHA = "1c7833258a9f8a0c96380de3b0ccf28e18a87c6e"
DOCKER_PLAN_PATH = Path("/evidence/fe01220-r1-docker-plan.json")
DOCKER_TRACE_PATH = Path("/evidence/fe01220-r1-docker-trace.jsonl")
LOCK_PATH = Path("/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock")
GATE_PATH = Path("/var/lib/remote-ops/proxmox-refresh-control/inflight.json")
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
HEX64_PATTERN = r"[0-9a-f]{64}"


def _example_proof(profile: str) -> dict[str, object]:
    container_id = "abcdef012345" + "0" * 52
    run_id = "11111111-2222-4333-8444-555555555555"
    schemas = sorted(
        (
            "fe01220_test_r1_m1_case",
            "fe01220_test_r1_m2_case",
            "fe01220_test_r1_m3a_case",
            "fe01220_test_r1_m3b_case",
            "fe01220_test_r1_m3c_case",
            "fe01220_test_r1_m3d_case",
            "fe01220_test_r1_m3e_case",
            "fe01220_test_r1_backend_preflight_case",
            "fe01220_test_r1_gateway_preflight_case",
        )
    )
    return {
        "schema": "fe01220-r1-isolation-proof-v1",
        "profile": profile,
        "run_id": run_id,
        "container_id": container_id,
        "hostname": container_id[:12],
        "image_id": "sha256:" + "a" * 64,
        "image_digest": "sha256:" + "b" * 64,
        "source_commit": FROZEN_SOURCE_SHA,
        "source_hashes": {"deploy/p2-003/scripts/proxmox-refresh-control.sh": "c" * 64},
        "source_hash_manifest_sha256": "d" * 64,
        "fixture_hashes": {path: "e" * 64 for path in FIXTURE_HASH_PATHS},
        "observed_at_utc": "2026-09-21T00:00:00Z",
        "network_mode": "none" if profile == "A" else "isolated",
        "networks": ([] if profile == "A" else [{"id": "f" * 64, "internal": True}]),
        "published_ports": [],
        "mysql_refused_endpoint": (
            None if profile == "A" else {"host": "fe01220-refused", "port": 3306}
        ),
        "mysql_target": (
            None
            if profile == "A"
            else {
                "container_id": "1" * 64,
                "image_id": "sha256:" + "2" * 64,
                "image_digest": "sha256:" + "3" * 64,
                "server_uuid": "11111111-2222-4333-8444-555555555556",
                "network_id": "f" * 64,
                "alias": "fe01220-mysql",
                "port": 3306,
                "run_id": run_id,
                "schemas": schemas,
            }
        ),
        "pid_mode": "private",
        "init_enabled": True,
        "privileged": False,
        "cap_add": [],
        "cap_drop": ["ALL"],
        "mounts": [
            {"source": "/tmp/source", "target": "/source", "read_only": True},
            {"source": "/tmp/proof", "target": "/proof", "read_only": True},
            {"source": "/tmp/evidence", "target": "/evidence", "read_only": False},
        ],
        "host_inspect_verified": True,
    }


def _integration_context(profile: str) -> IsolationContext:
    if os.getenv("FE01220_R1_OPT_IN") != "1":
        pytest.skip("isolated FE-012-20 R1 opt-in is disabled")
    if os.getenv("FE01220_R1_PROFILE") != profile:
        pytest.skip(f"this node requires isolated Profile {profile}")
    try:
        context = load_authorized_profile(profile)
        verify_proof_hashes(context, fixture_manifest=SOURCE_MANIFEST)
    except IsolationGuardError as error:
        pytest.fail(f"isolated execution guard: {error.code}")
    return context


def _manifest_files() -> dict[str, str]:
    try:
        document = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        pytest.fail("source hash manifest is unreadable")
    if (
        not isinstance(document, dict)
        or document.get("schema") != "fe01220-r1-source-hashes-v1"
        or document.get("source_commit") != FROZEN_SOURCE_SHA
        or not isinstance(document.get("files"), dict)
    ):
        pytest.fail("source hash manifest does not bind the frozen source")
    return document["files"]


def _assert_private_runtime_paths() -> None:
    for path in (Path("/run/lock"), Path("/var/lib")):
        try:
            info = os.lstat(path)
        except OSError:
            pytest.fail("HARNESS_BLOCKED: private runtime directory is missing")
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            and not info.st_mode & stat.S_ISVTX
        ):
            pytest.fail("HARNESS_BLOCKED: private runtime directory has unsafe ownership or mode")
    if GATE_PATH.exists() or GATE_PATH.is_symlink():
        pytest.fail("HARNESS_BLOCKED: pre-existing control marker requires a fresh container")


def _prepare_private_gate_directory() -> None:
    for path, expected_mode in (
        (Path("/var/lib/remote-ops"), 0o755),
        (GATE_PATH.parent, 0o700),
    ):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            path.mkdir(mode=expected_mode)
            info = os.lstat(path)
        except OSError:
            pytest.fail("HARNESS_BLOCKED: private marker directory cannot be inspected")
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != expected_mode
        ):
            pytest.fail(
                "HARNESS_BLOCKED: private marker directory has unexpected ownership or mode"
            )


def _require_docker_adapter(context: IsolationContext) -> None:
    files = context.proof.get("fixture_hashes")
    adapter_relative = "backend/tests/fixtures/fe01220_isolated/docker_adapter.py"
    expected = files.get(adapter_relative) if isinstance(files, dict) else None
    if not isinstance(expected, str) or not re.fullmatch(HEX64_PATTERN, expected):
        pytest.fail("HARNESS_BLOCKED: adapter hash is absent from the fixture manifest")
    adapter = Path("/usr/local/bin/docker")
    try:
        info = os.lstat(adapter)
        actual = hashlib.sha256(adapter.read_bytes()).hexdigest()
    except OSError:
        pytest.fail("HARNESS_BLOCKED: strict Docker adapter is not installed")
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or not info.st_mode & stat.S_IXUSR
        or actual != expected
    ):
        pytest.fail("HARNESS_BLOCKED: installed Docker adapter differs from reviewed fixture")


def _secure_mkdir(path: Path, mode: int = 0o700) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    os.chmod(path, mode)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != 0:
        pytest.fail("HARNESS_BLOCKED: private package directory is not root-owned")


def _write_file(path: Path, content: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(
        path,
        flags,
        mode,
    )
    try:
        remaining = memoryview(content)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError("short write while creating isolated package input")
            remaining = remaining[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(path, mode)


def _copy_control_sources(context: IsolationContext, package_root: Path) -> None:
    files = _manifest_files()
    for relative in CONTROL_SOURCE_PATHS:
        expected = files.get(relative)
        if not isinstance(expected, str) or not re.fullmatch(HEX64_PATTERN, expected):
            pytest.fail("HARNESS_BLOCKED: a required production source hash is absent")
        source = context.source_root / relative
        try:
            payload = source.read_bytes()
        except OSError:
            pytest.fail("HARNESS_BLOCKED: a frozen production input is unreadable")
        if hashlib.sha256(payload).hexdigest() != expected:
            pytest.fail("HARNESS_BLOCKED: source input differs from the frozen hash")
        local_relative = Path(relative).relative_to("deploy/p2-003")
        target = package_root / local_relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _write_file(target, payload, 0o555 if relative.endswith(".sh") else 0o444)


def _prepare_control_package(context: IsolationContext, label: str) -> tuple[Path, Path]:
    _assert_private_runtime_paths()
    _require_docker_adapter(context)
    run_dir = context.evidence_dir / "fe01220-r1" / f"{label}-{uuid.uuid4()}"
    package_root = run_dir / "current" / "deploy" / "p2-003"
    _secure_mkdir(package_root)
    _secure_mkdir(package_root / "scripts")
    _secure_mkdir(package_root / "offline-images")

    _copy_control_sources(context, package_root)

    env_file = (
        f"COMPOSE_PROJECT_NAME=remote-ops-p2-003\n"
        f"API_IMAGE={CONTROL_IMAGE}\n"
        f"FE012_21_IMAGE_REVISION={FROZEN_SOURCE_SHA}\n"
        "APP_PROXMOX_API_BASE_URL=https://proxmox.invalid:8006/api2/json\n"
        "OFFLINE_IMAGE_DIR=offline-images\n"
    ).encode("ascii")
    _write_file(package_root / ".env", env_file, 0o600)
    manifest = [
        {
            "image": CONTROL_IMAGE,
            "image_id": CONTROL_IMAGE_ID,
            "source_commit": FROZEN_SOURCE_SHA,
        }
    ]
    _write_file(
        package_root / "offline-images" / "MANIFEST.json",
        json.dumps(manifest, sort_keys=True).encode("utf-8"),
        0o444,
    )
    _write_file(
        package_root / "offline-images" / "SOURCE-COMMIT.txt",
        (FROZEN_SOURCE_SHA + "\n").encode("ascii"),
        0o444,
    )
    return run_dir, package_root


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _tar_member(archive: tarfile.TarFile, name: str, payload: bytes) -> None:
    item = tarfile.TarInfo(name)
    item.size = len(payload)
    item.mode = 0o444
    item.uid = item.gid = 0
    item.uname = item.gname = "root"
    item.mtime = 0
    archive.addfile(item, io.BytesIO(payload))


def _synthetic_image_archive(image: str, source_commit: str) -> tuple[bytes, str]:
    layer_buffer = io.BytesIO()
    with tarfile.open(fileobj=layer_buffer, mode="w", format=tarfile.USTAR_FORMAT) as layer:
        _tar_member(layer, "r1-synthetic-layer.txt", b"FE-012-20 R1 synthetic image layer\n")
    layer_payload = layer_buffer.getvalue()
    layer_sha = _sha256(layer_payload)
    custom = image.startswith("remote-ops/")
    labels = (
        {
            "org.opencontainers.image.revision": source_commit,
            "com.remoteops.build.mode": "online",
        }
        if custom
        else {}
    )
    config_payload = json.dumps(
        {
            "architecture": "amd64",
            "os": "linux",
            "config": {"Labels": labels},
            "rootfs": {"type": "layers", "diff_ids": [f"sha256:{layer_sha}"]},
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    config_sha = _sha256(config_payload)
    config_path = f"blobs/sha256/{config_sha}"
    layer_path = f"blobs/sha256/{layer_sha}"
    image_manifest = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {
            "mediaType": "application/vnd.oci.image.config.v1+json",
            "digest": f"sha256:{config_sha}",
            "size": len(config_payload),
        },
        "layers": [
            {
                "mediaType": "application/vnd.oci.image.layer.v1.tar",
                "digest": f"sha256:{layer_sha}",
                "size": len(layer_payload),
            }
        ],
    }
    image_manifest_payload = json.dumps(
        image_manifest, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    image_id = _sha256(image_manifest_payload)
    repository, tag = image.rsplit(":", 1)
    if "/" not in repository:
        repository = f"library/{repository}"
    index = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": f"sha256:{image_id}",
                "size": len(image_manifest_payload),
                "annotations": {
                    "io.containerd.image.name": f"docker.io/{repository}:{tag}",
                    "org.opencontainers.image.ref.name": tag,
                },
            }
        ],
    }
    legacy_manifest = [
        {
            "Config": config_path,
            "RepoTags": [image],
            "Layers": [layer_path],
        }
    ]
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        _tar_member(archive, "manifest.json", json.dumps(legacy_manifest).encode("utf-8"))
        _tar_member(archive, "index.json", json.dumps(index).encode("utf-8"))
        _tar_member(archive, config_path, config_payload)
        _tar_member(archive, layer_path, layer_payload)
        _tar_member(archive, f"blobs/sha256/{image_id}", image_manifest_payload)
    return archive_buffer.getvalue(), f"sha256:{image_id}"


def _write_synthetic_image_bundle(package_root: Path, source_commit: str) -> dict[str, str]:
    image_rows = (
        ("00-api.tar", CONTROL_IMAGE),
        ("01-gateway.tar", GATEWAY_IMAGE),
        ("02-guacamole.tar", "guacamole/guacamole:1.6.0"),
        ("03-guacd.tar", "guacamole/guacd:1.6.0"),
        ("04-mysql-80.tar", "mysql:8.0"),
        ("05-mysql-84.tar", "mysql:8.4"),
    )
    entries: list[dict[str, str]] = []
    image_ids: dict[str, str] = {}
    archive_hashes: list[str] = []
    for archive_name, image in image_rows:
        archive_payload, image_id = _synthetic_image_archive(image, source_commit)
        image_ids[image] = image_id
        _write_file(package_root / "offline-images" / archive_name, archive_payload, 0o444)
        entries.append(
            {
                "image": image,
                "image_id": image_id,
                "platform": "linux/amd64",
                "source_commit": source_commit,
                "repo_digest": (
                    "docker.io/" + image + "@sha256:" + "d" * 64
                    if not image.startswith("remote-ops/")
                    else ""
                ),
                "build_mode": "online" if image.startswith("remote-ops/") else "official",
                "baseline_image_id": "",
                "baseline_original_revision": "",
                "baseline_reference": "",
                "archive": archive_name,
                "sha256": _sha256(archive_payload),
            }
        )
        archive_hashes.append(f"{_sha256(archive_payload)}  {archive_name}\n")
    manifest_payload = (json.dumps(entries, sort_keys=True, indent=2) + "\n").encode("utf-8")
    _write_file(package_root / "offline-images" / "MANIFEST.json", manifest_payload, 0o444)
    _write_file(
        package_root / "offline-images" / "MANIFEST.sha256",
        f"{_sha256(manifest_payload)}  MANIFEST.json\n".encode("ascii"),
        0o444,
    )
    _write_file(
        package_root / "offline-images" / "ARCHIVES.sha256",
        "".join(archive_hashes).encode("ascii"),
        0o444,
    )
    _write_file(
        package_root / "offline-images" / "SOURCE-COMMIT.txt",
        f"{source_commit}\n".encode("ascii"),
        0o444,
    )
    _write_file(
        package_root / "offline-images" / "PACKAGE-PROVENANCE.txt",
        f"source_commit={source_commit}\n".encode("ascii"),
        0o444,
    )
    return image_ids


def _profile_b_database_urls(context: IsolationContext) -> tuple[str, str]:
    target = context.proof.get("mysql_target")
    if not isinstance(target, dict):
        pytest.fail("HARNESS_BLOCKED: Profile B MySQL target is absent")
    try:
        # Validate all nine isolated peers before copying the two host URLs into
        # the private synthetic package; this function never returns secrets.
        validate_profile_b_database_urls(os.environ, target)
    except IsolationGuardError as error:
        pytest.fail(f"HARNESS_BLOCKED: Profile B URL contract {error.code}")
    backend = os.getenv("FE01220_R1_BACKEND_PREFLIGHT_URL", "")
    gateway = os.getenv("FE01220_R1_GATEWAY_PREFLIGHT_URL", "")
    if not backend or not gateway:
        pytest.fail("HARNESS_BLOCKED: Profile B host-schema inputs are absent")
    return backend, gateway


def _write_synthetic_tls_pair(package_root: Path, service: str) -> None:
    secret_dir = package_root / "secrets"
    cert = secret_dir / f"{service}-tls.crt"
    key = secret_dir / f"{service}-tls.key"
    try:
        result = subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-sha256",
                "-days",
                "365",
                "-subj",
                f"/CN={service}",
                "-addext",
                f"subjectAltName=DNS:{service}",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        pytest.fail("HARNESS_BLOCKED: openssl cannot create synthetic package certificates")
    if result.returncode != 0:
        pytest.fail("HARNESS_BLOCKED: openssl rejected synthetic package certificate inputs")
    cert_payload = cert.read_bytes()
    _write_file(secret_dir / f"{service}-tls-ca.crt", cert_payload, 0o444)
    if service == "api":
        _write_file(secret_dir / "proxmox-ca.crt", cert_payload, 0o444)


def _write_package_manifest(package_dir: Path, package_root: Path, *, previous: bool) -> str:
    files = [
        (
            package_dir / "extensions/remote-ops-guacamole.jar",
            "extensions/remote-ops-guacamole.jar",
        ),
        (
            package_dir / "extensions/remote-ops-guacamole.jar.sha256",
            "extensions/remote-ops-guacamole.jar.sha256",
        ),
        (
            package_root / "scripts/bind-extension-jar.sh",
            "deploy/p2-003/scripts/bind-extension-jar.sh",
        ),
    ]
    if previous:
        files.append((package_dir / "SOURCE-COMMIT.txt", "SOURCE-COMMIT.txt"))
    entries = [f"{_sha256(path.read_bytes())}  {relative}\n" for path, relative in files]
    payload = "".join(entries).encode("ascii")
    _write_file(package_dir / "MANIFEST-SHA256.txt", payload, 0o444)
    return _sha256(payload)


def _prepare_profile_b_package(
    context: IsolationContext,
    label: str,
    *,
    source_commit: str = FROZEN_SOURCE_SHA,
    previous: bool = False,
    package_dir: Path | None = None,
    evidence_dir: Path | None = None,
) -> tuple[Path, Path, dict[str, str]]:
    """Build a full synthetic package under private /run, never /evidence."""
    if context.profile != "B":
        pytest.fail("HARNESS_BLOCKED: full deployment packages require Profile B")
    backend_url, gateway_url = _profile_b_database_urls(context)
    if evidence_dir is None:
        evidence_dir = context.evidence_dir / "fe01220-r1" / f"{label}-{uuid.uuid4()}"
        _secure_mkdir(evidence_dir)
    private_parent = Path("/run/fe01220-r1-packages")
    for path in (private_parent, private_parent / context.run_id):
        _secure_mkdir(path)
    if package_dir is None:
        package_dir = private_parent / context.run_id / f"{label}-{uuid.uuid4()}"
    _secure_mkdir(package_dir)
    _secure_mkdir(package_dir)
    package_root = package_dir / "deploy" / "p2-003"
    for path in (
        package_root,
        package_root / "scripts",
        package_root / "offline-images",
        package_root / "nginx",
        package_root / "secrets",
        package_dir / "extensions",
    ):
        _secure_mkdir(path)
    _copy_control_sources(context, package_root)
    image_ids = _write_synthetic_image_bundle(package_root, source_commit)

    jar_bytes_io = io.BytesIO()
    with zipfile.ZipFile(jar_bytes_io, mode="w", compression=zipfile.ZIP_DEFLATED) as jar:
        jar.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n\n")
        jar.writestr("extension.properties", "guac-manifest-version: 1\n")
    jar_payload = jar_bytes_io.getvalue()
    _write_file(package_dir / "extensions" / "remote-ops-guacamole.jar", jar_payload, 0o444)
    jar_sha = _sha256(jar_payload)
    _write_file(
        package_dir / "extensions" / "remote-ops-guacamole.jar.sha256",
        f"{jar_sha}  remote-ops-guacamole.jar\n".encode("ascii"),
        0o444,
    )

    secret_names = (
        "app-db-password",
        "app-db-root-password",
        "app-gateway-key",
        "app-control-key",
        "app-event-key",
        "proxmox-api-token",
        "gateway-extension-key",
        "gateway-db-password",
        "gateway-db-root-password",
        "guac-db-password",
        "guac-db-root-password",
        "feishu-app-secret",
        "feishu-base-app-token",
    )
    secret_paths: dict[str, str] = {}
    for index, name in enumerate(secret_names, start=1):
        relative = f"secrets/{name}.txt"
        value = f"r1-synthetic-secret-{index:02d}-not-a-credential\n".encode("ascii")
        _write_file(package_root / relative, value, 0o600)
        secret_paths[name] = relative
    _write_file(package_root / "secrets" / "guac-connection-catalog.json", b"[]\n", 0o600)
    _write_synthetic_tls_pair(package_root, "api")
    _write_synthetic_tls_pair(package_root, "gateway")

    nginx_template = (package_root / "nginx" / "remote-ops-p2-003-http.conf.template").read_text(
        encoding="utf-8"
    )
    nginx_active = nginx_template
    for marker, replacement in (
        ("__REMOTE_OPS_BROWSER_SERVER_NAME__", "localhost"),
        ("__API_BIND_PORT__", "8010"),
        ("__GATEWAY_BIND_PORT__", "8090"),
        ("__GUACAMOLE_BIND_PORT__", "8180"),
        ("__FRONTEND_BIND_PORT__", "8088"),
        ("__REMOTE_OPS_INTERNAL_CA_FILE__", "/etc/ssl/certs/ca-certificates.crt"),
    ):
        nginx_active = nginx_active.replace(marker, replacement)
    _write_file(
        package_root / "nginx" / "active-http.conf",
        nginx_active.encode("utf-8"),
        0o444,
    )
    egress = (
        "RESULT: PASS\nMETHOD: IT_APPROVED_PROBE\nAPPROVAL_REF: R1-SYNTHETIC-TEST-ONLY\n"
    ).encode("ascii")
    egress_paths: dict[str, str] = {}
    for name in ("ingress", "feishu", "rdp", "proxmox"):
        relative = f"test-evidence/{name}-egress.txt"
        _write_file(package_root / relative, egress, 0o600)
        egress_paths[name] = relative

    previous_source = LEGACY_R2_SOURCE_SHA if previous else source_commit
    if previous:
        _write_file(
            package_dir / "SOURCE-COMMIT.txt",
            f"{previous_source}\n".encode("ascii"),
            0o444,
        )
    _write_package_manifest(package_dir, package_root, previous=previous)
    env_rows = {
        "COMPOSE_PROJECT_NAME": "remote-ops-p2-003",
        "API_IMAGE": CONTROL_IMAGE,
        "GATEWAY_IMAGE": GATEWAY_IMAGE,
        "APP_PROXMOX_API_BASE_URL": "https://proxmox.invalid:8006/api2/json",
        "FE012_21_IMAGE_REVISION": source_commit,
        "FE012_21_PACKAGE_PROVENANCE_FILE": "offline-images/PACKAGE-PROVENANCE.txt",
        "FE012_21_HOST_BACKEND_DATABASE_URL": backend_url,
        "FE012_21_HOST_GATEWAY_DATABASE_URL": gateway_url,
        "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
        "OFFLINE_IMAGE_DIR": "offline-images",
        "APP_DATABASE_URL": "mysql+pymysql://r1_synthetic:never-used@fe01220-mysql:3306/fe01220_test_r1_m1_synthetic",
        "APP_FILE_TRANSFER_DIRECTORY_GID": "1000",
        "APP_CORS_ORIGINS": '["http://localhost"]',
        "GATEWAY_BROWSER_ALLOWED_ORIGINS": '["http://localhost"]',
        "GATEWAY_GUACAMOLE_BROWSER_ORIGIN": "http://localhost",
        "BROWSER_TRANSPORT_MODE": "http",
        "BROWSER_NGINX_TEMPLATE": "remote-ops-p2-003-http.conf.template",
        "BROWSER_NGINX_CONFIG_FILE": "nginx/active-http.conf",
        "API_BIND_PORT": "8010",
        "GATEWAY_BIND_PORT": "8090",
        "GUACAMOLE_BIND_PORT": "8180",
        "FRONTEND_BIND_PORT": "8088",
        "GUACAMOLE_ENTRYPOINT_HOST_PATH": "scripts/guacamole-entrypoint.sh",
        "GUACAMOLE_EXTENSION_JAR_HOST_PATH": "../../extensions/remote-ops-guacamole.jar",
        "GUACAMOLE_EXTENSION_JAR_SHA256": jar_sha,
        "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": "secrets/guac-connection-catalog.json",
        "APP_DB_PASSWORD_FILE": secret_paths["app-db-password"],
        "APP_DB_ROOT_PASSWORD_FILE": secret_paths["app-db-root-password"],
        "APP_GATEWAY_KEY_FILE": secret_paths["app-gateway-key"],
        "APP_CONTROL_KEY_FILE": secret_paths["app-control-key"],
        "APP_EVENT_KEY_FILE": secret_paths["app-event-key"],
        "PROXMOX_API_TOKEN_FILE": secret_paths["proxmox-api-token"],
        "GATEWAY_EXTENSION_KEY_FILE": secret_paths["gateway-extension-key"],
        "GATEWAY_DB_PASSWORD_FILE": secret_paths["gateway-db-password"],
        "GATEWAY_DB_ROOT_PASSWORD_FILE": secret_paths["gateway-db-root-password"],
        "GUAC_DB_PASSWORD_FILE": secret_paths["guac-db-password"],
        "GUAC_DB_ROOT_PASSWORD_FILE": secret_paths["guac-db-root-password"],
        "APP_FEISHU_APP_SECRET_FILE": secret_paths["feishu-app-secret"],
        "APP_FEISHU_BASE_APP_TOKEN_FILE": secret_paths["feishu-base-app-token"],
        "API_TLS_KEY_FILE": "secrets/api-tls.key",
        "API_TLS_CERT_FILE": "secrets/api-tls.crt",
        "API_TLS_CA_FILE": "secrets/api-tls-ca.crt",
        "GATEWAY_TLS_KEY_FILE": "secrets/gateway-tls.key",
        "GATEWAY_TLS_CERT_FILE": "secrets/gateway-tls.crt",
        "GATEWAY_TLS_CA_FILE": "secrets/gateway-tls-ca.crt",
        "PROXMOX_CA_CERT_HOST_PATH": "secrets/proxmox-ca.crt",
        "P2_003_INGRESS_EGRESS_EVIDENCE_FILE": egress_paths["ingress"],
        "P2_003_FEISHU_EGRESS_EVIDENCE_FILE": egress_paths["feishu"],
        "P2_003_RDP_EGRESS_EVIDENCE_FILE": egress_paths["rdp"],
        "P2_003_PROXMOX_EGRESS_EVIDENCE_FILE": egress_paths["proxmox"],
    }
    _write_file(
        package_root / ".env",
        "".join(f"{key}={value}\n" for key, value in env_rows.items()).encode("utf-8"),
        0o600,
    )
    if previous:
        return evidence_dir, package_root, image_ids
    return evidence_dir, package_root, image_ids


def _prepare_profile_b_package_pair(
    context: IsolationContext,
    label: str,
) -> tuple[Path, Path, Path, Path, Path]:
    evidence_dir = context.evidence_dir / "fe01220-r1" / f"{label}-{uuid.uuid4()}"
    _secure_mkdir(evidence_dir)
    private_parent = Path("/run/fe01220-r1-packages")
    private_run_root = private_parent / context.run_id
    _secure_mkdir(private_parent)
    _secure_mkdir(private_run_root)
    pair_root = private_run_root / f"{label}-{uuid.uuid4()}"
    _secure_mkdir(pair_root)
    current_dir = pair_root / "current"
    previous_dir = pair_root / "previous"
    _evidence, current_root, _current_ids = _prepare_profile_b_package(
        context,
        f"{label}-current",
        package_dir=current_dir,
        evidence_dir=evidence_dir,
    )
    _evidence, previous_root, _previous_ids = _prepare_profile_b_package(
        context,
        f"{label}-previous",
        source_commit=LEGACY_R2_SOURCE_SHA,
        previous=True,
        package_dir=previous_dir,
        evidence_dir=evidence_dir,
    )
    return evidence_dir, current_dir, current_root, previous_dir, previous_root


def _regex(pattern: str) -> dict[str, str]:
    return {"regex": pattern}


def _compose_prefix(package_root: Path) -> list[object]:
    return [
        "compose",
        "--project-name",
        "remote-ops-p2-003",
        "--project-directory",
        str(package_root),
        "--env-file",
        str(package_root / ".env"),
        "-f",
        str(package_root / "docker-compose.yml"),
    ]


def _admin_step(
    package_root: Path,
    kind: str,
    *,
    action: str = "disable",
    mode: str = "",
    phase: str | None = None,
    previous: str = "NONE",
    preflight_ok: bool = False,
    api_image_id: str = CONTROL_IMAGE_ID,
    worker_id: str = "NONE",
    worker_env_state: str = "STOPPED",
    reason: str = "WINDOW_END",
    barrier: dict[str, str] | None = None,
    stdout: str = "",
) -> dict[str, object]:
    argv: list[object] = _compose_prefix(package_root) + [
        "--profile",
        "admin",
        "run",
        "--rm",
        "--pull",
        "never",
        "--no-deps",
        "-T",
        "--name",
        _regex(r"remote-ops-p2-003-control-" + UUID_PATTERN),
        "--label",
        "org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control",
        "--label",
        _regex(r"org.opencontainers.image.invocation=" + UUID_PATTERN),
    ]
    if kind != "status":
        phase = phase or ("DRAIN" if kind == "inspect" else "APPLY")
        preflight = str(preflight_ok).lower()
        values = [
            ("REMOTE_OPS_CONTROL_ACTION", action),
            ("REMOTE_OPS_CONTROL_REASON", reason),
            ("REMOTE_OPS_CONTROL_OPERATION_ID", _regex(UUID_PATTERN)),
            ("REMOTE_OPS_CONTROL_REQUEST_HASH", _regex(HEX64_PATTERN)),
            ("REMOTE_OPS_CONTROL_SOURCE_COMMIT", FROZEN_SOURCE_SHA),
            ("REMOTE_OPS_CONTROL_API_IMAGE_DIGEST", api_image_id),
            ("REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID", worker_id),
            ("REMOTE_OPS_CONTROL_WORKER_ENV_STATE", worker_env_state),
            ("REMOTE_OPS_CONTROL_PHASE", phase),
            ("REMOTE_OPS_CONTROL_INVOCATION_ID", _regex(UUID_PATTERN)),
            ("REMOTE_OPS_CONTROL_INPUT_FINGERPRINT", _regex(HEX64_PATTERN)),
            ("REMOTE_OPS_CONTROL_PREFLIGHT_OK", preflight),
            ("REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID", previous),
            (
                "REMOTE_OPS_CONTROL_ATTESTATION_PATH",
                "/run/remote-ops/proxmox-refresh-control-attestation",
            ),
        ]
        for key, value in values:
            argv.extend(
                [
                    "-e",
                    f"{key}={value}"
                    if isinstance(value, str)
                    else _regex(re.escape(key) + "=" + value["regex"]),
                ]
            )
        argv.extend(
            [
                "--volume",
                _regex(
                    r"/run/remote-ops-p2-003-control\."
                    + UUID_PATTERN
                    + r"/proof\.[0-9]+:/run/remote-ops/proxmox-refresh-control-attestation:ro"
                ),
                "--volume",
                f"{LOCK_PATH}:{LOCK_PATH}:ro",
            ]
        )
    argv.extend(["--entrypoint", "/usr/local/bin/remote-ops-runtime-env", "admin-cli"])
    if kind == "status":
        argv.extend(["python", "-m", "app.cli", "proxmox-refresh-control", "status"])
    elif kind == "inspect":
        argv.extend(
            ["python", "-m", "app.cli", "proxmox-refresh-control", "inspect", "--mode", mode]
        )
    else:
        argv.extend(
            [
                "python",
                "-m",
                "app.cli",
                "proxmox-refresh-control",
                action,
                "--reason",
                reason,
            ]
        )
    step: dict[str, object] = {"argv": argv, "exit_code": 0, "stdout": stdout}
    if barrier is not None:
        step["barrier"] = barrier
    return step


def _control_steps(
    package_root: Path,
    action: str,
    *,
    barrier: dict[str, str] | None = None,
    api_image_id: str = CONTROL_IMAGE_ID,
) -> list[dict[str, object]]:
    compose = _compose_prefix(package_root)
    config = {
        "services": {
            "api": {"image": CONTROL_IMAGE},
            "admin-cli": {"image": CONTROL_IMAGE},
        }
    }
    steps: list[dict[str, object]] = [
        {
            "argv": compose + ["config", "--format", "json"],
            "stdout": json.dumps(config, sort_keys=True) + "\n",
        },
        {
            "argv": [
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                CONTROL_IMAGE,
            ],
            "stdout": api_image_id + "\n",
        },
        {
            "argv": [
                "image",
                "inspect",
                "--format",
                '{{index .Config.Labels "org.opencontainers.image.revision"}}',
                CONTROL_IMAGE,
            ],
            "stdout": FROZEN_SOURCE_SHA + "\n",
        },
    ]
    if action == "status":
        steps.append(
            _admin_step(
                package_root,
                "status",
                api_image_id=api_image_id,
                barrier=barrier,
                stdout=(
                    "RESULT: PASS\n"
                    "CODE: STATUS_OK\n"
                    "FENCE_STATE: CONFIRMED_FALSE\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                    "SCHEMA_OK: true\n"
                    "DB_TIME_OK: true\n"
                    "ENABLED: false\n"
                    "TIME_BLOCK: false\n"
                    "OWNER_PRESENT: false\n"
                    "CLAIM_ACTIVE: false\n"
                    "PENDING_PRESENT: false\n"
                    "CIRCUIT_ACTIVE: false\n"
                    "CONSECUTIVE_FAILURES: 0\n"
                    "HEARTBEAT_AGE_SECONDS: NONE\n"
                    "PENDING_DEADLINE_AGE_SECONDS: NONE\n"
                    "LAST_CONTROL_RESULT: NONE\n"
                    "LAST_CONTROL_REASON: NONE\n"
                ),
            )
        )
        return steps

    steps.append(
        {
            "argv": compose + ["ps", "-aq", "proxmox-refresh-worker"],
            "stdout": "",
        }
    )
    if action == "disable":
        steps.append(
            _admin_step(
                package_root,
                "inspect",
                mode="schema",
                api_image_id=api_image_id,
                stdout=(
                    "RESULT: PASS\n"
                    "CODE: CONTROL_SCHEMA_OK\n"
                    "FENCE_STATE: UNKNOWN\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                ),
            )
        )
        steps.append(
            _admin_step(
                package_root,
                "apply",
                api_image_id=api_image_id,
                barrier=barrier,
                stdout=(
                    "RESULT: FAIL\n"
                    "CODE: CONTROL_STATE_UNAVAILABLE\n"
                    "FENCE_STATE: UNKNOWN\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                ),
            )
        )
    return steps


def _contract_compose_json() -> str:
    contracts = {
        "app-migrate": ("api", ["alembic", "upgrade", "head"]),
        "api": ("api", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]),
        "revoke-worker": ("api", ["remote-ops-guacamole-revoke-worker"]),
        "sync-worker": ("api", ["python", "-m", "app.tasks.feishu_sync_scheduler"]),
        "proxmox-refresh-worker": (
            "api",
            ["python", "-m", "app.tasks.proxmox_refresh_scheduler"],
        ),
        "gateway-migrate": ("gateway", ["alembic", "upgrade", "head"]),
        "gateway": ("gateway", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443"]),
        "gateway-worker": ("gateway", ["python", "-m", "app.worker"]),
    }
    services: dict[str, object] = {}
    for name, (family, command) in contracts.items():
        services[name] = {
            "image": CONTROL_IMAGE if family == "api" else GATEWAY_IMAGE,
            "entrypoint": None,
            "command": command,
            "environment": {
                "EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CONTRACT_VERSION": "v1",
                "FE012_21_EVENT_CAPABILITIES": "v1,receipt,manual_hold",
            },
        }
    return json.dumps({"services": services}, sort_keys=True) + "\n"


def _compose_config_text() -> str:
    """Minimal resolved Compose text covering every frozen preflight assertion."""
    return """name: remote-ops-p2-003
services:
  api:
    networks:
      app-db:
        gw_priority: 0
      remote-ops-control:
        gw_priority: 0
      api-ingress:
        gw_priority: 0
      proxmox-egress:
        gw_priority: 100
  gateway:
    networks:
      gateway-db: {}
      remote-ops-control: {}
      guac-extension-control: {}
      gateway-ingress: {}
  sync-worker:
    networks:
      app-db: {}
      feishu-egress: {}
  revoke-worker:
    networks:
      app-db:
        gw_priority: 0
      remote-ops-control:
        gw_priority: 0
      proxmox-egress:
        gw_priority: 100
    secrets:
      - app_db_password
      - app_gateway_key
      - gateway_tls_ca
      - proxmox_api_token
      - proxmox_ca_bundle.crt
  guacamole:
    networks:
      guac-backend: {}
      operator-ingress: {}
      guac-extension-control: {}
  gateway-migrate:
    networks:
      gateway-db: {}
    depends_on:
      gateway-db:
        condition: service_healthy
    secrets:
      - gateway_db_password
      - gateway_key
      - control_key
      - event_key
  guac-schema:
    user: "0:0"
    network_mode: none
networks:
  app-db:
    driver: bridge
    internal: true
  gateway-db:
    driver: bridge
    internal: true
  remote-ops-control:
    driver: bridge
    internal: true
  guac-extension-control:
    driver: bridge
    internal: true
  guac-backend:
    driver: bridge
    internal: true
  api-ingress:
    driver: bridge
    internal: false
    driver_opts:
      com.docker.network.bridge.enable_ip_masquerade: "false"
      com.docker.network.bridge.enable_icc: "false"
  gateway-ingress:
    driver: bridge
    internal: false
    driver_opts:
      com.docker.network.bridge.enable_ip_masquerade: "false"
      com.docker.network.bridge.enable_icc: "false"
  operator-ingress:
    driver: bridge
    internal: false
    driver_opts:
      com.docker.network.bridge.enable_ip_masquerade: "false"
      com.docker.network.bridge.enable_icc: "false"
  feishu-egress:
    driver: bridge
    internal: false
    driver_opts:
      com.docker.network.bridge.enable_ip_masquerade: "true"
      com.docker.network.bridge.enable_icc: "false"
  rdp-egress:
    driver: bridge
    internal: false
    driver_opts:
      com.docker.network.bridge.enable_ip_masquerade: "true"
      com.docker.network.bridge.enable_icc: "false"
  proxmox-egress:
    driver: bridge
    internal: false
    driver_opts:
      com.docker.network.bridge.enable_ip_masquerade: "true"
      com.docker.network.bridge.enable_icc: "false"
"""


def _preflight_compose_prefix(package_root: Path) -> list[object]:
    return [
        "compose",
        "--project-directory",
        str(package_root),
        "--env-file",
        str(package_root / ".env"),
        "--file",
        str(package_root / "docker-compose.yml"),
    ]


def _ubuntu_preflight_compose_prefix(package_root: Path) -> list[object]:
    return [
        "compose",
        "--project-directory",
        str(package_root),
        "--env-file",
        str(package_root / ".env"),
        "-f",
        str(package_root / "docker-compose.yml"),
    ]


def _validate_compose_prefix(package_root: Path) -> list[object]:
    return [
        "compose",
        "--project-directory",
        str(package_root),
        "--project-name",
        "remote-ops-p2-003",
        "--env-file",
        str(package_root / ".env"),
        "-f",
        str(package_root / "docker-compose.yml"),
    ]


def _profile_b_preflight_steps(package_root: Path) -> list[dict[str, object]]:
    """Strict static Docker replies for real host-only SQLAlchemy checks."""
    host_compose = _preflight_compose_prefix(package_root)
    steps: list[dict[str, object]] = []
    for _role in ("backend", "gateway"):
        steps.extend(
            [
                {"argv": ["compose", "version"], "stdout": "Docker Compose version v2.40.3\n"},
                {
                    "argv": host_compose + ["config", "--format", "json"],
                    "stdout": _contract_compose_json(),
                },
            ]
        )
    preflight_compose = _ubuntu_preflight_compose_prefix(package_root)
    steps.extend(
        [
            {"argv": ["compose", "version"], "stdout": "Docker Compose version v2.40.3\n"},
            {"argv": preflight_compose + ["config", "--quiet"]},
            {"argv": preflight_compose + ["config"], "stdout": _compose_config_text()},
        ]
    )
    return steps


def _profile_b_host_preflight_steps(package_root: Path) -> list[dict[str, object]]:
    """Rollback current-package entry invokes only the two host schema checks."""
    host_compose = _preflight_compose_prefix(package_root)
    steps: list[dict[str, object]] = []
    for _role in ("backend", "gateway"):
        steps.extend(
            [
                {"argv": ["compose", "version"], "stdout": "Docker Compose version v2.40.3\n"},
                {
                    "argv": host_compose + ["config", "--format", "json"],
                    "stdout": _contract_compose_json(),
                },
            ]
        )
    return steps


def _manifest_image_entries(package_root: Path) -> list[dict[str, str]]:
    try:
        entries = json.loads(
            (package_root / "offline-images" / "MANIFEST.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        pytest.fail("HARNESS_BLOCKED: synthetic image manifest is unreadable")
    if not isinstance(entries, list) or len(entries) != 6:
        pytest.fail("HARNESS_BLOCKED: synthetic image manifest must contain six entries")
    return entries


def _loaded_image_inspection_steps(package_root: Path) -> list[dict[str, object]]:
    source_commit = (
        (package_root / "offline-images" / "SOURCE-COMMIT.txt").read_text(encoding="ascii").strip()
    )
    steps: list[dict[str, object]] = []
    for entry in _manifest_image_entries(package_root):
        image = entry["image"]
        image_id = entry["image_id"]
        for format_string, output in (
            ("{{.Id}}", image_id),
            ("{{.Architecture}}", "amd64"),
            ("{{.Os}}", "linux"),
        ):
            steps.append(
                {
                    "argv": ["image", "inspect", "-f", format_string, image],
                    "stdout": output + "\n",
                }
            )
        if image.startswith("remote-ops/"):
            for format_string, output in (
                ('{{index .Config.Labels "org.opencontainers.image.revision"}}', source_commit),
                ('{{index .Config.Labels "com.remoteops.build.mode"}}', "online"),
                ("{{range .RepoTags}}{{println .}}{{end}}", image + "\n"),
            ):
                steps.append(
                    {
                        "argv": ["image", "inspect", "-f", format_string, image],
                        "stdout": output if output.endswith("\n") else output + "\n",
                    }
                )
    return steps


def _docker_load_steps(
    package_root: Path,
    *,
    fail_at_first: bool = False,
) -> list[dict[str, object]]:
    steps: list[dict[str, object]] = []
    archives = sorted((package_root / "offline-images").glob("*.tar"))
    if len(archives) != 6:
        pytest.fail("HARNESS_BLOCKED: synthetic package archive set is incomplete")
    for index, archive in enumerate(archives):
        step: dict[str, object] = {"argv": ["load", "--input", str(archive)]}
        if fail_at_first and index == 0:
            step["exit_code"] = 1
            step["stderr"] = "R1 synthetic Docker load failure\n"
            steps.append(step)
            break
        steps.append(step)
    return steps


def _compose_up_step(package_root: Path, *, guarded: bool, exit_code: int = 0) -> dict[str, object]:
    argv = _compose_prefix(package_root) + ["up", "-d", "--no-build", "--remove-orphans"]
    if guarded:
        argv = [
            "compose",
            "--project-name",
            "remote-ops-p2-003",
            "--project-directory",
            str(package_root),
            "--env-file",
            str(package_root / ".env"),
            "-f",
            str(package_root / "docker-compose.yml"),
            "up",
            "-d",
            "--no-build",
            "--remove-orphans",
        ]
    step: dict[str, object] = {"argv": argv, "exit_code": exit_code}
    if exit_code:
        step["stderr"] = "R1 synthetic Compose up failure\n"
    return step


def _l5_entrypoint_plan(package_root: Path, action: str) -> list[dict[str, object]]:
    steps = _profile_b_preflight_steps(package_root)
    if action in {"load-images", "deploy"}:
        steps.extend(_docker_load_steps(package_root))
        steps.extend(_loaded_image_inspection_steps(package_root))
        if action == "deploy":
            steps.append(_compose_up_step(package_root, guarded=True))
        return steps
    if action == "validate":
        steps.extend(_loaded_image_inspection_steps(package_root))
        compose = _validate_compose_prefix(package_root)
        steps.extend(
            [
                {"argv": compose + ["config", "--quiet"]},
                {
                    "argv": compose + ["ps", "-a"],
                    "exit_code": 1,
                    "stderr": "R1 synthetic validation runtime listing failure\n",
                },
            ]
        )
        return steps
    pytest.fail("HARNESS_FAILURE: unknown L5 entrypoint matrix action")


def _ubuntu_validate_docker_steps(
    package_root: Path,
    *,
    loaded_image_barrier: dict[str, str] | None = None,
) -> list[dict[str, object]]:
    """Static responses for every Docker call in the unchanged runtime validator."""
    steps = _loaded_image_inspection_steps(package_root)
    if loaded_image_barrier is not None:
        steps[0]["barrier"] = loaded_image_barrier
    compose = _validate_compose_prefix(package_root)

    def add(argv: list[object], *, stdout: str = "", **extra: object) -> None:
        step: dict[str, object] = {"argv": argv}
        if stdout:
            step["stdout"] = stdout
        step.update(extra)
        steps.append(step)

    services = (
        "app-mysql",
        "app-migrate",
        "api",
        "sync-worker",
        "revoke-worker",
        "gateway-db",
        "gateway-migrate",
        "gateway",
        "gateway-worker",
        "guac-db",
        "guac-schema",
        "guac-db-init",
        "guacd",
        "guacamole",
    )
    service_ids = {service: f"{index:064x}" for index, service in enumerate(services, start=1)}
    service_networks = {
        "app-mysql": ("app-db",),
        "app-migrate": ("app-db",),
        "api": ("app-db", "api-ingress", "proxmox-egress", "remote-ops-control"),
        "sync-worker": ("app-db", "feishu-egress"),
        "revoke-worker": ("app-db", "proxmox-egress", "remote-ops-control"),
        "gateway-db": ("gateway-db",),
        "gateway-migrate": ("gateway-db",),
        "gateway": (
            "gateway-db",
            "gateway-ingress",
            "guac-extension-control",
            "remote-ops-control",
        ),
        "gateway-worker": ("gateway-db", "remote-ops-control"),
        "guac-db": ("guac-backend",),
        "guac-schema": (),
        "guac-db-init": ("guac-backend",),
        "guacd": ("guac-backend", "rdp-egress"),
        "guacamole": ("guac-backend", "guac-extension-control", "operator-ingress"),
    }
    project_name = "remote-ops-p2-003"

    def container_id(service: str) -> str:
        container = service_ids[service]
        add(compose + ["ps", "-aq", service], stdout=f"{container}\n")
        return container

    def inspect(template: str, container: str, output: str = "") -> None:
        add(["inspect", "-f", template, container], stdout=output)

    add(compose + ["config", "--quiet"])
    add(compose + ["ps", "-a"])

    all_services = list(services)
    running_services = (
        "app-mysql",
        "api",
        "sync-worker",
        "revoke-worker",
        "gateway-db",
        "gateway",
        "gateway-worker",
        "guac-db",
        "guacd",
        "guacamole",
    )
    one_shot_services = ("app-migrate", "gateway-migrate", "guac-schema", "guac-db-init")
    for service in all_services:
        container_id(service)
    for service in running_services:
        container = container_id(service)
        inspect("{{.State.Running}}", container, "true\n")
    for service in one_shot_services:
        container = container_id(service)
        inspect("{{.State.Running}}", container, "false\n")
        inspect("{{.State.Status}}", container, "exited\n")
        inspect("{{.State.ExitCode}}", container, "0\n")
    for service in running_services:
        container = container_id(service)
        inspect(
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
            container,
            "healthy\n",
        )
    for service in ("app-mysql", "api", "gateway-db", "gateway", "guac-db"):
        container = container_id(service)
        inspect(
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
            container,
            "healthy\n",
        )

    schema_id = container_id("guac-schema")
    inspect("{{.HostConfig.NetworkMode}}", schema_id, "none\n")
    inspect(
        '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\\n" $name}}{{end}}',
        schema_id,
    )
    schema_volume = f"{project_name}_guac-schema"
    inspect(
        '{{range .Mounts}}{{if eq .Destination "/schema"}}{{.Name}}{{end}}{{end}}',
        schema_id,
        schema_volume + "\n",
    )
    schema_mount = schema_volume + ":/schema:ro"
    schema_check = [
        "run",
        "--rm",
        "--network",
        "none",
        "-v",
        schema_mount,
        "--entrypoint",
        "sh",
        "guacamole/guacamole:1.6.0",
        "-ec",
        "test -s /schema/initdb.sql",
    ]
    add(schema_check)
    add(["start", "-a", schema_id])
    restarted_schema_id = container_id("guac-schema")
    inspect("{{.State.Running}}", restarted_schema_id, "false\n")
    inspect("{{.State.Status}}", restarted_schema_id, "exited\n")
    inspect("{{.State.ExitCode}}", restarted_schema_id, "0\n")
    add(schema_check)

    network_names_template = (
        '{{range $name, $value := .NetworkSettings.Networks}}{{printf "%s\\n" $name}}{{end}}'
    )
    network_label_template = '{{index .Labels "com.docker.compose.project"}}'

    def network_suffixes(service: str) -> None:
        container = container_id(service)
        names = sorted(f"{project_name}_{key}" for key in service_networks[service])
        add(
            ["inspect", "-f", network_names_template, container],
            stdout="".join(f"{name}\n" for name in names),
        )
        for name in names:
            add(
                ["network", "inspect", "-f", network_label_template, name],
                stdout=project_name + "\n",
            )

    for service in (
        "app-mysql",
        "app-migrate",
        "api",
        "sync-worker",
        "revoke-worker",
        "gateway-db",
        "gateway-migrate",
        "gateway",
        "gateway-worker",
        "guac-db",
        "guac-db-init",
        "guacd",
        "guacamole",
    ):
        network_suffixes(service)

    def network_name(key: str) -> str:
        name = f"{project_name}_{key}"
        add(
            [
                "network",
                "ls",
                "--filter",
                f"label=com.docker.compose.project={project_name}",
                "--filter",
                f"label=com.docker.compose.network={key}",
                "--format",
                "{{.Name}}",
            ],
            stdout=name + "\n",
        )
        return name

    def network_inspect(template: str, name: str, output: str) -> None:
        add(["network", "inspect", "-f", template, name], stdout=output + "\n")

    for key in (
        "app-db",
        "gateway-db",
        "remote-ops-control",
        "guac-extension-control",
        "guac-backend",
    ):
        name = network_name(key)
        network_inspect("{{.Internal}}", name, "true")
        network_inspect("{{.Driver}}", name, "bridge")

    extension_network = network_name("guac-extension-control")
    extension_members = sorted((service_ids["gateway"], service_ids["guacamole"]))
    add(
        [
            "network",
            "inspect",
            "-f",
            '{{range $id, $container := .Containers}}{{printf "%s\\n" $id}}{{end}}',
            extension_network,
        ],
        stdout="".join(f"{container}\n" for container in extension_members),
    )
    gateway_id = container_id("gateway")
    guacamole_id = container_id("guacamole")
    api_id = container_id("api")

    def ingress_network(key: str, container: str) -> None:
        name = network_name(key)
        network_inspect("{{.Internal}}", name, "false")
        network_inspect("{{.Driver}}", name, "bridge")
        for option in (
            "com.docker.network.bridge.enable_ip_masquerade",
            "com.docker.network.bridge.enable_icc",
        ):
            network_inspect(f'{{{{index .Options "{option}"}}}}', name, "false")
        add(
            [
                "network",
                "inspect",
                "-f",
                '{{range $id, $container := .Containers}}{{printf "%s\\n" $id}}{{end}}',
                name,
            ],
            stdout=container + "\n",
        )

    ingress_network("api-ingress", api_id)
    ingress_network("gateway-ingress", gateway_id)
    ingress_network("operator-ingress", guacamole_id)

    def controlled_egress_network(
        key: str,
        members: tuple[str, ...],
    ) -> None:
        name = network_name(key)
        network_inspect("{{.Internal}}", name, "false")
        network_inspect("{{.Driver}}", name, "bridge")
        network_inspect(
            '{{index .Options "com.docker.network.bridge.enable_ip_masquerade"}}',
            name,
            "true",
        )
        network_inspect(
            '{{index .Options "com.docker.network.bridge.enable_icc"}}',
            name,
            "false",
        )
        add(
            [
                "network",
                "inspect",
                "-f",
                '{{range $id, $container := .Containers}}{{printf "%s\\n" $id}}{{end}}',
                name,
            ],
            stdout="".join(f"{container}\n" for container in sorted(members)),
        )

    sync_worker_id = container_id("sync-worker")
    guacd_id = container_id("guacd")
    api_id = container_id("api")
    revoke_worker_id = container_id("revoke-worker")
    controlled_egress_network("feishu-egress", (sync_worker_id,))
    controlled_egress_network("rdp-egress", (guacd_id,))
    controlled_egress_network("proxmox-egress", (api_id, revoke_worker_id))

    manifest_ids = {
        entry["image"]: entry["image_id"] for entry in _manifest_image_entries(package_root)
    }
    source_commit = (
        package_root.joinpath("offline-images", "SOURCE-COMMIT.txt")
        .read_text(encoding="ascii")
        .strip()
    )
    runtime_container_ids = {"api": api_id, "gateway": gateway_id}
    for service, image_key in (("api", "API_IMAGE"), ("gateway", "GATEWAY_IMAGE")):
        container = runtime_container_ids[service]
        image_ref = next(
            line.partition("=")[2]
            for line in package_root.joinpath(".env").read_text(encoding="utf-8").splitlines()
            if line.partition("=")[0] == image_key
        )
        inspect("{{.Image}}", container, manifest_ids[image_ref] + "\n")
        inspect(
            '{{index .Config.Labels "org.opencontainers.image.revision"}}',
            container,
            source_commit + "\n",
        )

    proxmox_network = network_name("proxmox-egress")
    gateway_ip = "10.30.0.1"
    route_hex = "01001e0a"
    route_python = (
        "import ipaddress,sys; raw=sys.argv[1]; "
        'print(ipaddress.IPv4Address(int.from_bytes(bytes.fromhex(raw), "little")))'
    )
    route_awk = 'awk \'$2 == "00000000" && $3 != "00000000" {print $3; exit}\' /proc/net/route'
    for container in (api_id, revoke_worker_id):
        gateway_template = (
            "{{range $name, $network := .NetworkSettings.Networks}}"
            + '{{if eq $name "'
            + proxmox_network
            + '"}}'
            + "{{$network.Gateway}}{{end}}{{end}}"
        )
        inspect(gateway_template, container, gateway_ip + "\n")
        add(["exec", container, "sh", "-ec", route_awk], stdout=route_hex + "\n")
        add(
            ["exec", container, "python", "-c", route_python, route_hex],
            stdout=gateway_ip + "\n",
        )
    for service in ("api", "revoke-worker"):
        container = api_id if service == "api" else revoke_worker_id
        add(["exec", "--user", "0", "-i", container, "python", "-"])

    guacamole_id = container_id("guacamole")
    secret_dir = "/tmp/remote-ops-guacamole-secrets.synthetic"
    add(
        [
            "exec",
            "--user",
            "0",
            guacamole_id,
            "sh",
            "-ec",
            _regex(r"(?s)(?=.*find /tmp)(?=.*remote-ops-guacamole-secrets).*"),
        ],
        stdout="1\n",
    )
    add(
        [
            "exec",
            "--user",
            "0",
            guacamole_id,
            "sh",
            "-ec",
            _regex(r"(?s)(?=.*find /tmp)(?=.*remote-ops-guacamole-secrets).*"),
        ],
        stdout=secret_dir + "\n",
    )
    add(
        [
            "exec",
            "--user",
            "0",
            guacamole_id,
            "sh",
            "-ec",
            _regex(r"(?s)(?=.*set -eu)(?=.*stat -c)(?=.*connection_catalog).*"),
            "sh",
            secret_dir,
        ]
    )
    add(
        [
            "exec",
            "--user",
            "guacamole",
            guacamole_id,
            "sh",
            "-ec",
            _regex(r"(?s)(?=.*find /tmp)(?=.*test -r).*"),
        ]
    )

    inspect(
        "{{range .Config.Env}}{{println .}}{{end}}",
        guacamole_id,
        "REMOTE_OPS_TRANSFER_GID=1000\n",
    )
    transfer_group = "transfer:x:1000:\n"
    add(
        ["exec", "--user", "0", guacamole_id, "getent", "group", "1000"],
        stdout=transfer_group,
    )
    java_probe = _regex(
        r"(?s)(?=.*java_pid=)(?=.*org\.apache\.catalina\.startup\.Bootstrap)"
        r"(?=.*Uid:)(?=.*Gid:)(?=.*Groups:).*"
    )
    add(
        ["exec", "--user", "0", guacamole_id, "sh", "-ec", java_probe],
        stdout="123|1001|1001|1001 1000\n",
    )
    inspect("{{.Config.User}}", guacamole_id, "0:0\n")
    inspect("{{json .HostConfig.GroupAdd}}", guacamole_id, '["1000"]\n')
    transfer_volume = f"{project_name}_p2-003-transfer"
    transfer_mount_template = (
        '{{range .Mounts}}{{if eq .Destination "/transfer"}}'
        "{{.Name}}|{{.Type}}|{{.RW}}{{end}}{{end}}"
    )
    inspect(
        '{{range .Mounts}}{{if eq .Destination "/transfer"}}{{.Name}}{{end}}{{end}}',
        guacd_id,
        transfer_volume + "\n",
    )
    for service, writable in (
        ("api", "true"),
        ("revoke-worker", "true"),
        ("guacd", "true"),
        ("guacamole", "false"),
    ):
        container = container_id(service)
        inspect(
            transfer_mount_template,
            container,
            f"{transfer_volume}|volume|{writable}\n",
        )
    add(
        ["exec", "--user", "0", guacamole_id, "getent", "group", "1000"],
        stdout=transfer_group,
    )
    transfer_probe = _regex(
        r"(?s)(?=.*mktemp -d)(?=.*runuser --user guacamole)"
        r"(?=.*--supp-group).*"
    )
    add(
        [
            "exec",
            "--user",
            "0",
            guacamole_id,
            "sh",
            "-ec",
            transfer_probe,
            "sh",
            "1000",
            "transfer",
        ]
    )
    add(["exec", sync_worker_id, "test", "-x", "/usr/local/bin/remote-ops-runtime-env"])
    add(
        [
            "exec",
            sync_worker_id,
            "/usr/local/bin/remote-ops-runtime-env",
            "python",
            "-c",
            'import os,sys; value=os.environ.get("APP_DATABASE_URL", ""); '
            'sys.exit(0 if value.startswith("mysql+pymysql://") else 1)',
        ]
    )

    port_bindings_template = (
        "{{range $port, $bindings := .HostConfig.PortBindings}}"
        "{{range $binding := $bindings}}{{if $binding.HostPort}}"
        '{{printf "%s|%s|%s\\n" $port $binding.HostIp $binding.HostPort}}'
        "{{end}}{{end}}{{end}}"
    )
    for service in ("app-mysql", "gateway-db", "guac-db", "guacd"):
        inspect(port_bindings_template, container_id(service))
    for service, container_port, host_port in (
        ("api", "8443", "8010"),
        ("gateway", "8443", "8090"),
        ("guacamole", "8080", "8180"),
    ):
        inspect(
            port_bindings_template,
            container_id(service),
            f"{container_port}/tcp|127.0.0.1|{host_port}\n",
        )
        add(
            compose + ["port", service, container_port],
            stdout=f"127.0.0.1:{host_port}\n",
        )
    return steps


def _rollback_compose_prefix(package_root: Path) -> list[object]:
    return [
        "compose",
        "--project-directory",
        str(package_root),
        "--env-file",
        str(package_root / ".env"),
        "-f",
        str(package_root / "docker-compose.yml"),
    ]


def _l5_rollback_plan(
    current_root: Path,
    previous_root: Path,
    *,
    failure_case: str,
) -> list[dict[str, object]]:
    steps = _profile_b_host_preflight_steps(current_root)
    current_compose = _rollback_compose_prefix(current_root)
    kill_switch: dict[str, object] = {
        "argv": current_compose
        + [
            "--profile",
            "admin",
            "run",
            "--rm",
            "--no-deps",
            "--pull",
            "never",
            "-T",
            "admin-cli",
            "python",
            "-m",
            "app.cli",
            "file-transfer-kill-switch",
            "--enabled",
        ]
    }
    if failure_case == "rollback-kill-switch":
        kill_switch.update(exit_code=1, stderr="R1 synthetic kill-switch failure\n")
        steps.append(kill_switch)
        return steps
    steps.append(kill_switch)
    down: dict[str, object] = {"argv": current_compose + ["down", "--remove-orphans"]}
    if failure_case == "rollback-down":
        down.update(exit_code=1, stderr="R1 synthetic Compose down failure\n")
        steps.append(down)
        return steps
    steps.append(down)

    steps.extend(_profile_b_preflight_steps(previous_root))
    if failure_case == "rollback-nested-deploy-load":
        steps.extend(_docker_load_steps(previous_root, fail_at_first=True))
        return steps
    steps.extend(_docker_load_steps(previous_root))
    steps.extend(_loaded_image_inspection_steps(previous_root))
    steps.append(
        _compose_up_step(
            previous_root,
            guarded=True,
            exit_code=1 if failure_case == "rollback-nested-deploy-up" else 0,
        )
    )
    if failure_case == "rollback-nested-deploy-up":
        return steps

    steps.extend(_profile_b_preflight_steps(previous_root))
    status_compose = _compose_prefix(previous_root)
    steps.append(
        {
            "argv": status_compose + ["ps", "-a"],
            "exit_code": 1 if failure_case == "rollback-nested-status" else 0,
            "stderr": (
                "R1 synthetic nested status failure\n"
                if failure_case == "rollback-nested-status"
                else ""
            ),
        }
    )
    if failure_case == "rollback-nested-status":
        return steps

    steps.extend(_profile_b_preflight_steps(previous_root))
    steps.extend(_loaded_image_inspection_steps(previous_root))
    validate_compose = _validate_compose_prefix(previous_root)
    steps.extend(
        [
            {"argv": validate_compose + ["config", "--quiet"]},
            {
                "argv": validate_compose + ["ps", "-a"],
                "exit_code": 1,
                "stderr": "R1 synthetic nested validation failure\n",
            },
        ]
    )
    return steps


def _l5_rollback_success_plan(
    current_root: Path,
    previous_root: Path,
    *,
    barriers: dict[str, dict[str, str]],
) -> list[dict[str, object]]:
    """Drive rollback through previous-package deploy, status, and full validation."""
    steps = _profile_b_host_preflight_steps(current_root)
    current_compose = _rollback_compose_prefix(current_root)
    steps.append(
        {
            "argv": current_compose
            + [
                "--profile",
                "admin",
                "run",
                "--rm",
                "--no-deps",
                "--pull",
                "never",
                "-T",
                "admin-cli",
                "python",
                "-m",
                "app.cli",
                "file-transfer-kill-switch",
                "--enabled",
            ]
        }
    )
    steps.append({"argv": current_compose + ["down", "--remove-orphans"]})

    steps.extend(_profile_b_preflight_steps(previous_root))
    nested_loads = _docker_load_steps(previous_root)
    nested_loads[0]["barrier"] = barriers["deploy"]
    steps.extend(nested_loads)
    steps.extend(_loaded_image_inspection_steps(previous_root))
    steps.append(_compose_up_step(previous_root, guarded=True))

    steps.extend(_profile_b_preflight_steps(previous_root))
    status_step: dict[str, object] = {
        "argv": _compose_prefix(previous_root) + ["ps", "-a"],
        "barrier": barriers["status"],
    }
    steps.append(status_step)

    steps.extend(_profile_b_preflight_steps(previous_root))
    steps.extend(
        _ubuntu_validate_docker_steps(
            previous_root,
            loaded_image_barrier=barriers["validate"],
        )
    )
    compose = _compose_prefix(previous_root)
    cleanup = compose + [
        "--profile",
        "validation",
        "rm",
        "-sf",
        "p2-003e-empty-validator",
        "p2-003e-empty-mysql",
    ]
    steps.extend(
        [
            {
                "argv": cleanup,
            },
            {
                "argv": compose
                + [
                    "--profile",
                    "validation",
                    "up",
                    "-d",
                    "--pull",
                    "never",
                    "--no-build",
                    "--no-deps",
                    "--wait",
                    "--wait-timeout",
                    "120",
                    "p2-003e-empty-mysql",
                ]
            },
            {
                "argv": compose
                + [
                    "--profile",
                    "validation",
                    "run",
                    "--rm",
                    "--no-deps",
                    "--pull",
                    "never",
                    "p2-003e-empty-validator",
                ]
            },
            {
                "argv": cleanup,
            },
        ]
    )
    return steps


def _install_docker_plan(context: IsolationContext, steps: list[dict[str, object]]) -> None:
    DOCKER_PLAN_PATH.write_text(
        json.dumps({"schema": PLAN_SCHEMA, "steps": steps}, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    DOCKER_PLAN_PATH.chmod(0o600)
    for path in (
        DOCKER_PLAN_PATH.with_suffix(DOCKER_PLAN_PATH.suffix + ".state"),
        DOCKER_PLAN_PATH.with_suffix(DOCKER_PLAN_PATH.suffix + ".lock"),
        DOCKER_TRACE_PATH,
    ):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)


def _process_environment(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    environment = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "LANG": "C.UTF-8",
        "LC_ALL": "C",
        "FE01220_R1_DOCKER_PLAN": str(DOCKER_PLAN_PATH),
        "FE01220_R1_DOCKER_TRACE": str(DOCKER_TRACE_PATH),
    }
    if extra_env:
        environment.update(extra_env)
    return environment


def _read_trace() -> list[dict[str, object]]:
    if not DOCKER_TRACE_PATH.exists():
        return []
    rows = []
    for line in DOCKER_TRACE_PATH.read_text(encoding="utf-8").splitlines():
        if line:
            rows.append(json.loads(line))
    return rows


def _start_script(
    script: Path,
    args: list[str],
    package_root: Path,
    *,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen[str]:
    return subprocess.Popen(
        ["bash", str(script), *args],
        cwd=package_root,
        env=_process_environment(extra_env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
        close_fds=True,
    )


def _finish_process(process: subprocess.Popen[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate(timeout=5)
        pytest.fail(
            "HARNESS_FAILURE: controlled Bash entrypoint exceeded its production deadline "
            "plus cleanup margin"
        )
    return int(process.returncode or 0), output


def _remaining_deadline(started_at: float, budget_seconds: float) -> float:
    remaining = started_at + budget_seconds - time.monotonic()
    if remaining <= 0:
        pytest.fail("HARNESS_FAILURE: production deadline plus cleanup margin elapsed")
    return remaining


def _read_proc_stat(pid: int) -> dict[str, int | str] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        close = raw.rfind(")")
        fields = raw[close + 2 :].split()
        return {
            "state": fields[0],
            "ppid": int(fields[1]),
            "pgid": int(fields[2]),
            "sid": int(fields[3]),
            "starttime": int(fields[19]),
        }
    except (OSError, ValueError, IndexError):
        return None


def _descendant_records(root_pid: int) -> list[dict[str, object]]:
    parent_by_pid: dict[int, int] = {}
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        info = _read_proc_stat(int(item.name))
        if info is not None:
            parent_by_pid[int(item.name)] = info["ppid"]
    pids = {root_pid}
    changed = True
    while changed:
        changed = False
        for pid, parent in parent_by_pid.items():
            if parent in pids and pid not in pids:
                pids.add(pid)
                changed = True
    records: list[dict[str, object]] = []
    for pid in sorted(pids):
        info = _read_proc_stat(pid)
        if info is None:
            continue
        role = "bash" if pid == root_pid else "child"
        try:
            command_line = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            command_line = []
        if (
            any(b"proxmox-refresh-control.sh" in value for value in command_line)
            and str(root_pid).encode() in command_line
        ):
            role = "control-python"
        if any(b"/usr/local/bin/docker" in value for value in command_line):
            role = "docker-adapter"
        records.append({"pid": pid, **info, "role": role})
    return records


def _current_process_record(
    pid: int, *, expected_starttime: int | None = None
) -> dict[str, object] | None:
    info = _read_proc_stat(pid)
    if info is None:
        return None
    if expected_starttime is not None and info["starttime"] != expected_starttime:
        pytest.fail("HARNESS_FAILURE: registered PID was reused; refusing to signal it")
    return {"pid": pid, **info}


def _assert_registered_process_identity(
    record: dict[str, object],
) -> dict[str, object] | None:
    current = _current_process_record(
        int(record["pid"]),
        expected_starttime=int(record["starttime"]),
    )
    if current is None:
        return None
    for field in ("pgid", "sid"):
        if current[field] != record[field]:
            pytest.fail("HARNESS_FAILURE: registered process group or session changed")
    expected_ppid = int(record.get("expected_ppid", record["ppid"]))
    if current["ppid"] != expected_ppid:
        if current["ppid"] == 1:
            # The verified private-PID container init may adopt the exact orphan.
            record["expected_ppid"] = 1
        else:
            pytest.fail("HARNESS_FAILURE: registered process parent changed unexpectedly")
    return current


def _wait_process_quiescence(
    record: dict[str, object],
    *,
    timeout: float,
    owned_process: subprocess.Popen[str] | None = None,
) -> str:
    """Wait for an exact process generation to be reaped, never by process group."""
    pid = int(record["pid"])
    deadline = time.monotonic() + timeout
    saw_zombie = False
    while True:
        if owned_process is not None and owned_process.pid == pid:
            owned_process.poll()
        current = _assert_registered_process_identity(record)
        if current is None:
            return "GONE"
        if current["state"] == "Z":
            saw_zombie = True
        if time.monotonic() >= deadline:
            return "ZOMBIE" if saw_zombie else "ACTIVE"
        time.sleep(0.02)


def _signal_exact_process(
    record: dict[str, object],
    signum: int,
    *,
    owned_process: subprocess.Popen[str] | None = None,
    timeout: float = 5,
    after_signal: Callable[[int], None] | None = None,
) -> dict[str, object]:
    """Signal one recorded PID only after its start time still matches."""
    if signum not in {signal.SIGTERM, signal.SIGKILL}:
        pytest.fail("HARNESS_FAILURE: unsupported process cleanup signal")
    pid = int(record["pid"])
    current = _assert_registered_process_identity(record)
    if current is None:
        return {"signal": signal.Signals(signum).name, "already_gone": True, "escalated": False}
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        return {"signal": signal.Signals(signum).name, "already_gone": True, "escalated": False}
    if after_signal is not None:
        try:
            after_signal(signum)
        except Exception:
            pytest.fail("HARNESS_FAILURE: immediate post-signal evidence could not be written")
    outcome = _wait_process_quiescence(
        record,
        timeout=timeout,
        owned_process=owned_process,
    )
    if outcome == "GONE":
        return {"signal": signal.Signals(signum).name, "already_gone": False, "escalated": False}
    if outcome == "ZOMBIE":
        pytest.fail(
            "HARNESS_FAILURE: the owning parent or isolated PID 1 did not reap a terminated "
            "child within five seconds"
        )
    if signum == signal.SIGTERM:
        current = _assert_registered_process_identity(record)
        if current is None:
            return {"signal": "SIGTERM", "already_gone": False, "escalated": False}
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return {"signal": "SIGTERM", "already_gone": False, "escalated": True}
        if after_signal is not None:
            try:
                after_signal(signal.SIGKILL)
            except Exception:
                pytest.fail("HARNESS_FAILURE: immediate post-signal evidence could not be written")
        outcome = _wait_process_quiescence(
            record,
            timeout=timeout,
            owned_process=owned_process,
        )
        if outcome == "GONE":
            return {"signal": "SIGTERM", "already_gone": False, "escalated": True}
        if outcome == "ZOMBIE":
            pytest.fail(
                "HARNESS_FAILURE: the owning parent or isolated PID 1 did not reap the "
                "SIGKILLed child within five seconds"
            )
    pytest.fail("HARNESS_FAILURE: exact registered process survived bounded cleanup")


def _process_cleanup_plan(
    registered: list[dict[str, object]],
    current: list[dict[str, object]],
    *,
    root_pid: int,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    """Keep all exact PID generations, and separate unknown/reused identities."""
    registered_by_identity: dict[tuple[int, int], dict[str, object]] = {}
    registered_starttimes: dict[int, set[int]] = {}
    for row in registered:
        pid, starttime = int(row["pid"]), int(row["starttime"])
        registered_by_identity.setdefault((pid, starttime), row)
        registered_starttimes.setdefault(pid, set()).add(starttime)
    current_by_pid = {int(row["pid"]): row for row in current}
    registered_identities = set(registered_by_identity)
    unknown = [
        row
        for row in current
        if (int(row["pid"]), int(row["starttime"])) not in registered_identities
    ]
    reused = [
        row
        for row in current
        if int(row["pid"]) in registered_starttimes
        and int(row["starttime"]) not in registered_starttimes[int(row["pid"])]
    ]
    ambiguous_pids = {
        pid for pid, starttimes in registered_starttimes.items() if len(starttimes) > 1
    }
    reused.extend(row for row in current if int(row["pid"]) in ambiguous_pids)

    signalable: list[dict[str, object]] = []
    for (pid, starttime), row in registered_by_identity.items():
        live = current_by_pid.get(pid)
        if pid in ambiguous_pids or (live is not None and int(live["starttime"]) != starttime):
            continue
        signalable.append(row)

    def depth(row: dict[str, object]) -> int:
        current_row = current_by_pid.get(int(row["pid"]), row)
        parent = int(current_row.get("ppid", -1))
        seen = {int(row["pid"])}
        result = 0
        while parent in current_by_pid and parent not in seen:
            seen.add(parent)
            result += 1
            parent = int(current_by_pid[parent].get("ppid", -1))
        return result

    signalable.sort(
        key=lambda row: (
            int(row["pid"]) == root_pid,
            -depth(row),
            int(row["pid"]),
            int(row["starttime"]),
        )
    )
    return signalable, unknown, reused


def _l3_process_ledgers(
    observed_records: list[dict[str, object]],
    owned_records: list[dict[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Retain the complete pre-signal tree separately from exact owned PIDs."""
    observed = [dict(row) for row in observed_records]
    observed_identities = {(int(row["pid"]), int(row["starttime"])) for row in observed}
    for row in owned_records:
        identity = (int(row["pid"]), int(row["starttime"]))
        if identity not in observed_identities:
            observed.append(dict(row))
            observed_identities.add(identity)
    return [dict(row) for row in owned_records], observed


def _unowned_observed_processes(
    observed: list[dict[str, object]],
    owned: list[dict[str, object]],
) -> list[dict[str, object]]:
    owned_identities = {(int(row["pid"]), int(row["starttime"])) for row in owned}
    return [
        dict(row)
        for row in observed
        if (int(row["pid"]), int(row["starttime"])) not in owned_identities
    ]


def _merge_observed_unknown_processes(
    current_unknown: list[dict[str, object]],
    observed: list[dict[str, object]],
    owned: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Keep pre-signal unknowns visible even after their parent tree vanishes."""
    result = [dict(row) for row in current_unknown]
    seen = {(int(row["pid"]), int(row["starttime"])) for row in result}
    for row in _unowned_observed_processes(observed, owned):
        identity = (int(row["pid"]), int(row["starttime"]))
        if identity not in seen:
            result.append({**row, "observed_before_signal": True})
            seen.add(identity)
    return result


def _process_snapshot(record: dict[str, object]) -> dict[str, object]:
    pid = int(record["pid"])
    expected_starttime = int(record["starttime"])
    current = _read_proc_stat(pid)
    snapshot: dict[str, object] = {
        "pid": pid,
        "expected_starttime": expected_starttime,
    }
    if current is None:
        snapshot["state"] = "GONE"
    elif int(current["starttime"]) != expected_starttime:
        snapshot["state"] = "PID_REUSED"
        snapshot["observed_starttime"] = int(current["starttime"])
        snapshot["observed_state"] = current["state"]
    else:
        snapshot["state"] = "PRESENT"
        snapshot["identity"] = {
            key: current[key] for key in ("state", "ppid", "pgid", "sid", "starttime")
        }
    return snapshot


def _process_generation_residuals(
    registered: list[dict[str, object]],
    observed_by_pid: dict[int, dict[str, int | str]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    remaining: list[dict[str, object]] = []
    reused: list[dict[str, object]] = []
    for row in registered:
        pid = int(row["pid"])
        observed = observed_by_pid.get(pid)
        if observed is None:
            continue
        snapshot = {"pid": pid, **observed, "role": row.get("role")}
        if int(observed["starttime"]) != int(row["starttime"]):
            reused.append(snapshot)
        else:
            remaining.append(snapshot)
    return remaining, reused


def _has_process_cleanup_blockers(
    *,
    unknown: list[dict[str, object]],
    reused: list[dict[str, object]],
    remaining: list[dict[str, object]],
    cleanup_errors: list[str],
    scan_errors: list[str],
) -> bool:
    return bool(unknown or reused or remaining or cleanup_errors or scan_errors)


def _collect_l3_observation(
    registered: list[dict[str, object]],
    observed: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    observed = observed if observed is not None else registered
    captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    try:
        marker_bytes = GATE_PATH.read_bytes()
    except FileNotFoundError:
        marker = {"status": "MISSING", "raw_base64": None, "parsed": None}
    except OSError as error:
        marker = {
            "status": "UNREADABLE",
            "error_type": type(error).__name__,
            "raw_base64": None,
            "parsed": None,
        }
    else:
        try:
            parsed: object = json.loads(marker_bytes.decode("utf-8"))
            marker = {
                "status": "PRESENT",
                "raw_base64": base64.b64encode(marker_bytes).decode("ascii"),
                "parsed": parsed,
            }
        except (UnicodeError, json.JSONDecodeError) as error:
            marker = {
                "status": "MALFORMED",
                "error_type": type(error).__name__,
                "raw_base64": base64.b64encode(marker_bytes).decode("ascii"),
                "parsed": None,
            }
    try:
        locks: dict[str, object] = {"status": "READ", "holders": _lock_holders(LOCK_PATH)}
    except OSError as error:
        locks = {"status": "UNAVAILABLE", "error_type": type(error).__name__}
    return {
        "captured_at_utc": captured_at.replace("+00:00", "Z"),
        "marker": marker,
        "processes": [_process_snapshot(row) for row in registered],
        "observed_processes": [_process_snapshot(row) for row in observed],
        "unowned_observed_processes": [
            _process_snapshot(row) for row in _unowned_observed_processes(observed, registered)
        ],
        "pre_signal_descendant_identities": observed,
        "locks": locks,
    }


def _write_l3_immediate_observation(
    context: IsolationContext,
    target: str,
    signum: int,
    registered: list[dict[str, object]],
    observed: list[dict[str, object]],
) -> dict[str, object]:
    document = _collect_l3_observation(registered, observed)
    name = f"fe01220-r1-l3-immediate-{target}-{signal.Signals(signum).name}-{context.run_id}.json"
    path = context.evidence_dir / name
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
        path.chmod(0o600)
    except OSError:
        pytest.fail("HARNESS_FAILURE: immediate post-signal evidence could not be written")
    document["evidence_path"] = str(path)
    return document


def _write_process_cleanup_blocker(
    evidence_dir: Path,
    *,
    run_id: str,
    case: str,
    registered: list[dict[str, object]],
    observed: list[dict[str, object]],
    unknown: list[dict[str, object]],
    unknown_observed: list[dict[str, object]],
    reused: list[dict[str, object]],
    remaining: list[dict[str, object]],
    cleanup_errors: list[str],
    scan_errors: list[str],
) -> None:
    path = evidence_dir / f"fe01220-r1-{case.lower()}-process-cleanup-blocker.json"

    def identity_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
        return [
            {
                key: row[key]
                for key in (
                    "role",
                    "pid",
                    "ppid",
                    "pgid",
                    "sid",
                    "starttime",
                    "state",
                    "observed_before_signal",
                )
                if key in row
            }
            for row in rows
        ]

    document = {
        "schema": "fe01220-r1-process-cleanup-blocker-v1",
        "run_id": run_id,
        "case": case,
        "registered_identities": identity_rows(registered),
        "observed_identities": identity_rows(observed),
        "unknown_descendants": identity_rows(unknown),
        "unknown_observed_descendants": identity_rows(unknown_observed),
        "pid_reuse": identity_rows(reused),
        "remaining_registered": identity_rows(remaining),
        "cleanup_errors": cleanup_errors,
        "scan_errors": scan_errors,
        "unknown_processes_signaled": False,
        "outer_exact_container_cleanup_required": True,
    }
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
        path.chmod(0o600)
    except OSError:
        pytest.fail("HARNESS_FAILURE: process cleanup blocker evidence could not be written")


def _cleanup_registered_processes(
    owner: subprocess.Popen[str],
    barrier: _SocketBarrier,
    registered: list[dict[str, object]],
    *,
    observed: list[dict[str, object]] | None = None,
    evidence_dir: Path,
    run_id: str,
    case: str,
) -> None:
    """Release the barrier and clean every exact registered process generation."""
    observed = observed if observed is not None else list(registered)
    barrier.release()
    cleanup_errors: list[str] = []
    scan_errors: list[str] = []
    try:
        current = _descendant_records(owner.pid)
    except OSError:
        current = []
        scan_errors.append("INITIAL_DESCENDANT_SCAN_FAILED")
    ordered, unknown, reused = _process_cleanup_plan(registered, current, root_pid=owner.pid)
    unknown = _merge_observed_unknown_processes(unknown, observed, registered)
    for row in ordered:
        identity = (int(row["pid"]), int(row["starttime"]))
        try:
            current_identity = _assert_registered_process_identity(row)
        except pytest.fail.Exception:
            cleanup_errors.append("PID_REUSED_OR_IDENTITY_CHANGED")
            continue
        if current_identity is None:
            continue
        try:
            _signal_exact_process(
                row,
                signal.SIGTERM,
                owned_process=owner if identity[0] == owner.pid else None,
            )
        except pytest.fail.Exception:
            cleanup_errors.append("REGISTERED_PROCESS_DID_NOT_QUIESCE")
    if owner.poll() is None:
        root_matches = [row for row in registered if int(row["pid"]) == owner.pid]
        if len(root_matches) == 1:
            try:
                _signal_exact_process(root_matches[0], signal.SIGTERM, owned_process=owner)
            except pytest.fail.Exception:
                cleanup_errors.append("ROOT_PROCESS_DID_NOT_QUIESCE")
    try:
        owner.communicate(timeout=1)
    except subprocess.TimeoutExpired:
        root_matches = [row for row in registered if int(row["pid"]) == owner.pid]
        if len(root_matches) == 1:
            try:
                _signal_exact_process(root_matches[0], signal.SIGTERM, owned_process=owner)
            except pytest.fail.Exception:
                cleanup_errors.append("ROOT_PROCESS_DID_NOT_QUIESCE")
        try:
            owner.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            cleanup_errors.append("ROOT_COMMUNICATE_TIMEOUT")
    try:
        barrier.close()
    except pytest.fail.Exception:
        cleanup_errors.append("BARRIER_THREAD_DID_NOT_QUIESCE")

    observed_by_pid: dict[int, dict[str, int | str]] = {}
    for row in registered:
        current_identity = _read_proc_stat(int(row["pid"]))
        if current_identity is not None:
            observed_by_pid[int(row["pid"])] = current_identity
    remaining, residual_reused = _process_generation_residuals(registered, observed_by_pid)
    reused.extend(residual_reused)
    try:
        final_current = _descendant_records(owner.pid)
    except OSError:
        final_current = []
        scan_errors.append("FINAL_DESCENDANT_SCAN_FAILED")
    _, final_unknown, final_reused = _process_cleanup_plan(
        registered, final_current, root_pid=owner.pid
    )
    unknown = _merge_observed_unknown_processes(
        unknown + final_unknown,
        observed,
        registered,
    )
    reused.extend(final_reused)

    def dedupe(rows: list[dict[str, object]]) -> list[dict[str, object]]:
        result: dict[tuple[int, int], dict[str, object]] = {}
        for row in rows:
            result.setdefault((int(row["pid"]), int(row["starttime"])), row)
        return list(result.values())

    unknown = dedupe(unknown)
    reused = dedupe(reused)
    if _has_process_cleanup_blockers(
        unknown=unknown,
        reused=reused,
        remaining=remaining,
        cleanup_errors=cleanup_errors,
        scan_errors=scan_errors,
    ):
        _write_process_cleanup_blocker(
            evidence_dir,
            run_id=run_id,
            case=case,
            registered=registered,
            observed=observed,
            unknown=unknown,
            unknown_observed=_unowned_observed_processes(observed, registered),
            reused=reused,
            remaining=remaining,
            cleanup_errors=cleanup_errors,
            scan_errors=scan_errors,
        )
        pytest.fail(
            "HARNESS_FAILURE: unregistered, reused, or live process identities remain; "
            "outer exact-container cleanup is required"
        )


def _control_python_record(records: list[dict[str, object]]) -> dict[str, object]:
    matches = [row for row in records if row["role"] == "control-python"]
    if len(matches) != 1:
        pytest.fail("HARNESS_FAILURE: could not identify the exact control Python child")
    return matches[0]


def _fd9_holds_lock(pid: int) -> bool:
    try:
        held = os.stat(f"/proc/{pid}/fd/9")
        lock = os.stat(LOCK_PATH)
        info = Path(f"/proc/{pid}/fdinfo/9").read_text(encoding="ascii")
    except OSError:
        return False
    return (held.st_dev, held.st_ino) == (lock.st_dev, lock.st_ino) and re.search(
        r"(?m)^\s*lock:\s+[0-9]+:\s+FLOCK\s+ADVISORY\s+WRITE(?:\s|$)", info
    ) is not None


def _lock_holders(path: Path) -> list[dict[str, int]]:
    lock = os.stat(path)
    holders: list[dict[str, int]] = []
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        pid = int(item.name)
        try:
            held = os.stat(item / "fd/9")
            fd_info = (item / "fdinfo/9").read_text(encoding="ascii")
        except OSError:
            continue
        if (held.st_dev, held.st_ino) != (lock.st_dev, lock.st_ino):
            continue
        if (
            re.search(r"(?m)^\s*lock:\s+[0-9]+:\s+FLOCK\s+ADVISORY\s+WRITE(?:\s|$)", fd_info)
            is None
        ):
            continue
        info = _read_proc_stat(pid)
        if info is not None:
            holders.append(
                {
                    "pid": pid,
                    "ppid": int(info["ppid"]),
                    "pgid": int(info["pgid"]),
                    "sid": int(info["sid"]),
                    "starttime": int(info["starttime"]),
                }
            )
    return sorted(holders, key=lambda row: row["pid"])


def _assert_deploy_lock_reacquirable() -> None:
    import fcntl

    try:
        descriptor = os.open(LOCK_PATH, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        pytest.fail("HARNESS_FAILURE: deploy lock cannot be opened after entrypoint completion")
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pytest.fail("HARNESS_FAILURE: deploy lock remains held after entrypoint completion")
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def _assert_l5_failure_state(
    expected_action: str,
    expected_phase: str,
    expected_service: str,
) -> dict[str, object]:
    marker = json.loads(GATE_PATH.read_text(encoding="utf-8"))
    assert marker.get("version") == 2
    assert re.fullmatch(UUID_PATTERN, str(marker.get("invocation_id", "")))
    assert marker.get("action") == expected_action
    assert marker.get("phase") == expected_phase
    assert marker.get("result_code") == "DEPLOY_OPERATION_UNKNOWN"
    assert marker.get("service") == expected_service
    assert marker.get("container_id") == "UNKNOWN"
    assert marker.get("compose_project") == "remote-ops-p2-003"
    assert _lock_holders(LOCK_PATH) == []
    _assert_deploy_lock_reacquirable()
    return marker


def _write_case_evidence(path: Path, document: dict[str, object]) -> None:
    path.write_text(json.dumps(document, sort_keys=True, indent=2), encoding="utf-8")
    path.chmod(0o600)


def test_guard_requires_explicit_opt_in_even_for_container_root() -> None:
    environment = {
        "FE01220_R1_PROFILE": "A",
        "FE01220_R1_SOURCE_ROOT": "/source",
        "FE01220_R1_EVIDENCE_DIR": "/evidence",
        "FE01220_R1_ISOLATION_PROOF": "/proof/inspect.json",
    }
    with pytest.raises(IsolationGuardError) as error:
        load_authorized_profile(
            "A",
            environ=environment,
            platform="linux",
            effective_uid=0,
            hostname="abcdef012345",
        )
    assert error.value.code == "NO_OPT_IN"


@pytest.mark.parametrize(
    ("profile", "mutation", "expected_code"),
    [
        ("A", lambda proof: proof.update(network_mode="bridge"), "PROFILE_A_NETWORK_INVALID"),
        ("A", lambda proof: proof.update(published_ports=["8080:80"]), "PROOF_INVALID"),
        (
            "A",
            lambda proof: proof["fixture_hashes"].pop(
                "backend/tests/test_fe01220_linux_entrypoints.py", None
            ),
            "PROOF_HASHES_INVALID",
        ),
        ("B", lambda proof: proof.update(pid_mode="host"), "PROOF_INVALID"),
        ("B", lambda proof: proof.update(privileged=True), "PROOF_INVALID"),
        (
            "B",
            lambda proof: proof.update(
                mysql_refused_endpoint={"host": "example.com", "port": 3306}
            ),
            "PROFILE_B_ENDPOINT_INVALID",
        ),
        (
            "B",
            lambda proof: proof["mysql_target"].update(alias="localhost"),
            "PROFILE_B_MYSQL_TARGET_INVALID",
        ),
        (
            "B",
            lambda proof: proof["mysql_target"].update(network_id="e" * 64),
            "PROFILE_B_MYSQL_TARGET_INVALID",
        ),
        (
            "B",
            lambda proof: proof["mysql_target"]["schemas"].__setitem__(0, "shared"),
            "PROFILE_B_MYSQL_SCHEMAS_INVALID",
        ),
        (
            "B",
            lambda proof: proof["mounts"].append(
                {
                    "source": "/var/run/docker.sock",
                    "target": "/var/run/docker.sock",
                    "read_only": False,
                }
            ),
            "MOUNTS_INVALID",
        ),
    ],
)
def test_guard_rejects_unsafe_isolation_evidence(
    profile: str, mutation: Any, expected_code: str
) -> None:
    proof = _example_proof(profile)
    mutation(proof)
    with pytest.raises(IsolationGuardError) as error:
        validate_proof_document(proof, profile, runtime_hostname="abcdef012345")
    assert error.value.code == expected_code


def test_guard_docker_adapter_denies_unlisted_commands_without_fallback() -> None:
    plan = {
        "schema": PLAN_SCHEMA,
        "steps": [{"argv": ["compose", "version"], "stdout": "Docker Compose fixture\n"}],
    }
    denied = resolve_response(plan, ["system", "prune", "--all", "--force"], 0)
    assert denied["denied"] is True
    assert denied["exit_code"] == DENIED_EXIT
    assert denied["stdout"] == ""
    assert denied["stderr"] == "FE01220_DOCKER_STUB_DENIED"
    allowed = resolve_response(plan, ["compose", "version"], 0)
    assert allowed["denied"] is False
    assert allowed["stdout"] == "Docker Compose fixture\n"


def test_profile_b_compose_fixture_uses_source_prefixes_and_strict_resolver() -> None:
    """Keep host schema and ubuntu-preflight Compose argv contracts distinct."""

    package_root = PurePosixPath("/fixture/package with spaces/deploy/p2-003")
    steps = _profile_b_preflight_steps(package_root)
    scripts = ROOT / "deploy/p2-003/scripts"
    bash = "bash" if os.name != "nt" else "C:/Program Files/Git/bin/bash.exe"

    def shell_argv(construction: str) -> list[str]:
        # Evaluate only the original array construction. No product script,
        # Docker command, SQL connection or resource operation is executed.
        result = subprocess.run(
            [
                bash,
                "-c",
                'ROOT_DIR="$1"; package_root="$1"; compose_env="$1/.env"; '
                'compose_file="$1/docker-compose.yml"; project_name=remote-ops-p2-003; '
                + construction
                + '; printf "%s\\0" "${COMPOSE[@]}"',
                "compose-source-check",
                str(package_root),
            ],
            capture_output=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        argv = result.stdout.decode().rstrip("\0").split("\0")
        assert argv[0] == "docker"
        return argv[1:]

    def array_prefix(name: str) -> list[str]:
        source = (scripts / name).read_text(encoding="utf-8")
        match = re.search(r"(?m)^COMPOSE=\(docker compose[^)]*\)", source)
        assert match is not None
        return shell_argv(match.group())

    host_source = (scripts / "fe012-21-contract-preflight.sh").read_text(encoding="utf-8")
    host_command = re.search(r"docker compose \\\n.*?config --format json", host_source, re.S)
    assert host_command is not None
    host_argv = shell_argv("COMPOSE=(" + host_command.group() + ")")
    host_prefix = host_argv[:-3]
    ubuntu_preflight_prefix = array_prefix("ubuntu-preflight.sh")

    control_source = (scripts / "proxmox-refresh-control.sh").read_text(encoding="utf-8")
    control_function = re.search(
        r"(?m)^def compose_prefix\(\).*?\n(?=\n\ndef )", control_source, re.S
    )
    assert control_function is not None
    namespace = {"root": package_root, "compose_project": "remote-ops-p2-003"}
    exec(compile(ast.parse(control_function.group()), "control-compose-prefix", "exec"), namespace)
    control_prefix = namespace["compose_prefix"]()[1:]
    assert control_prefix == _compose_prefix(package_root)
    assert array_prefix("ubuntu-deploy.sh") == _compose_prefix(package_root)
    deploy_source = (scripts / "ubuntu-deploy.sh").read_text(encoding="utf-8")
    deploy_command = re.search(r"run_bounded 180 (docker compose[^\n]*)", deploy_source)
    assert deploy_command is not None
    deploy_argv = shell_argv("COMPOSE=(" + deploy_command.group(1) + ")")
    assert deploy_argv == _compose_up_step(package_root, guarded=True)["argv"]
    assert array_prefix("rollback.sh") == _rollback_compose_prefix(package_root)
    assert array_prefix("ubuntu-validate.sh") == _validate_compose_prefix(package_root)

    assert steps[1]["argv"] == host_argv
    assert steps[3]["argv"] == host_argv
    assert steps[5]["argv"] == ubuntu_preflight_prefix + ["config", "--quiet"]
    assert steps[6]["argv"] == ubuntu_preflight_prefix + ["config"]

    for prefix in (
        host_prefix,
        ubuntu_preflight_prefix,
        control_prefix,
        array_prefix("ubuntu-deploy.sh"),
        array_prefix("rollback.sh"),
        array_prefix("ubuntu-validate.sh"),
    ):
        argv = prefix + ["config"]
        plan = {"schema": PLAN_SCHEMA, "steps": [{"argv": argv}]}
        assert resolve_response(plan, argv, 0)["denied"] is False
        for wrong in ([*argv, "--illegal"], [argv[0], *reversed(argv[1:])]):
            rejected = resolve_response(plan, wrong, 0)
            assert rejected["denied"] is True and rejected["exit_code"] == DENIED_EXIT
    plan = {"schema": PLAN_SCHEMA, "steps": [steps[5]]}
    wrong_source = resolve_response(plan, host_prefix + ["config", "--quiet"], 0)
    assert wrong_source["denied"] is True
    assert wrong_source["exit_code"] == DENIED_EXIT


def test_guard_docker_adapter_redacts_credentials_but_keeps_command_shape() -> None:
    rendered = redact_argv(
        [
            "compose",
            "run",
            "-e",
            "APP_DATABASE_URL=mysql+pymysql://user:pass@fe01220-db/test",
            "-e",
            "REMOTE_OPS_CONTROL_PHASE=APPLY",
        ]
    )
    assert rendered == [
        "compose",
        "run",
        "-e",
        "APP_DATABASE_URL=<redacted>",
        "-e",
        "REMOTE_OPS_CONTROL_PHASE=APPLY",
    ]


def test_guard_source_hash_manifest_matches_the_explicit_git_export() -> None:
    files = _manifest_files()
    assert files
    source_root_value = os.getenv("FE01220_R1_SOURCE_ROOT")
    if not source_root_value:
        pytest.fail("FE01220_R1_SOURCE_ROOT must point to the byte-exact frozen Git export")
    source_root = Path(source_root_value)
    assert source_root.is_dir()
    for relative, expected in files.items():
        assert isinstance(relative, str) and not relative.startswith("/")
        assert isinstance(expected, str) and re.fullmatch(HEX64_PATTERN, expected)
        path = source_root / relative
        info = path.lstat()
        assert stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected


def test_r1_synthetic_oci_archive_binds_index_manifest_config_and_layer() -> None:
    for image, expect_custom in (
        ("remote-ops/api:r1-isolated-test", True),
        ("mysql:8.4", False),
    ):
        payload, image_id = _synthetic_image_archive(image, FROZEN_SOURCE_SHA)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            assert len(names) == len(set(names))
            legacy = json.load(archive.extractfile("manifest.json"))
            index = json.load(archive.extractfile("index.json"))
            assert legacy[0]["RepoTags"] == [image]
            root = index["manifests"][0]
            assert root["mediaType"] == "application/vnd.oci.image.manifest.v1+json"
            assert root["digest"] == image_id
            repository, tag = image.rsplit(":", 1)
            if "/" not in repository:
                repository = f"library/{repository}"
            assert root["annotations"] == {
                "io.containerd.image.name": f"docker.io/{repository}:{tag}",
                "org.opencontainers.image.ref.name": tag,
            }
            image_manifest_payload = archive.extractfile(f"blobs/sha256/{image_id[7:]}").read()
            assert _sha256(image_manifest_payload) == image_id[7:]
            assert root["size"] == len(image_manifest_payload)
            image_manifest = json.loads(image_manifest_payload.decode("utf-8"))
            config_descriptor = image_manifest["config"]
            config_payload = archive.extractfile(
                f"blobs/sha256/{config_descriptor['digest'][7:]}"
            ).read()
            assert _sha256(config_payload) == config_descriptor["digest"][7:]
            assert len(config_payload) == config_descriptor["size"]
            config = json.loads(config_payload.decode("utf-8"))
            assert config["architecture"] == "amd64"
            assert config["os"] == "linux"
            if expect_custom:
                assert config["config"]["Labels"]["org.opencontainers.image.revision"] == (
                    FROZEN_SOURCE_SHA
                )
            else:
                assert config["config"]["Labels"] == {}
            assert legacy[0]["Config"] == f"blobs/sha256/{config_descriptor['digest'][7:]}"
            assert len(legacy[0]["Layers"]) == len(image_manifest["layers"]) == 1
            layer_descriptor = image_manifest["layers"][0]
            layer_payload = archive.extractfile(
                f"blobs/sha256/{layer_descriptor['digest'][7:]}"
            ).read()
            assert _sha256(layer_payload) == layer_descriptor["digest"][7:]
            assert len(layer_payload) == layer_descriptor["size"]
            assert legacy[0]["Layers"] == [f"blobs/sha256/{layer_descriptor['digest'][7:]}"]


def test_r1_synthetic_image_bundle_and_docker_plan_have_frozen_shape(
    tmp_path: Path,
) -> None:
    package_root = tmp_path / "current" / "deploy" / "p2-003"
    (package_root / "offline-images").mkdir(parents=True)
    image_ids = _write_synthetic_image_bundle(package_root, FROZEN_SOURCE_SHA)
    entries = _manifest_image_entries(package_root)
    assert len(entries) == len(image_ids) == 6
    assert {row["image"] for row in entries} == set(image_ids)
    for row in entries:
        archive_path = package_root / "offline-images" / row["archive"]
        archive_bytes = archive_path.read_bytes()
        assert row["image_id"] == image_ids[row["image"]]
        assert row["sha256"] == _sha256(archive_bytes)
    manifest_payload = (package_root / "offline-images" / "MANIFEST.json").read_bytes()
    manifest_hash = (package_root / "offline-images" / "MANIFEST.sha256").read_text(
        encoding="ascii"
    )
    assert manifest_hash.startswith(_sha256(manifest_payload) + "  ")
    load_plan = _l5_entrypoint_plan(package_root, "load-images")
    deploy_plan = _l5_entrypoint_plan(package_root, "deploy")
    validate_plan = _l5_entrypoint_plan(package_root, "validate")
    assert len(load_plan) == 37
    assert len(deploy_plan) == 38
    assert len(validate_plan) == 33
    assert load_plan[7]["argv"] == [
        "load",
        "--input",
        str(package_root / "offline-images" / "00-api.tar"),
    ]
    assert deploy_plan[-1]["argv"][-4:] == [
        "up",
        "-d",
        "--no-build",
        "--remove-orphans",
    ]
    assert validate_plan[-1]["argv"][-2:] == ["ps", "-a"]
    assert validate_plan[-1]["exit_code"] == 1
    assert all(
        isinstance(step.get("argv"), list)
        and all(isinstance(argument, str) for argument in step["argv"])
        for plan in (load_plan, deploy_plan, validate_plan)
        for step in plan
    )
    previous_root = tmp_path / "previous" / "deploy" / "p2-003"
    (previous_root / "offline-images").mkdir(parents=True)
    _write_synthetic_image_bundle(previous_root, LEGACY_R2_SOURCE_SHA)
    rollback_cases = (
        "rollback-kill-switch",
        "rollback-down",
        "rollback-nested-deploy-load",
        "rollback-nested-deploy-up",
        "rollback-nested-status",
        "rollback-nested-validate",
    )
    rollback_plans = [
        _l5_rollback_plan(current_root=package_root, previous_root=previous_root, failure_case=case)
        for case in rollback_cases
    ]
    assert all(plan[-1]["exit_code"] == 1 for plan in rollback_plans)
    assert all(
        isinstance(step.get("argv"), list)
        and all(isinstance(argument, str) for argument in step["argv"])
        for plan in rollback_plans
        for step in plan
    )
    assert rollback_plans[0][-1]["argv"][-2:] == [
        "file-transfer-kill-switch",
        "--enabled",
    ]


def test_process_cleanup_plan_keeps_duplicate_roles_and_blocks_unknown_or_reused_pids() -> None:
    registered = [
        {
            "role": "child",
            "pid": 10,
            "ppid": 99,
            "pgid": 99,
            "sid": 99,
            "starttime": 100,
        },
        {
            "role": "child",
            "pid": 11,
            "ppid": 10,
            "pgid": 99,
            "sid": 99,
            "starttime": 200,
        },
        {
            "role": "child",
            "pid": 10,
            "ppid": 99,
            "pgid": 99,
            "sid": 99,
            "starttime": 100,
        },
    ]
    current = [
        {**registered[0], "state": "S"},
        {**registered[1], "state": "S"},
        {
            "role": "child",
            "pid": 12,
            "ppid": 10,
            "pgid": 99,
            "sid": 99,
            "starttime": 300,
            "state": "S",
        },
    ]
    ordered, unknown, reused = _process_cleanup_plan(registered, current, root_pid=99)
    assert {(int(row["pid"]), int(row["starttime"])) for row in ordered} == {
        (10, 100),
        (11, 200),
    }
    assert [int(row["pid"]) for row in unknown] == [12]
    assert reused == []
    assert 12 not in {int(row["pid"]) for row in ordered}

    stale = [{"role": "child", "pid": 20, "ppid": 99, "pgid": 99, "sid": 99, "starttime": 400}]
    reused_current = [
        {
            "role": "child",
            "pid": 20,
            "ppid": 99,
            "pgid": 99,
            "sid": 99,
            "starttime": 401,
            "state": "S",
        }
    ]
    ordered, unknown, reused = _process_cleanup_plan(stale, reused_current, root_pid=99)
    assert ordered == []
    assert unknown == reused_current
    assert reused == reused_current

    remaining, residual_reused = _process_generation_residuals(
        registered[:2],
        {
            10: {"state": "S", "ppid": 99, "pgid": 99, "sid": 99, "starttime": 100},
            11: {"state": "Z", "ppid": 10, "pgid": 99, "sid": 99, "starttime": 200},
        },
    )
    assert [int(row["pid"]) for row in remaining] == [10, 11]
    assert residual_reused == []
    assert _has_process_cleanup_blockers(
        unknown=[],
        reused=[],
        remaining=remaining,
        cleanup_errors=[],
        scan_errors=[],
    )


def test_l3_unowned_pre_signal_child_survives_parent_tree_regression_as_blocker() -> None:
    owned_candidates = [
        {"role": "bash", "pid": 99, "ppid": 1, "pgid": 99, "sid": 99, "starttime": 10},
        {
            "role": "control-python",
            "pid": 100,
            "ppid": 99,
            "pgid": 99,
            "sid": 99,
            "starttime": 20,
        },
        {
            "role": "docker-adapter",
            "pid": 101,
            "ppid": 100,
            "pgid": 101,
            "sid": 101,
            "starttime": 30,
        },
    ]
    unknown_child = {
        "role": "child",
        "pid": 102,
        "ppid": 101,
        "pgid": 101,
        "sid": 101,
        "starttime": 40,
    }
    registered, observed = _l3_process_ledgers(
        [*owned_candidates, unknown_child],
        owned_candidates,
    )

    # Once the interrupted parent exits, rescanning only its tree can miss an
    # orphan. The pre-signal inventory must still force a cleanup blocker.
    signalable, current_unknown, reused = _process_cleanup_plan(
        registered,
        [],
        root_pid=99,
    )
    unknown = _merge_observed_unknown_processes(current_unknown, observed, registered)

    assert {
        (int(row["pid"]), int(row["starttime"])) for row in signalable
    } == {
        (int(row["pid"]), int(row["starttime"])) for row in registered
    }
    assert current_unknown == []
    assert reused == []
    assert [(int(row["pid"]), int(row["starttime"])) for row in observed] == [
        (99, 10),
        (100, 20),
        (101, 30),
        (102, 40),
    ]
    assert len(unknown) == 1
    assert unknown[0]["pid"] == 102
    assert unknown[0]["observed_before_signal"] is True
    assert _has_process_cleanup_blockers(
        unknown=unknown,
        reused=[],
        remaining=[],
        cleanup_errors=[],
        scan_errors=[],
    )


def test_l1_real_control_lock_contention_fd9_and_release(tmp_path: Path) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    run_dir, package_root = _prepare_control_package(context, "l1")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    barrier_path = run_dir / "admin-status.sock"
    barrier = _SocketBarrier(barrier_path)
    barrier.start()
    _install_docker_plan(
        context,
        _control_steps(
            package_root,
            "status",
            barrier={"socket": str(barrier_path), "event": "L1_STATUS_ADMIN"},
        ),
    )
    owner: subprocess.Popen[str] | None = None
    registered: list[dict[str, object]] = []
    try:
        owner_started = time.monotonic()
        owner = _start_script(wrapper, ["status"], package_root)
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail("HARNESS_FAILURE: control status exited before its barrier")
        root_record["role"] = "bash"
        registered.append(root_record)
        event_record = barrier.wait(timeout=12)
        assert event_record["event"] == "L1_STATUS_ADMIN"
        lock_info = os.stat(LOCK_PATH)
        assert stat.S_IMODE(lock_info.st_mode) == 0o600
        assert lock_info.st_uid == 0 and lock_info.st_nlink == 1
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        registered.extend(records)
        assert _fd9_holds_lock(owner.pid)
        assert _fd9_holds_lock(int(control_python["pid"]))

        first_trace = _read_trace()
        trace_count = len(first_trace)
        competitor = _start_script(deploy, ["load-images"], package_root)
        competitor_code, competitor_output = _finish_process(competitor, timeout=5)
        assert competitor_code != 0
        assert "CONTROL_LOCK_BUSY" in competitor_output
        assert len(_read_trace()) == trace_count
        current_lock = os.stat(LOCK_PATH)
        assert (current_lock.st_dev, current_lock.st_ino) == (lock_info.st_dev, lock_info.st_ino)

        barrier.release()
        owner_code, owner_output = _finish_process(
            owner,
            timeout=_remaining_deadline(owner_started, 20),
        )
        assert owner_code == 0
        assert "CODE: STATUS_OK" in owner_output
        assert not GATE_PATH.exists()

        _install_docker_plan(context, _control_steps(package_root, "status"))
        second_started = time.monotonic()
        second = _start_script(wrapper, ["status"], package_root)
        second_code, second_output = _finish_process(
            second,
            timeout=_remaining_deadline(second_started, 20),
        )
        assert second_code == 0
        assert "CODE: STATUS_OK" in second_output
        reacquire_trace = _read_trace()
        _write_case_evidence(
            tmp_path / "fe01220-r1-l1.json",
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L1",
                "entrypoint": "proxmox-refresh-control.sh status / ubuntu-deploy.sh load-images",
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "barrier_reached": event_record["event"],
                "bash_pid": owner.pid,
                "control_python": control_python,
                "lock_inode": f"{lock_info.st_dev}:{lock_info.st_ino}",
                "fd9_bash": True,
                "fd9_control_python": True,
                "first_docker_trace": first_trace,
                "contender_exit_code": competitor_code,
                "contender_reason": "CONTROL_LOCK_BUSY",
                "reacquire_exit_code": second_code,
                "reacquire_docker_trace": reacquire_trace,
                "marker_present": False,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "harness_result": "PASS",
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(
                owner,
                barrier,
                registered,
                evidence_dir=context.evidence_dir,
                run_id=context.run_id,
                case="L1",
            )
        else:
            barrier.release()
            barrier.close()


class _SocketBarrier:
    def __init__(self, path: Path):
        self.path = path
        self.arrived = threading.Event()
        self.release_requested = threading.Event()
        self.listening = threading.Event()
        self.payload: dict[str, object] | None = None
        self.listener: socket.socket | None = None
        self.error: str | None = None
        self.thread = threading.Thread(target=self._serve, name="fe01220-r1-barrier")

    def start(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        self.thread.start()
        if not self.listening.wait(timeout=5):
            pytest.fail("HARNESS_FAILURE: synchronization socket did not start")

    def _serve(self) -> None:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener = listener
        try:
            listener.bind(str(self.path))
            os.chmod(self.path, 0o600)
            listener.listen(1)
            self.listening.set()
            connection, _ = listener.accept()
            with connection:
                data = bytearray()
                while b"\n" not in data:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data.extend(chunk)
                try:
                    parsed = json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))
                    self.payload = parsed if isinstance(parsed, dict) else None
                except (UnicodeError, json.JSONDecodeError):
                    self.error = "BARRIER_EVENT_INVALID"
                self.arrived.set()
                self.release_requested.wait()
                connection.sendall(b"R")
        except OSError:
            self.error = "BARRIER_SOCKET_FAILURE"
            self.listening.set()
            self.arrived.set()
        finally:
            listener.close()

    def wait(self, timeout: float) -> dict[str, object]:
        if not self.arrived.wait(timeout):
            pytest.fail("HARNESS_FAILURE: Docker adapter did not reach the synchronized barrier")
        if self.error or not isinstance(self.payload, dict):
            pytest.fail("HARNESS_FAILURE: Docker adapter barrier evidence is invalid")
        return self.payload

    def release(self) -> None:
        self.release_requested.set()

    def close(self) -> None:
        self.release()
        if self.thread.is_alive() and not self.arrived.is_set():
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wake:
                    wake.connect(str(self.path))
                    wake.sendall(b"{}\n")
            except OSError:
                pass
        if self.thread.is_alive():
            self.thread.join(timeout=5)
        if self.thread.is_alive():
            pytest.fail("HARNESS_FAILURE: synchronization barrier thread did not stop")
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


class _SyntheticValidationListeners:
    """Loopback-only HTTP/TLS listeners for the real host health-check commands."""

    def __init__(self, package_root: Path) -> None:
        self.package_root = package_root
        self.servers: list[Any] = []
        self.threads: list[threading.Thread] = []
        self.guac_listener: socket.socket | None = None

    def __enter__(self) -> _SyntheticValidationListeners:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path != "/health":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"OK")

            def log_message(self, _format: str, *_args: object) -> None:
                return

        try:
            import ssl

            for service, port in (("api", 8010), ("gateway", 8090)):
                server = ThreadingHTTPServer(
                    ("127.0.0.1", port),
                    HealthHandler,
                    bind_and_activate=False,
                )
                server.allow_reuse_address = False
                server.daemon_threads = True
                server.block_on_close = False
                server.server_bind()
                server.server_activate()
                self.servers.append(server)
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                tls.load_cert_chain(
                    self.package_root / "secrets" / f"{service}-tls.crt",
                    self.package_root / "secrets" / f"{service}-tls.key",
                )
                server.socket = tls.wrap_socket(server.socket, server_side=True)
                thread = threading.Thread(
                    target=server.serve_forever,
                    kwargs={"poll_interval": 0.05},
                    name=f"fe01220-{service}-health",
                    daemon=True,
                )
                self.threads.append(thread)
                thread.start()

            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(("127.0.0.1", 8180))
            listener.listen(4)
            self.guac_listener = listener
        except Exception:
            self.close()
            pytest.fail(
                "HARNESS_BLOCKED: synthetic loopback health listeners could not bind "
                "or load their package certificates"
            )
        return self

    def close(self) -> None:
        for server in reversed(self.servers):
            with contextlib.suppress(Exception):
                server.shutdown()
            with contextlib.suppress(Exception):
                server.server_close()
        for thread in self.threads:
            if thread.is_alive():
                thread.join(timeout=5)
        if self.guac_listener is not None:
            with contextlib.suppress(OSError):
                self.guac_listener.close()
            self.guac_listener = None
        self.servers.clear()
        self.threads.clear()

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        self.close()


def _extract_production_reader(wrapper: Path, root: Path) -> dict[str, object]:
    source = wrapper.read_text(encoding="utf-8").replace("\r\n", "\n")
    start_marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
    start = source.index(start_marker) + len(start_marker)
    end = source.index("\nPY\n", start)
    program = source[start:end].split("\ntry:\n    if os.geteuid() != 0:", 1)[0]
    old_argv = sys.argv
    sys.argv = ["proxmox-refresh-control.sh", str(root), "123", str(wrapper), "status"]
    namespace: dict[str, object] = {}
    try:
        exec(compile(program, str(wrapper), "exec"), namespace)
    finally:
        sys.argv = old_argv
    namespace["root"] = root
    return namespace


def test_l2_real_trusted_reader_rejects_links_and_untrusted_ancestor(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    root = tmp_path / "l2-reader-root"
    _secure_mkdir(root)
    env_path = root / ".env"
    _write_file(env_path, b"synthetic=true\n", 0o600)
    source_wrapper = context.source_root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    namespace = _extract_production_reader(source_wrapper, root)
    reader = namespace["read_trusted_input"]
    assert callable(reader)

    alias = root / ".env.alias"
    os.link(env_path, alias)
    before = (env_path.stat().st_dev, env_path.stat().st_ino, env_path.stat().st_nlink)
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED") as hardlink_error:
        reader(".env")
    assert before[2] == 2
    alias.unlink()

    target = root / ".env.target"
    _write_file(target, b"synthetic=true\n", 0o600)
    env_path.unlink()
    env_path.symlink_to(target)
    with pytest.raises((RuntimeError, OSError)) as symlink_error:
        reader(".env")
    symlink_rejected = env_path.is_symlink()
    env_path.unlink()
    _write_file(env_path, b"synthetic=true\n", 0o600)

    untrusted_parent = tmp_path / "untrusted-ancestor"
    _secure_mkdir(untrusted_parent)
    nested = untrusted_parent / "reader"
    _secure_mkdir(nested)
    _write_file(nested / ".env", b"synthetic=true\n", 0o600)
    unsafe_before = os.stat(untrusted_parent)
    os.chmod(untrusted_parent, 0o777)
    unsafe_mode = os.stat(untrusted_parent).st_mode
    namespace["root"] = nested
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED") as ancestor_error:
        reader(".env")
    unsafe_after = os.stat(untrusted_parent)
    assert stat.S_IMODE(unsafe_after.st_mode) == 0o777
    assert unsafe_after.st_uid == unsafe_before.st_uid
    assert unsafe_after.st_ino == unsafe_before.st_ino
    os.chmod(untrusted_parent, 0o700)
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-link-rejections.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-link-and-ancestor-rejections",
            "entrypoint": "trusted reader extracted from proxmox-refresh-control.sh",
            "external_commands": "NONE",
            "hardlink_rejection": str(hardlink_error.value),
            "hardlink_count_before_rejection": before[2],
            "symlink_rejection_type": type(symlink_error.value).__name__,
            "symlink_remained_at_rejection": symlink_rejected,
            "untrusted_ancestor_rejection": str(ancestor_error.value),
            "ancestor_mode_before": stat.S_IMODE(unsafe_before.st_mode),
            "ancestor_mode_during_rejection": stat.S_IMODE(unsafe_mode),
            "ancestor_mode_after": stat.S_IMODE(unsafe_after.st_mode),
            "ancestor_uid_unchanged": unsafe_after.st_uid == unsafe_before.st_uid,
            "ancestor_inode_unchanged": unsafe_after.st_ino == unsafe_before.st_ino,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l2_real_trusted_reader_keeps_open_inode_after_path_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    root = tmp_path / "l2-race-root"
    _secure_mkdir(root)
    env_path = root / ".env"
    original_bytes = b"input=trusted-open-inode\n"
    _write_file(env_path, original_bytes, 0o600)
    before_parent = os.stat(root)
    expected_inode = env_path.stat().st_ino
    saved_original = root / ".env.original"
    source_wrapper = context.source_root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    namespace = _extract_production_reader(source_wrapper, root)
    reader_path = namespace["read_trusted_path"]
    original_read = os.read
    replaced = False
    replacement = root / ".replacement"
    _write_file(replacement, b"input=untrusted-replacement\n", 0o600)

    def replace_after_open(descriptor: int, size: int) -> bytes:
        nonlocal replaced
        payload = original_read(descriptor, size)
        if not replaced:
            replaced = True
            env_path.rename(saved_original)
            env_path.symlink_to(replacement)
        return payload

    monkeypatch.setattr(os, "read", replace_after_open)
    payload, metadata = reader_path(env_path)
    assert replaced
    assert payload == original_bytes
    assert metadata.st_ino == expected_inode
    assert metadata.st_nlink == 1
    assert saved_original.stat().st_ino == expected_inode
    assert saved_original.stat().st_nlink == 1
    assert env_path.is_symlink()
    after_parent = os.stat(root)
    assert (
        after_parent.st_dev,
        after_parent.st_ino,
        after_parent.st_uid,
        after_parent.st_mode,
    ) == (
        before_parent.st_dev,
        before_parent.st_ino,
        before_parent.st_uid,
        before_parent.st_mode,
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-open-inode.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-open-inode-path-replacement",
            "entrypoint": "trusted reader extracted from proxmox-refresh-control.sh",
            "external_commands": "NONE",
            "opened_inode": metadata.st_ino,
            "expected_inode": expected_inode,
            "returned_original_bytes": payload == original_bytes,
            "opened_inode_link_count": metadata.st_nlink,
            "saved_original_inode": saved_original.stat().st_ino,
            "replacement_path_is_symlink": env_path.is_symlink(),
            "parent_inode_unchanged": before_parent.st_ino == after_parent.st_ino,
            "parent_uid_unchanged": before_parent.st_uid == after_parent.st_uid,
            "parent_mode_unchanged": before_parent.st_mode == after_parent.st_mode,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l2_real_trusted_reader_rejects_unlinked_open_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    root = tmp_path / "l2-unlink-root"
    _secure_mkdir(root)
    env_path = root / ".env"
    _write_file(env_path, b"input=original-before-unlink\n", 0o600)
    before_parent = os.stat(root)
    expected_inode = env_path.stat().st_ino
    replacement = root / ".replacement"
    _write_file(replacement, b"input=replacement\n", 0o600)
    source_wrapper = context.source_root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    namespace = _extract_production_reader(source_wrapper, root)
    reader_path = namespace["read_trusted_path"]
    original_read = os.read
    unlinked = False

    def unlink_after_open(descriptor: int, size: int) -> bytes:
        nonlocal unlinked
        payload = original_read(descriptor, size)
        if not unlinked:
            unlinked = True
            assert os.fstat(descriptor).st_ino == expected_inode
            env_path.unlink()
            assert os.fstat(descriptor).st_nlink == 0
            env_path.symlink_to(replacement)
        return payload

    monkeypatch.setattr(os, "read", unlink_after_open)
    with pytest.raises(RuntimeError, match="^CONTROL_INPUT_CHANGED$") as error:
        reader_path(env_path)
    assert unlinked
    assert env_path.is_symlink()
    after_parent = os.stat(root)
    assert (
        after_parent.st_dev,
        after_parent.st_ino,
        after_parent.st_uid,
        after_parent.st_mode,
    ) == (
        before_parent.st_dev,
        before_parent.st_ino,
        before_parent.st_uid,
        before_parent.st_mode,
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-unlinked-open-inode.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-unlinked-open-inode-rejection",
            "entrypoint": "trusted reader extracted from proxmox-refresh-control.sh",
            "external_commands": "NONE",
            "opened_inode": expected_inode,
            "opened_inode_unlinked_during_read": unlinked,
            "replacement_path_is_symlink": env_path.is_symlink(),
            "rejection": str(error.value),
            "parent_inode_unchanged": before_parent.st_ino == after_parent.st_ino,
            "parent_uid_unchanged": before_parent.st_uid == after_parent.st_uid,
            "parent_mode_unchanged": before_parent.st_mode == after_parent.st_mode,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l2_control_lock_rejects_symlink_hardlink_and_untrusted_ancestor(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l2-lock-paths")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    lock_parent = LOCK_PATH.parent
    parent_before = os.lstat(lock_parent)
    if LOCK_PATH.exists() or LOCK_PATH.is_symlink():
        pytest.fail(
            "HARNESS_BLOCKED: a fresh Profile A container must not have a control lock file"
        )
    cases: dict[str, dict[str, object]] = {}
    link_target = tmp_path / "synthetic-lock-target"
    link_target_bytes = b"synthetic-lock-target\n"
    _write_file(link_target, link_target_bytes, 0o600)
    hardlink_source = lock_parent / f".fe01220-r1-hardlink-{uuid.uuid4()}"
    parent_was_changed = False
    try:
        os.symlink(link_target, LOCK_PATH)
        _install_docker_plan(context, [])
        symlink_started = time.monotonic()
        symlink_process = _start_script(wrapper, ["status"], package_root)
        symlink_code, symlink_output = _finish_process(
            symlink_process,
            timeout=_remaining_deadline(symlink_started, 20),
        )
        cases["symlink"] = {
            "exit_code": symlink_code,
            "reason": "CONTROL_LOCK_LOST"
            if "CONTROL_LOCK_LOST" in symlink_output
            else "UNEXPECTED",
            "docker_trace": _read_trace(),
        }
        assert symlink_code == 1 and "CONTROL_LOCK_LOST" in symlink_output
        assert cases["symlink"]["docker_trace"] == []
        assert link_target.read_bytes() == link_target_bytes
        LOCK_PATH.unlink()

        _write_file(hardlink_source, b"synthetic-hardlink-lock\n", 0o600)
        os.link(hardlink_source, LOCK_PATH)
        assert os.lstat(LOCK_PATH).st_nlink == 2
        _install_docker_plan(context, [])
        hardlink_started = time.monotonic()
        hardlink_process = _start_script(wrapper, ["status"], package_root)
        hardlink_code, hardlink_output = _finish_process(
            hardlink_process,
            timeout=_remaining_deadline(hardlink_started, 20),
        )
        cases["hardlink"] = {
            "exit_code": hardlink_code,
            "reason": "CONTROL_LOCK_LOST"
            if "CONTROL_LOCK_LOST" in hardlink_output
            else "UNEXPECTED",
            "link_count": os.lstat(LOCK_PATH).st_nlink,
            "docker_trace": _read_trace(),
        }
        assert hardlink_code == 1 and "CONTROL_LOCK_LOST" in hardlink_output
        assert cases["hardlink"]["docker_trace"] == []
        LOCK_PATH.unlink()
        hardlink_source.unlink()

        os.chmod(lock_parent, 0o777)
        parent_was_changed = True
        _install_docker_plan(context, [])
        ancestor_started = time.monotonic()
        ancestor_process = _start_script(wrapper, ["status"], package_root)
        ancestor_code, ancestor_output = _finish_process(
            ancestor_process,
            timeout=_remaining_deadline(ancestor_started, 20),
        )
        cases["untrusted_ancestor"] = {
            "exit_code": ancestor_code,
            "reason": "CONTROL_LOCK_LOST"
            if "CONTROL_LOCK_LOST" in ancestor_output
            else "UNEXPECTED",
            "docker_trace": _read_trace(),
        }
        assert ancestor_code == 1 and "CONTROL_LOCK_LOST" in ancestor_output
        assert cases["untrusted_ancestor"]["docker_trace"] == []
    finally:
        if parent_was_changed:
            os.chmod(lock_parent, stat.S_IMODE(parent_before.st_mode))
        for path in (LOCK_PATH, hardlink_source):
            try:
                path_info = os.lstat(path)
            except FileNotFoundError:
                continue
            if path.is_symlink() or stat.S_ISREG(path_info.st_mode):
                path.unlink()
    parent_after = os.lstat(lock_parent)
    assert not LOCK_PATH.exists() and not LOCK_PATH.is_symlink()
    assert (
        parent_after.st_dev,
        parent_after.st_ino,
        parent_after.st_uid,
        stat.S_IMODE(parent_after.st_mode),
    ) == (
        parent_before.st_dev,
        parent_before.st_ino,
        parent_before.st_uid,
        stat.S_IMODE(parent_before.st_mode),
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l2-lock-paths.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L2-control-lock-path-guards",
            "entrypoint": "proxmox-refresh-control.sh status",
            "external_commands": "NONE",
            "fail_closed_cases": cases,
            "lock_parent_device": parent_before.st_dev,
            "lock_parent_inode": parent_before.st_ino,
            "lock_parent_uid": parent_before.st_uid,
            "lock_parent_mode_before": stat.S_IMODE(parent_before.st_mode),
            "lock_parent_mode_after": stat.S_IMODE(parent_after.st_mode),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l4_real_enable_stops_on_real_fail_first_preflight(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    run_dir, package_root = _prepare_control_package(context, "l4-enable")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    _install_docker_plan(context, _control_steps(package_root, "enable"))
    process_started = time.monotonic()
    process = _start_script(
        wrapper,
        ["enable", "--reason", "ACTIVATION_BEGIN"],
        package_root,
    )
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 185),
    )
    calls = _read_trace()
    assert exit_code != 0
    assert "CODE: CONTROL_PRECONDITION_CHANGED" in output
    assert not GATE_PATH.exists()
    assert len(calls) == 4
    assert all(row.get("decision") == "STUB" for row in calls)
    assert not any(
        "compose up" in " ".join(str(part) for part in row.get("argv", [])) for row in calls
    )
    _write_case_evidence(
        tmp_path / "fe01220-r1-l4-enable-fail-first.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L4-enable-fail-first",
            "entrypoint": "proxmox-refresh-control.sh enable",
            "preflight": "real ubuntu-preflight.sh; stopped at missing frozen host-schema inputs",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "docker_calls_before_preflight": len(calls),
            "exit_code": exit_code,
            "docker_trace": calls,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "marker_present": False,
            "harness_result": "PASS",
            "result": "ENABLE_BLOCKED_BEFORE_WORKER_RECREATE_AND_APPLY",
        },
    )


def test_l4_profile_b_enable_success_uses_real_host_schema_preflight(
    tmp_path: Path,
) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    run_dir, package_root, image_ids = _prepare_profile_b_package(
        context, "l4-profile-b-enable-success"
    )
    api_image_id = image_ids[CONTROL_IMAGE]
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    steps = _control_steps(package_root, "enable", api_image_id=api_image_id)
    steps.extend(_profile_b_preflight_steps(package_root))
    steps.extend(
        [
            _admin_step(
                package_root,
                "inspect",
                action="enable",
                mode="preflight",
                phase="PREFLIGHT",
                previous="NONE",
                preflight_ok=False,
                api_image_id=api_image_id,
                reason="ACTIVATION_BEGIN",
                stdout=(
                    "RESULT: PASS\n"
                    "CODE: ACTIVATION_PREFLIGHT_OK\n"
                    "FENCE_STATE: CONFIRMED_FALSE\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                ),
            ),
            {
                "argv": _compose_prefix(package_root) + ["ps", "-aq", "proxmox-refresh-worker"],
                "stdout": "",
            },
            {
                "argv": _compose_prefix(package_root)
                + [
                    "up",
                    "-d",
                    "--pull",
                    "never",
                    "--no-build",
                    "--no-deps",
                    "--force-recreate",
                    "--wait",
                    "--wait-timeout",
                    "95",
                    "proxmox-refresh-worker",
                ]
            },
            {
                "argv": _compose_prefix(package_root) + ["ps", "-aq", "proxmox-refresh-worker"],
                "stdout": "b" * 64 + "\n",
            },
            {
                "argv": ["inspect", "b" * 64],
                "stdout": json.dumps(
                    [
                        {
                            "Id": "b" * 64,
                            "Image": api_image_id,
                            "Config": {
                                "Labels": {"org.opencontainers.image.revision": FROZEN_SOURCE_SHA},
                                "Cmd": ["python", "-m", "app.tasks.proxmox_refresh_scheduler"],
                                "Env": ["APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true"],
                            },
                            "State": {"Status": "running"},
                        }
                    ]
                )
                + "\n",
            },
            {"argv": ["exec", "b" * 64, "id", "-u"], "stdout": "0\n"},
            _admin_step(
                package_root,
                "apply",
                action="enable",
                phase="APPLY",
                previous="NONE",
                preflight_ok=True,
                api_image_id=api_image_id,
                worker_id="b" * 64,
                worker_env_state="ENABLED",
                reason="ACTIVATION_BEGIN",
                stdout=(
                    "RESULT: PASS\n"
                    "CODE: CONTROL_CHANGED\n"
                    "FENCE_STATE: CONFIRMED_TRUE\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n"
                ),
            ),
        ]
    )
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    process = _start_script(
        wrapper,
        ["enable", "--reason", "ACTIVATION_BEGIN"],
        package_root,
    )
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 320),
    )
    calls = _read_trace()
    assert exit_code == 0, output
    assert "CODE: ENABLE_CONFIRMED" in output
    assert "CONTROL_CODE: CONTROL_CHANGED" in output
    assert "FENCE_STATE: CONFIRMED_TRUE" in output
    assert not GATE_PATH.exists()
    assert _lock_holders(LOCK_PATH) == []
    assert len(calls) == len(steps)
    assert all(row.get("decision") == "STUB" for row in calls)
    assert [row["argv"] for row in calls[4:11]] == [step["argv"] for step in steps[4:11]]

    _write_case_evidence(
        tmp_path / "fe01220-r1-l4-profile-b-enable-success.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L4-profile-b-enable-success",
            "entrypoint": "proxmox-refresh-control.sh enable",
            "host_schema_preflight": "real-read-only-sqlalchemy-backend-and-gateway",
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "docker_trace": calls,
            "synthetic_egress_evidence": "R1_SYNTHETIC_TEST_ONLY_NO_COMPANY_APPROVAL",
            "worker_container_identity": "b" * 64,
            "exit_code": exit_code,
            "marker_present_after_success": False,
            "lock_holders_after_success": [],
            "package_credentials_path": "PRIVATE_RUN_TMPFS_NOT_RECORDED",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
        },
    )


def test_l4_enable_worker_identity_unknown_stops_before_preflight(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l4-enable-worker-unknown")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    steps = _control_steps(package_root, "enable")
    steps[-1]["exit_code"] = 1
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    process = _start_script(
        wrapper,
        ["enable", "--reason", "ACTIVATION_BEGIN"],
        package_root,
    )
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 20),
    )
    calls = _read_trace()
    assert exit_code == 1
    assert "CODE: CONTROL_WORKER_IDENTITY_UNKNOWN" in output
    assert len(calls) == 4
    assert calls[-1]["argv"] == _compose_prefix(package_root) + [
        "ps",
        "-aq",
        "proxmox-refresh-worker",
    ]
    assert all(row.get("decision") == "STUB" for row in calls)
    assert not GATE_PATH.exists()
    assert _lock_holders(LOCK_PATH) == []

    _write_case_evidence(
        tmp_path / "fe01220-r1-l4-enable-worker-unknown.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L4-enable-worker-identity-unknown",
            "entrypoint": "proxmox-refresh-control.sh enable",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "docker_trace": calls,
            "exit_code": exit_code,
            "reason": "CONTROL_WORKER_IDENTITY_UNKNOWN",
            "preflight_called": False,
            "worker_recreate_called": False,
            "apply_called": False,
            "marker_present": False,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l4_disable_applies_fence_without_platform_health_or_worker_identity(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l4-disable-worker-unknown")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    steps = _control_steps(package_root, "disable")
    steps[3]["exit_code"] = 1
    steps[4] = _admin_step(
        package_root,
        "inspect",
        mode="schema",
        worker_id="UNKNOWN",
        worker_env_state="UNKNOWN",
        stdout=steps[4]["stdout"],
    )
    steps[5] = _admin_step(
        package_root,
        "apply",
        worker_id="UNKNOWN",
        worker_env_state="UNKNOWN",
        stdout=(
            "RESULT: PASS\n"
            "CODE: CONTROL_CHANGED\n"
            "FENCE_STATE: CONFIRMED_FALSE\n"
            "DRAIN_STATE: NOT_ATTEMPTED\n"
        ),
    )
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    process = _start_script(
        wrapper,
        ["disable", "--reason", "WINDOW_END"],
        package_root,
    )
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 20),
    )
    calls = _read_trace()
    assert exit_code == 1
    assert "CODE: DISABLE_DRAIN_UNKNOWN" in output
    assert "FENCE_STATE: CONFIRMED_FALSE" in output
    assert len(calls) == 6
    assert calls[3]["argv"] == _compose_prefix(package_root) + [
        "ps",
        "-aq",
        "proxmox-refresh-worker",
    ]
    assert calls[4]["argv"][-3:] == ["inspect", "--mode", "schema"]
    assert calls[5]["argv"][-4:] == [
        "proxmox-refresh-control",
        "disable",
        "--reason",
        "WINDOW_END",
    ]
    assert all(row.get("decision") == "STUB" for row in calls)
    assert not any("ubuntu-preflight.sh" in str(row.get("argv", [])) for row in calls)
    assert not any("compose up" in " ".join(map(str, row.get("argv", []))) for row in calls)
    assert not any("compose stop" in " ".join(map(str, row.get("argv", []))) for row in calls)
    marker = json.loads(GATE_PATH.read_text(encoding="utf-8"))
    assert marker.get("phase") == "CONTROL_APPLY_STARTED"
    assert marker.get("result_code") == "DISABLE_DRAIN_UNKNOWN"
    assert _lock_holders(LOCK_PATH) == []

    _write_case_evidence(
        tmp_path / "fe01220-r1-l4-disable-health-independence.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L4-disable-independent-of-platform-health",
            "entrypoint": "proxmox-refresh-control.sh disable",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "docker_trace": calls,
            "exit_code": exit_code,
            "reason": "DISABLE_DRAIN_UNKNOWN",
            "worker_identity_known": False,
            "schema_inspect_called": True,
            "fence_apply_called": True,
            "platform_preflight_called": False,
            "marker_after_failure": marker,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l4_status_timeout_is_bounded_and_does_not_write_state(
    tmp_path: Path,
) -> None:
    if os.getenv("FE01220_R1_L4_TIMEOUT") != "1":
        pytest.skip("isolated 15-second status timeout is an explicit one-case opt-in")
    context = _integration_context("A")
    run_dir, package_root = _prepare_control_package(context, "l4-status-timeout")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    barrier_path = run_dir / "admin-status-timeout.sock"
    barrier = _SocketBarrier(barrier_path)
    registered: list[dict[str, object]] = []
    owner: subprocess.Popen[str] | None = None
    try:
        barrier.start()
        _install_docker_plan(
            context,
            _control_steps(
                package_root,
                "status",
                barrier={"socket": str(barrier_path), "event": "L4_STATUS_TIMEOUT"},
            ),
        )
        process_started = time.monotonic()
        owner = _start_script(wrapper, ["status"], package_root)
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail(
                "HARNESS_FAILURE: status wrapper exited before reaching its adapter barrier"
            )
        root_record["role"] = "bash"
        registered.append(root_record)

        event = barrier.wait(timeout=_remaining_deadline(process_started, 12))
        assert event.get("event") == "L4_STATUS_TIMEOUT"
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        adapters = [row for row in records if row["role"] == "docker-adapter"]
        assert len(adapters) == 1
        adapter = adapters[0]
        assert int(event["pid"]) == int(adapter["pid"])
        registered.extend((control_python, adapter))
        assert context.proof.get("init_enabled") is True

        exit_code, output = _finish_process(
            owner,
            timeout=_remaining_deadline(process_started, 20),
        )
        calls = _read_trace()
        elapsed = time.monotonic() - process_started
        assert exit_code == 1
        assert "CODE: CONTROL_TIMEOUT" in output
        assert 14 <= elapsed <= 20
        assert len(calls) == 4
        assert all(row.get("decision") == "STUB" for row in calls)
        assert not GATE_PATH.exists()
        assert _lock_holders(LOCK_PATH) == []
        for record in (root_record, control_python, adapter):
            assert (
                _current_process_record(
                    int(record["pid"]),
                    expected_starttime=int(record["starttime"]),
                )
                is None
            )

        _write_case_evidence(
            tmp_path / "fe01220-r1-l4-status-timeout.json",
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L4-status-timeout",
                "entrypoint": "proxmox-refresh-control.sh status",
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "processes": [
                    {key: row[key] for key in ("role", "pid", "ppid", "pgid", "sid", "starttime")}
                    for row in (root_record, control_python, adapter)
                ],
                "docker_trace": calls,
                "exit_code": exit_code,
                "reason": "CONTROL_TIMEOUT",
                "marker_present": False,
                "lock_holders_after_timeout": [],
                "elapsed_seconds": round(elapsed, 3),
                "production_deadline_seconds": 15,
                "harness_result": "PASS",
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(
                owner,
                barrier,
                registered,
                evidence_dir=context.evidence_dir,
                run_id=context.run_id,
                case="L4-status-timeout",
            )
        else:
            barrier.release()
            barrier.close()


def test_l5_real_rollback_entrypoint_retains_failure_marker_after_preflight_rejection(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l5-rollback-preflight-failure")
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    assert (package_root / "scripts" / "rollback.sh").is_file()
    _install_docker_plan(context, [])

    process_started = time.monotonic()
    process = _start_script(deploy, ["rollback"], package_root)
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 20),
    )
    calls = _read_trace()
    assert exit_code == 1
    assert "REASON: rollback operation failed" in output
    assert calls == []
    marker = json.loads(GATE_PATH.read_text(encoding="utf-8"))
    assert marker.get("version") == 2
    assert re.fullmatch(UUID_PATTERN, str(marker.get("invocation_id", "")))
    assert marker.get("action") == "rollback"
    assert marker.get("phase") == "ROLLBACK_STARTED"
    assert marker.get("result_code") == "DEPLOY_OPERATION_UNKNOWN"
    assert marker.get("service") == "rollback"
    assert marker.get("container_id") == "UNKNOWN"
    assert marker.get("source_commit") == "UNKNOWN"
    assert marker.get("image") == "UNKNOWN"
    assert marker.get("image_id") == "UNKNOWN"
    assert marker.get("compose_project") == "remote-ops-p2-003"
    assert _lock_holders(LOCK_PATH) == []

    _write_case_evidence(
        tmp_path / "fe01220-r1-l5-rollback-preflight-failure.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L5-real-rollback-fail-first-host-preflight",
            "entrypoint": "ubuntu-deploy.sh rollback -> rollback.sh",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "docker_trace": calls,
            "exit_code": exit_code,
            "marker_after_failure": marker,
            "preflight_database_input": "intentionally absent synthetic URL",
            "rollback_nested_deploy_reached": False,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


@pytest.mark.parametrize("action", ("load-images", "deploy", "validate"))
def test_l5_deploy_entrypoint_response_matrix(action: str, tmp_path: Path) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    _evidence_dir, package_root, _image_ids = _prepare_profile_b_package(context, f"l5-{action}")
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    steps = _l5_entrypoint_plan(package_root, action)
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    process = _start_script(deploy, [action], package_root)
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 360),
    )
    calls = _read_trace()
    assert len(calls) == len(steps)
    assert all(row.get("decision") == "STUB" for row in calls)
    if action == "validate":
        assert exit_code != 0
        assert calls[-1]["argv"] == _validate_compose_prefix(package_root) + ["ps", "-a"]
        assert not GATE_PATH.exists()
    else:
        assert exit_code == 0, output
        assert f"ACTION: {action}" in output
        assert not GATE_PATH.exists()
        assert _lock_holders(LOCK_PATH) == []

    _write_case_evidence(
        tmp_path / f"fe01220-r1-l5-{action}.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": f"L5-{action}-response-matrix",
            "entrypoint": f"ubuntu-deploy.sh {action}",
            "host_schema_preflight": "real-read-only-sqlalchemy-backend-and-gateway",
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "docker_trace": calls,
            "synthetic_egress_evidence": "R1_SYNTHETIC_TEST_ONLY_NO_COMPANY_APPROVAL",
            "synthetic_oci_archives": "VALIDATED_BY_UNCHANGED_IMAGE_PROVENANCE_SCRIPT",
            "exit_code": exit_code,
            "marker_present_after_case": GATE_PATH.exists(),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
            "note": (
                "validate reaches the unchanged runtime validator and stops at its injected "
                "strict-adapter ps response"
                if action == "validate"
                else "all package credentials remained in private /run tmpfs"
            ),
        },
    )


@pytest.mark.parametrize(
    "failure_case",
    (
        "rollback-kill-switch",
        "rollback-down",
        "rollback-nested-deploy-load",
        "rollback-nested-deploy-up",
        "rollback-nested-status",
        "rollback-nested-validate",
    ),
)
def test_l5_nested_rollback_failure_response_matrix(
    failure_case: str,
    tmp_path: Path,
) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    evidence_dir = context.evidence_dir / "fe01220-r1" / f"{failure_case}-{uuid.uuid4()}"
    _secure_mkdir(evidence_dir)
    private_run_root = Path("/run/fe01220-r1-packages") / context.run_id
    _secure_mkdir(private_run_root)
    pair_root = private_run_root / f"{failure_case}-{uuid.uuid4()}"
    _secure_mkdir(pair_root)
    current_dir = pair_root / "current"
    previous_dir = pair_root / "previous"
    _evidence, current_root, _current_ids = _prepare_profile_b_package(
        context,
        f"{failure_case}-current",
        package_dir=current_dir,
        evidence_dir=evidence_dir,
    )
    _evidence, previous_root, _previous_ids = _prepare_profile_b_package(
        context,
        f"{failure_case}-previous",
        source_commit=LEGACY_R2_SOURCE_SHA,
        previous=True,
        package_dir=previous_dir,
        evidence_dir=evidence_dir,
    )
    previous_manifest_sha = _sha256((previous_dir / "MANIFEST-SHA256.txt").read_bytes())
    plan = _l5_rollback_plan(current_root, previous_root, failure_case=failure_case)
    _install_docker_plan(context, plan)

    process_started = time.monotonic()
    process = _start_script(
        current_root / "scripts" / "ubuntu-deploy.sh",
        ["rollback"],
        current_root,
        extra_env={
            "PREVIOUS_PACKAGE_DIR": str(previous_dir),
            "PREVIOUS_PACKAGE_APPROVED": "YES",
            "PREVIOUS_PACKAGE_MANIFEST_SHA256": previous_manifest_sha,
        },
    )
    exit_code, _output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 1810),
    )
    calls = _read_trace()
    assert exit_code != 0
    assert len(calls) == len(plan)
    assert all(row.get("decision") == "STUB" for row in calls)
    assert calls[-1]["argv"] == plan[-1]["argv"]
    marker = json.loads(GATE_PATH.read_text(encoding="utf-8"))
    assert marker.get("version") == 2
    assert marker.get("action") == "rollback"
    assert marker.get("phase") == "ROLLBACK_STARTED"
    assert marker.get("result_code") == "DEPLOY_OPERATION_UNKNOWN"
    assert marker.get("service") == "rollback"
    assert re.fullmatch(UUID_PATTERN, str(marker.get("invocation_id", "")))
    assert _lock_holders(LOCK_PATH) == []

    _write_case_evidence(
        tmp_path / f"fe01220-r1-l5-{failure_case}.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": failure_case,
            "entrypoint": "ubuntu-deploy.sh rollback -> rollback.sh -> previous package scripts",
            "host_schema_preflight": "real-read-only-sqlalchemy-backend-and-gateway",
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "docker_trace": calls,
            "synthetic_egress_evidence": "R1_SYNTHETIC_TEST_ONLY_NO_COMPANY_APPROVAL",
            "exit_code": exit_code,
            "marker_after_failure": marker,
            "lock_holders_after_failure": [],
            "package_credentials_path": "PRIVATE_RUN_TMPFS_NOT_RECORDED",
            "previous_source_commit": LEGACY_R2_SOURCE_SHA,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
        },
    )


def test_guard_l5_docker_adapter_source_has_no_real_command_fallback() -> None:
    source = (FIXTURE_ROOT / "docker_adapter.py").read_text(encoding="utf-8")
    assert "os.exec" not in source
    assert "subprocess" not in source
    assert "FE01220_DOCKER_STUB_DENIED" in source
    assert "resolve_response(plan, command, index)" in source


def test_l5_standalone_ubuntu_validate_passes_every_runtime_check(tmp_path: Path) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _evidence_dir, package_root, _image_ids = _prepare_profile_b_package(
        context,
        "l5-ubuntu-validate-success",
    )
    validator = package_root / "scripts" / "ubuntu-validate.sh"
    steps = _ubuntu_validate_docker_steps(package_root)
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    with _SyntheticValidationListeners(package_root):
        process = _start_script(validator, [], package_root)
        exit_code, output = _finish_process(
            process,
            timeout=_remaining_deadline(process_started, 1200),
        )
    calls = _read_trace()
    assert exit_code == 0, output
    assert "RESULT: PASS" in output
    assert "ACTION: validate" in output
    assert len(calls) == len(steps)
    assert all(row.get("decision") == "STUB" for row in calls)
    assert not GATE_PATH.exists()

    _write_case_evidence(
        tmp_path / "fe01220-r1-l5-ubuntu-validate-success.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L5-standalone-ubuntu-validate-success",
            "node_id": "test_l5_standalone_ubuntu_validate_passes_every_runtime_check",
            "entrypoint": "scripts/ubuntu-validate.sh",
            "sequence": [
                "loaded-image-provenance",
                "compose-and-container-state",
                "schema-isolation-and-network-matrix",
                "runtime-image-and-Proxmox-route-provenance",
                "Guacamole-secret-identity-and-transfer-volume",
                "loopback-port-and-TLS-health",
                "four-synthetic-egress-evidence-checks",
            ],
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "host_health_responses": "SYNTHETIC_LOOPBACK_TLS_AND_LISTENERS",
            "docker_trace": calls,
            "exit_code": exit_code,
            "marker_present_after_case": GATE_PATH.exists(),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
        },
    )


def test_l5_full_rollback_success_preserves_parent_guard_until_completion(
    tmp_path: Path,
) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    evidence_dir, _current_dir, current_root, previous_dir, previous_root = (
        _prepare_profile_b_package_pair(context, "l5-rollback-success")
    )

    barrier_objects: dict[str, _SocketBarrier] = {}
    barrier_specs: dict[str, dict[str, str]] = {}
    for key in ("deploy", "status", "validate"):
        barrier_path = context.evidence_dir / f"r1rb-{context.run_id[:8]}-{key}.sock"
        barrier = _SocketBarrier(barrier_path)
        barrier.start()
        barrier_objects[key] = barrier
        barrier_specs[key] = {
            "socket": str(barrier_path),
            "event": f"L5_ROLLBACK_{key.upper()}",
        }

    steps = _l5_rollback_success_plan(
        current_root,
        previous_root,
        barriers=barrier_specs,
    )
    _install_docker_plan(context, steps)
    previous_manifest_sha = _sha256((previous_dir / "MANIFEST-SHA256.txt").read_bytes())

    process: subprocess.Popen[str] | None = None
    registered: list[dict[str, object]] = []
    barrier_states: dict[str, dict[str, object]] = {}
    barrier_positions: dict[str, int] = {}
    try:
        with _SyntheticValidationListeners(previous_root):
            process_started = time.monotonic()
            process = _start_script(
                current_root / "scripts" / "ubuntu-deploy.sh",
                ["rollback"],
                current_root,
                extra_env={
                    "PREVIOUS_PACKAGE_DIR": str(previous_dir),
                    "PREVIOUS_PACKAGE_APPROVED": "YES",
                    "PREVIOUS_PACKAGE_MANIFEST_SHA256": previous_manifest_sha,
                },
            )
            root_record = _current_process_record(process.pid)
            if root_record is None:
                pytest.fail("HARNESS_FAILURE: rollback owner exited before nested validation")
            root_record["role"] = "bash"
            registered.append(root_record)

            for key in ("deploy", "status", "validate"):
                barrier = barrier_objects[key]
                event = barrier.wait(timeout=min(600.0, _remaining_deadline(process_started, 1810)))
                assert event.get("event") == barrier_specs[key]["event"]
                known = {(int(row["pid"]), int(row["starttime"])) for row in registered}
                for row in _descendant_records(process.pid):
                    identity = (int(row["pid"]), int(row["starttime"]))
                    if identity not in known:
                        registered.append(row)
                        known.add(identity)

                marker = json.loads(GATE_PATH.read_text(encoding="utf-8"))
                assert marker.get("action") == "rollback"
                assert marker.get("phase") == "ROLLBACK_STARTED"
                assert marker.get("result_code") == "DEPLOY_OPERATION_IN_PROGRESS"
                assert _fd9_holds_lock(process.pid)
                holders = _lock_holders(LOCK_PATH)
                assert holders
                trace_at_barrier = _read_trace()
                assert trace_at_barrier
                barrier_positions[key] = int(trace_at_barrier[-1]["index"])
                barrier_states[key] = {
                    "event": event.get("event"),
                    "marker_action": marker.get("action"),
                    "marker_phase": marker.get("phase"),
                    "root_fd9_holds_lock": True,
                    "lock_holder_count": len(holders),
                    "trace_index": barrier_positions[key],
                }
                if key == "deploy":
                    assert trace_at_barrier[-1]["argv"][0] == "load"
                elif key == "status":
                    assert trace_at_barrier[-1]["argv"][-2:] == ["ps", "-a"]
                else:
                    assert trace_at_barrier[-1]["argv"][:3] == ["image", "inspect", "-f"]
                barrier.release()
                barrier.close()

            exit_code, output = _finish_process(
                process,
                timeout=_remaining_deadline(process_started, 1810),
            )
            calls = _read_trace()
            assert exit_code == 0, output
            assert "RESULT: PASS" in output
            assert "ACTION: rollback" in output
            assert len(calls) == len(steps)
            assert all(row.get("decision") == "STUB" for row in calls)
            assert barrier_positions["deploy"] < barrier_positions["status"]
            assert barrier_positions["status"] < barrier_positions["validate"]

            def trace_position(predicate: Callable[[dict[str, object]], bool]) -> int:
                for index, row in enumerate(calls):
                    if predicate(row):
                        return index
                pytest.fail("HARNESS_FAILURE: expected rollback sequence command is absent")

            kill_switch_index = trace_position(
                lambda row: "file-transfer-kill-switch" in row.get("argv", [])
            )
            down_index = trace_position(
                lambda row: row.get("argv", [])[-2:] == ["down", "--remove-orphans"]
            )
            deploy_up_index = trace_position(
                lambda row: (
                    row.get("argv", [])[-4:] == ["up", "-d", "--no-build", "--remove-orphans"]
                )
            )
            empty_probe_index = trace_position(
                lambda row: (
                    "p2-003e-empty-validator" in row.get("argv", [])
                    and "run" in row.get("argv", [])
                )
            )
            assert kill_switch_index < down_index
            assert down_index < barrier_positions["deploy"] < deploy_up_index
            assert deploy_up_index < barrier_positions["status"]
            assert barrier_positions["status"] < barrier_positions["validate"]
            assert barrier_positions["validate"] < empty_probe_index
            assert not GATE_PATH.exists()
            assert _lock_holders(LOCK_PATH) == []
            _assert_deploy_lock_reacquirable()

            _write_case_evidence(
                tmp_path / "fe01220-r1-l5-rollback-success.json",
                {
                    "schema": "fe01220-r1-linux-case-evidence-v1",
                    "run_id": context.run_id,
                    "profile": "B",
                    "source_commit": FROZEN_SOURCE_SHA,
                    "previous_source_commit": LEGACY_R2_SOURCE_SHA,
                    "case": "L5-full-rollback-success",
                    "node_id": (
                        "test_l5_full_rollback_success_preserves_parent_guard_until_completion"
                    ),
                    "entrypoint": (
                        "ubuntu-deploy.sh rollback -> rollback.sh -> previous "
                        "ubuntu-deploy.sh deploy/status/validate"
                    ),
                    "sequence": [
                        "current-package-host-schema-preflight",
                        "previous-package-Manifest-and-JAR-validation",
                        "file-transfer-kill-switch",
                        "current-compose-down",
                        "previous-package-host-schema-preflight",
                        "nested-deploy-six-loads-provenance-and-compose-up",
                        "nested-status",
                        "nested-runtime-validation-and-empty-database-probe",
                        "outer-marker-clear-and-lock-release",
                    ],
                    "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
                    "host_health_responses": "SYNTHETIC_LOOPBACK_TLS_AND_LISTENERS",
                    "barrier_states": barrier_states,
                    "barrier_trace_positions": barrier_positions,
                    "docker_trace": calls,
                    "exit_code": exit_code,
                    "marker_present_after_success": GATE_PATH.exists(),
                    "lock_holders_after_success": _lock_holders(LOCK_PATH),
                    "lock_reacquirable_after_success": True,
                    "package_credentials_path": "PRIVATE_RUN_TMPFS_NOT_RECORDED",
                    "synthetic_egress_evidence": ("R1_SYNTHETIC_TEST_ONLY_NO_COMPANY_APPROVAL"),
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "harness_result": "PASS",
                    "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
                },
            )
    finally:
        for barrier in barrier_objects.values():
            barrier.release()
            barrier.close()
        if process is not None and process.poll() is None:
            known = {(int(row["pid"]), int(row["starttime"])) for row in registered}
            for row in _descendant_records(process.pid):
                identity = (int(row["pid"]), int(row["starttime"]))
                if identity not in known:
                    registered.append(row)
                    known.add(identity)
            _cleanup_registered_processes(
                process,
                barrier_objects["deploy"],
                registered,
                evidence_dir=evidence_dir,
                run_id=context.run_id,
                case="L5-rollback-success",
            )


def test_l5_rollback_rejects_previous_manifest_jar_digest_before_down(
    tmp_path: Path,
) -> None:
    import shutil

    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    _evidence_dir, _current_dir, current_root, previous_dir, _previous_root = (
        _prepare_profile_b_package_pair(context, "l5-rollback-bad-previous-digest")
    )

    manifest_path = previous_dir / "MANIFEST-SHA256.txt"
    original_lines = manifest_path.read_text(encoding="ascii").splitlines()
    jar_entry = "extensions/remote-ops-guacamole.jar"
    rejected_digest = "0" * 64
    updated_lines: list[str] = []
    replaced = False
    for line in original_lines:
        _old_digest, separator, relative_path = line.partition("  ")
        if separator and relative_path == jar_entry:
            updated_lines.append(f"{rejected_digest}  {jar_entry}")
            replaced = True
        else:
            updated_lines.append(line)
    assert replaced
    manifest_payload = ("\n".join(updated_lines) + "\n").encode("ascii")
    manifest_path.chmod(0o600)
    manifest_path.write_bytes(manifest_payload)
    manifest_path.chmod(0o444)
    approved_manifest_sha = _sha256(manifest_payload)
    actual_jar_sha = _sha256(
        (previous_dir / "extensions" / "remote-ops-guacamole.jar").read_bytes()
    )
    assert rejected_digest != actual_jar_sha
    assert (previous_dir / "extensions" / "remote-ops-guacamole.jar.sha256").read_text(
        encoding="ascii"
    ).split()[0] == actual_jar_sha

    steps = _profile_b_host_preflight_steps(current_root)
    _install_docker_plan(context, steps)
    sha256sum = shutil.which("sha256sum")
    if not sha256sum:
        pytest.fail("HARNESS_BLOCKED: sha256sum is unavailable for the digest-gate observer")
    shim_dir = tmp_path / "rollback-digest-shim"
    _secure_mkdir(shim_dir)
    event_path = tmp_path / "rollback-digest-gate-events.txt"
    _write_file(event_path, b"", 0o600)
    manifest_absolute = (previous_dir / "MANIFEST-SHA256.txt").as_posix()
    jar_absolute = (previous_dir / "extensions" / "remote-ops-guacamole.jar").as_posix()
    shim_path = shim_dir / "sha256sum"
    shim_path.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'case "${1:-}" in\n'
        f'  "{manifest_absolute}") printf "%s\\n" "PREVIOUS_MANIFEST_SHA256" '
        f'>> "{event_path.as_posix()}" ;;\n'
        f'  "{jar_absolute}") printf "%s\\n" "PREVIOUS_JAR_SHA256" '
        f'>> "{event_path.as_posix()}" ;;\n'
        "esac\n"
        f'exec "{sha256sum}" "$@"\n',
        encoding="utf-8",
    )
    shim_path.chmod(0o700)
    process_path = f"{shim_dir}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    process_started = time.monotonic()
    process = _start_script(
        current_root / "scripts" / "ubuntu-deploy.sh",
        ["rollback"],
        current_root,
        extra_env={
            "PREVIOUS_PACKAGE_DIR": str(previous_dir),
            "PREVIOUS_PACKAGE_APPROVED": "YES",
            "PREVIOUS_PACKAGE_MANIFEST_SHA256": approved_manifest_sha,
            "PATH": process_path,
        },
    )
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 1810),
    )
    calls = _read_trace()
    assert exit_code != 0
    assert "REASON: rollback operation failed" in output
    assert len(calls) == len(steps)
    assert all(row.get("decision") == "STUB" for row in calls)
    assert calls[-1]["argv"] == steps[-1]["argv"]
    assert not any("file-transfer-kill-switch" in row.get("argv", []) for row in calls)
    assert not any(row.get("argv", [])[-2:] == ["down", "--remove-orphans"] for row in calls)
    assert not any(row.get("argv", [])[0:1] == ["load"] for row in calls)
    digest_events = event_path.read_text(encoding="ascii").splitlines()
    assert digest_events == ["PREVIOUS_MANIFEST_SHA256", "PREVIOUS_JAR_SHA256"]
    marker = _assert_l5_failure_state("rollback", "ROLLBACK_STARTED", "rollback")

    _write_case_evidence(
        tmp_path / "fe01220-r1-l5-rollback-previous-digest-rejected.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "previous_source_commit": LEGACY_R2_SOURCE_SHA,
            "case": "L5-rollback-previous-manifest-jar-digest-rejection",
            "node_id": "test_l5_rollback_rejects_previous_manifest_jar_digest_before_down",
            "entrypoint": "ubuntu-deploy.sh rollback -> rollback.sh previous-package validation",
            "sequence": [
                "current-package-host-schema-preflight",
                "rollback-host-schema-preflight",
                "previous-package-Manifest-SHA256-approval",
                "previous-JAR-sidecar-match",
                "previous-Manifest-JAR-digest-mismatch",
                "stop-before-kill-switch-down-or-nested-entrypoint",
            ],
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "docker_trace": calls,
            "previous_manifest_digest_matches_explicit_approval": True,
            "previous_manifest_jar_digest_matches_actual_jar": False,
            "previous_manifest_digest_gate_events": digest_events,
            "exit_code": exit_code,
            "marker_after_failure": marker,
            "lock_holders_after_failure": _lock_holders(LOCK_PATH),
            "lock_reacquirable_after_failure": True,
            "package_credentials_path": "PRIVATE_RUN_TMPFS_NOT_RECORDED",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
        },
    )


def test_l5_standalone_load_images_failure_retains_marker_and_releases_lock(
    tmp_path: Path,
) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    _evidence_dir, package_root, _image_ids = _prepare_profile_b_package(
        context,
        "l5-load-images-fail-first-load",
    )
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    steps = _profile_b_preflight_steps(package_root)
    steps.extend(_docker_load_steps(package_root, fail_at_first=True))
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    process = _start_script(deploy, ["load-images"], package_root)
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 1810),
    )
    calls = _read_trace()
    assert exit_code != 0
    assert "docker load failed" in output
    assert len(calls) == len(steps)
    assert all(row.get("decision") == "STUB" for row in calls)
    assert calls[-1]["exit_code"] == 1
    assert all(row.get("argv", [])[0:1] != ["load"] for row in calls[:-1])
    assert not any("up" in row.get("argv", []) for row in calls)
    marker = _assert_l5_failure_state(
        "load-images",
        "LOAD_IMAGE_STARTED",
        "docker-load",
    )

    _write_case_evidence(
        tmp_path / "fe01220-r1-l5-standalone-load-images-failure.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L5-standalone-load-images-first-load-failure",
            "node_id": ("test_l5_standalone_load_images_failure_retains_marker_and_releases_lock"),
            "entrypoint": "ubuntu-deploy.sh load-images",
            "sequence": [
                "Profile-B-host-schema-preflight",
                "first-sorted-offline-archive-load-fails",
                "stop-before-later-load-provenance-or-compose-up",
            ],
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "docker_trace": calls,
            "exit_code": exit_code,
            "marker_after_failure": marker,
            "lock_holders_after_failure": _lock_holders(LOCK_PATH),
            "lock_reacquirable_after_failure": True,
            "package_credentials_path": "PRIVATE_RUN_TMPFS_NOT_RECORDED",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
        },
    )


def test_l5_standalone_deploy_up_failure_retains_marker_and_releases_lock(
    tmp_path: Path,
) -> None:
    context = _integration_context("B")
    started = time.monotonic()
    _assert_private_runtime_paths()
    _prepare_private_gate_directory()
    _evidence_dir, package_root, _image_ids = _prepare_profile_b_package(
        context,
        "l5-deploy-up-failure",
    )
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    steps = _l5_entrypoint_plan(package_root, "deploy")
    steps[-1] = _compose_up_step(package_root, guarded=True, exit_code=1)
    _install_docker_plan(context, steps)

    process_started = time.monotonic()
    process = _start_script(deploy, ["deploy"], package_root)
    exit_code, output = _finish_process(
        process,
        timeout=_remaining_deadline(process_started, 1810),
    )
    calls = _read_trace()
    assert exit_code != 0
    assert len(calls) == len(steps)
    assert all(row.get("decision") == "STUB" for row in calls)
    assert calls[-1]["exit_code"] == 1
    assert calls[-1]["argv"] == steps[-1]["argv"]
    assert calls[-1]["argv"][-4:] == ["up", "-d", "--no-build", "--remove-orphans"]
    assert sum(row.get("argv", [])[0:1] == ["load"] for row in calls) == 6
    marker = _assert_l5_failure_state("deploy", "DEPLOY_UP_STARTED", "compose-up")

    _write_case_evidence(
        tmp_path / "fe01220-r1-l5-standalone-deploy-up-failure.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "B",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L5-standalone-deploy-compose-up-failure",
            "node_id": ("test_l5_standalone_deploy_up_failure_retains_marker_and_releases_lock"),
            "entrypoint": "ubuntu-deploy.sh deploy",
            "sequence": [
                "Profile-B-host-schema-preflight",
                "six-offline-archive-loads",
                "loaded-image-provenance",
                "top-level-Compose-up-fails",
            ],
            "docker_responses": "STRICT_STATIC_TEST_ADAPTER",
            "docker_trace": calls,
            "exit_code": exit_code,
            "marker_after_failure": marker,
            "lock_holders_after_failure": _lock_holders(LOCK_PATH),
            "lock_reacquirable_after_failure": True,
            "package_credentials_path": "PRIVATE_RUN_TMPFS_NOT_RECORDED",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
            "acceptance": "LOCAL_DISPOSABLE_TEST_ONLY",
        },
    )


def test_l3_disable_failure_updates_persistent_marker_and_blocks_retry(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    case_started = time.monotonic()
    run_dir, package_root = _prepare_control_package(context, "l3-marker-update")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    barrier_path = run_dir / "admin-apply.sock"
    barrier = _SocketBarrier(barrier_path)
    registered: list[dict[str, object]] = []
    owner: subprocess.Popen[str] | None = None
    try:
        barrier.start()
        _install_docker_plan(
            context,
            _control_steps(
                package_root,
                "disable",
                barrier={"socket": str(barrier_path), "event": "L3_MARKER_UPDATE_APPLY"},
            ),
        )
        owner_started = time.monotonic()
        owner = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail("HARNESS_FAILURE: controlled Bash entrypoint exited before marker creation")
        root_record["role"] = "bash"
        registered.append(root_record)
        event_record = barrier.wait(timeout=12)
        assert event_record.get("event") == "L3_MARKER_UPDATE_APPLY"
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        adapters = [row for row in records if row["role"] == "docker-adapter"]
        assert len(adapters) == 1
        adapter = adapters[0]
        assert int(event_record["pid"]) == int(adapter["pid"])
        registered.extend((control_python, adapter))
        marker_before = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_before.get("phase") == "CONTROL_APPLY_STARTED"
        assert marker_before.get("result_code") == "CONTROL_OPERATION_IN_PROGRESS"
        initial_trace = _read_trace()
        assert len(initial_trace) == 6

        barrier.release()
        exit_code, output = _finish_process(
            owner,
            timeout=_remaining_deadline(owner_started, 185),
        )
        marker_after = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert exit_code == 1
        assert "CODE: CONTROL_STATE_UNAVAILABLE" in output
        assert marker_after.get("phase") == "CONTROL_APPLY_STARTED"
        assert marker_after.get("result_code") == "CONTROL_STATE_UNAVAILABLE"
        failure_trace = _read_trace()
        assert len(failure_trace) == 6
        assert all(row.get("decision") == "STUB" for row in failure_trace)

        marker_bytes = GATE_PATH.read_bytes()
        _install_docker_plan(context, [])
        retry_started = time.monotonic()
        retry = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        retry_code, retry_output = _finish_process(
            retry,
            timeout=_remaining_deadline(retry_started, 185),
        )
        retry_trace = _read_trace()
        assert retry_code == 1
        assert "CODE: RESIDUAL_GATE_BLOCKED" in retry_output
        assert retry_trace == []
        assert GATE_PATH.read_bytes() == marker_bytes

        _write_case_evidence(
            tmp_path / "fe01220-r1-l3-marker-update.json",
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L3-marker-create-update-residual",
                "entrypoint": "proxmox-refresh-control.sh disable",
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "marker_at_apply_barrier": marker_before,
                "marker_after_failure": marker_after,
                "initial_docker_trace": initial_trace,
                "failure_docker_trace": failure_trace,
                "failure_exit_code": exit_code,
                "elapsed_seconds": round(time.monotonic() - case_started, 3),
                "retry_exit_code": retry_code,
                "retry_reason": "RESIDUAL_GATE_BLOCKED",
                "retry_docker_calls": len(retry_trace),
                "marker_preserved_after_retry": True,
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(
                owner,
                barrier,
                registered,
                evidence_dir=context.evidence_dir,
                run_id=context.run_id,
                case="L3-marker-update",
            )
        else:
            barrier.release()
            barrier.close()


def test_l3_malformed_marker_allows_read_only_status_and_blocks_mutation(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    _, package_root = _prepare_control_package(context, "l3-malformed-marker")
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    _prepare_private_gate_directory()
    malformed = b'{"version":2,"phase":'
    _write_file(GATE_PATH, malformed, 0o600)

    _install_docker_plan(context, _control_steps(package_root, "status"))
    status_started = time.monotonic()
    status = _start_script(wrapper, ["status"], package_root)
    status_code, status_output = _finish_process(
        status,
        timeout=_remaining_deadline(status_started, 20),
    )
    status_trace = _read_trace()
    assert status_code == 0
    assert "CODE: STATUS_OK" in status_output
    assert len(status_trace) == 4
    assert GATE_PATH.read_bytes() == malformed

    _install_docker_plan(context, [])
    mutation_started = time.monotonic()
    mutation = _start_script(
        wrapper,
        ["disable", "--reason", "WINDOW_END"],
        package_root,
    )
    mutation_code, mutation_output = _finish_process(
        mutation,
        timeout=_remaining_deadline(mutation_started, 185),
    )
    mutation_trace = _read_trace()
    assert mutation_code == 1
    assert "CODE: RESIDUAL_GATE_BLOCKED" in mutation_output
    assert mutation_trace == []
    assert GATE_PATH.read_bytes() == malformed

    _write_case_evidence(
        tmp_path / "fe01220-r1-l3-malformed-marker.json",
        {
            "schema": "fe01220-r1-linux-case-evidence-v1",
            "run_id": context.run_id,
            "profile": "A",
            "source_commit": FROZEN_SOURCE_SHA,
            "case": "L3-malformed-marker",
            "entrypoint": "proxmox-refresh-control.sh status / disable",
            "external_commands": "EXTERNAL_COMMANDS_STUBBED",
            "marker_bytes": len(malformed),
            "marker_sha256": hashlib.sha256(malformed).hexdigest(),
            "status_exit_code": status_code,
            "status_docker_trace": status_trace,
            "mutation_exit_code": mutation_code,
            "mutation_reason": "RESIDUAL_GATE_BLOCKED",
            "mutation_docker_calls": len(mutation_trace),
            "malformed_marker_preserved": True,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "harness_result": "PASS",
        },
    )


def test_l3_exact_process_interruption_leaves_retry_blocking_marker(
    tmp_path: Path,
) -> None:
    context = _integration_context("A")
    started = time.monotonic()
    target = os.getenv("FE01220_R1_L3_TARGET", "")
    if target not in {"bash-term", "python-kill"}:
        pytest.fail(
            "HARNESS_BLOCKED: set FE01220_R1_L3_TARGET to bash-term or python-kill "
            "for one fresh container run"
        )

    run_dir, package_root = _prepare_control_package(context, "l3-" + target)
    wrapper = package_root / "scripts" / "proxmox-refresh-control.sh"
    deploy = package_root / "scripts" / "ubuntu-deploy.sh"
    barrier_path = run_dir / "admin-apply.sock"
    barrier = _SocketBarrier(barrier_path)
    registered: list[dict[str, object]] = []
    observed: list[dict[str, object]] = []
    immediate_snapshots: list[dict[str, object]] = []
    owner: subprocess.Popen[str] | None = None
    try:
        barrier.start()
        _install_docker_plan(
            context,
            _control_steps(
                package_root,
                "disable",
                barrier={"socket": str(barrier_path), "event": "L3_ADMIN_APPLY"},
            ),
        )
        owner = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        root_record = _current_process_record(owner.pid)
        if root_record is None:
            pytest.fail("HARNESS_FAILURE: controlled Bash entrypoint exited before the L3 barrier")
        root_record["role"] = "bash"
        registered.append(root_record)

        event_record = barrier.wait(timeout=12)
        assert event_record.get("event") == "L3_ADMIN_APPLY"
        assert type(event_record.get("pid")) is int
        records = _descendant_records(owner.pid)
        control_python = _control_python_record(records)
        adapters = [row for row in records if row["role"] == "docker-adapter"]
        assert len(adapters) == 1
        adapter = adapters[0]
        assert int(adapter["pid"]) == event_record["pid"]
        assert control_python["pgid"] == root_record["pgid"]
        assert control_python["sid"] == root_record["sid"]
        assert adapter["pgid"] == adapter["pid"]
        assert adapter["sid"] == adapter["pid"]
        registered, observed = _l3_process_ledgers(
            records,
            [root_record, control_python, adapter],
        )
        assert context.proof.get("init_enabled") is True
        assert context.proof.get("pid_mode") == "private"
        assert _fd9_holds_lock(int(root_record["pid"]))
        assert _fd9_holds_lock(int(control_python["pid"]))
        assert GATE_PATH.is_file() and not GATE_PATH.is_symlink()
        marker_before = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_before.get("phase") == "CONTROL_APPLY_STARTED"

        initial_lock_holders = _lock_holders(LOCK_PATH)
        initial_holder_pids = {row["pid"] for row in initial_lock_holders}
        assert initial_holder_pids == {int(root_record["pid"]), int(control_python["pid"])}
        first_trace = _read_trace()
        first_trace_count = len(first_trace)

        def capture_immediately_after_signal(signum: int) -> None:
            immediate_snapshots.append(
                _write_l3_immediate_observation(
                    context,
                    target,
                    signum,
                    registered,
                    observed,
                )
            )

        if target == "bash-term":
            bash_signal = _signal_exact_process(
                root_record,
                signal.SIGTERM,
                owned_process=owner,
                after_signal=capture_immediately_after_signal,
            )
            assert immediate_snapshots
            assert (
                _current_process_record(
                    int(root_record["pid"]),
                    expected_starttime=int(root_record["starttime"]),
                )
                is None
            )
            python_current = _assert_registered_process_identity(control_python)
            assert python_current is not None
            assert python_current["ppid"] == 1
            assert _fd9_holds_lock(int(control_python["pid"]))
            adapter_current = _assert_registered_process_identity(adapter)
            assert adapter_current is not None
            holders_after_interruption = _lock_holders(LOCK_PATH)
            assert {row["pid"] for row in holders_after_interruption} == {
                int(control_python["pid"])
            }

            competitor = _start_script(deploy, ["load-images"], package_root)
            competitor_code, competitor_output = _finish_process(competitor, timeout=5)
            assert competitor_code != 0
            assert "CONTROL_LOCK_BUSY" in competitor_output
            assert len(_read_trace()) == first_trace_count
            python_signal = _signal_exact_process(control_python, signal.SIGTERM)
            bash_evidence: dict[str, object] = {
                "signal": bash_signal,
                "fd9_holder_after_signal": "control-python",
                "control_python_ppid_after_bash_term": python_current["ppid"],
                "surviving_processes": ["control-python", "docker-adapter"],
                "contender_exit_code": competitor_code,
                "contender_reason": "CONTROL_LOCK_BUSY",
            }
        else:
            python_signal = _signal_exact_process(
                control_python,
                signal.SIGKILL,
                after_signal=capture_immediately_after_signal,
            )
            assert immediate_snapshots
            shell_outcome = _wait_process_quiescence(
                root_record,
                timeout=5,
                owned_process=owner,
            )
            assert shell_outcome == "GONE"
            assert _assert_registered_process_identity(control_python) is None
            adapter_current = _assert_registered_process_identity(adapter)
            assert adapter_current is not None
            holders_after_interruption = _lock_holders(LOCK_PATH)
            assert holders_after_interruption == []
            bash_evidence = {
                "signal": "SIGKILL",
                "bash_after_python_exit": shell_outcome,
                "surviving_processes": ["docker-adapter"],
                "trace_count_at_interruption": first_trace_count,
            }

        immediate_after_signal = immediate_snapshots[0]
        immediate_marker = immediate_after_signal.get("marker")
        assert isinstance(immediate_marker, dict)
        assert immediate_marker.get("status") == "PRESENT"
        immediate_parsed = immediate_marker.get("parsed")
        assert isinstance(immediate_parsed, dict)
        assert immediate_parsed.get("phase") == "CONTROL_APPLY_STARTED"
        assert immediate_after_signal.get("pre_signal_descendant_identities") == observed
        assert len(immediate_after_signal.get("observed_processes", [])) == len(observed)
        if _unowned_observed_processes(observed, registered):
            pytest.fail(
                "HARNESS_BLOCKED: an unowned pre-signal child requires outer "
                "exact-container cleanup"
            )

        adapter_orphan = _assert_registered_process_identity(adapter)
        assert adapter_orphan is not None and adapter_orphan["ppid"] == 1
        barrier.release()
        adapter_outcome = _wait_process_quiescence(adapter, timeout=5)
        if adapter_outcome != "GONE":
            adapter_cleanup = _signal_exact_process(adapter, signal.SIGTERM)
        else:
            adapter_cleanup = {"signal": "NONE", "already_gone": True, "escalated": False}
        assert (
            _current_process_record(
                int(control_python["pid"]),
                expected_starttime=int(control_python["starttime"]),
            )
            is None
        )
        assert (
            _current_process_record(
                int(adapter["pid"]),
                expected_starttime=int(adapter["starttime"]),
            )
            is None
        )
        assert (
            _current_process_record(
                int(root_record["pid"]),
                expected_starttime=int(root_record["starttime"]),
            )
            is None
        )
        assert _lock_holders(LOCK_PATH) == []

        post_cleanup_observation = _collect_l3_observation(registered, observed)
        post_cleanup_marker = post_cleanup_observation.get("marker")
        assert isinstance(post_cleanup_marker, dict)
        assert post_cleanup_marker.get("status") == "PRESENT"
        post_cleanup_parsed = post_cleanup_marker.get("parsed")
        assert isinstance(post_cleanup_parsed, dict)
        assert post_cleanup_parsed.get("phase") == "CONTROL_APPLY_STARTED"
        marker_bytes_after_cleanup = base64.b64decode(
            str(post_cleanup_marker["raw_base64"]), validate=True
        )

        _install_docker_plan(context, _control_steps(package_root, "status"))
        status_started = time.monotonic()
        status_process = _start_script(wrapper, ["status"], package_root)
        status_code, status_output = _finish_process(
            status_process,
            timeout=_remaining_deadline(status_started, 20),
        )
        status_trace = _read_trace()
        assert status_code == 0
        assert "CODE: STATUS_OK" in status_output
        assert len(status_trace) == 4
        assert GATE_PATH.read_bytes() == marker_bytes_after_cleanup

        _install_docker_plan(context, _control_steps(package_root, "disable"))
        retry_started = time.monotonic()
        retry = _start_script(
            wrapper,
            ["disable", "--reason", "WINDOW_END"],
            package_root,
        )
        retry_code, retry_output = _finish_process(
            retry,
            timeout=_remaining_deadline(retry_started, 185),
        )
        retry_trace = _read_trace()
        assert retry_code != 0
        assert "CODE: RESIDUAL_GATE_BLOCKED" in retry_output
        assert retry_trace == []
        marker_after_retry = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        assert marker_after_retry.get("phase") == "CONTROL_APPLY_STARTED"
        assert GATE_PATH.read_bytes() == marker_bytes_after_cleanup

        _write_case_evidence(
            tmp_path / ("fe01220-r1-l3-" + target + ".json"),
            {
                "schema": "fe01220-r1-linux-case-evidence-v1",
                "run_id": context.run_id,
                "profile": "A",
                "source_commit": FROZEN_SOURCE_SHA,
                "case": "L3-exact-process-interruption",
                "scenario": target,
                "entrypoint": "proxmox-refresh-control.sh disable",
                "host_inspect_init_enabled": True,
                "external_commands": "EXTERNAL_COMMANDS_STUBBED",
                "processes": [
                    {key: row[key] for key in ("role", "pid", "ppid", "pgid", "sid", "starttime")}
                    for row in (root_record, control_python, adapter)
                ],
                "pre_signal_descendants": observed,
                "marker_before_interruption": marker_before,
                "immediate_after_signal": immediate_after_signal,
                "post_cleanup_observation": post_cleanup_observation,
                "initial_lock_holders": initial_lock_holders,
                "lock_holders_after_interruption": holders_after_interruption,
                "initial_docker_trace": first_trace,
                "bash_interruption": bash_evidence,
                "python_interruption": python_signal,
                "docker_adapter_ppid_after_control_python_exit": adapter_orphan["ppid"],
                "docker_adapter_cleanup": adapter_cleanup,
                "marker_after_cleanup": "CONTROL_APPLY_STARTED",
                "residual_status_exit_code": status_code,
                "residual_status_docker_calls": len(status_trace),
                "status_preserved_marker": True,
                "status_docker_trace": status_trace,
                "retry_exit_code": retry_code,
                "retry_reason": "RESIDUAL_GATE_BLOCKED",
                "retry_docker_calls": len(retry_trace),
                "marker_retained_after_retry": True,
                "container_must_be_destroyed": True,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "harness_result": "PASS",
            },
        )
    finally:
        if owner is not None:
            _cleanup_registered_processes(
                owner,
                barrier,
                registered,
                observed=observed,
                evidence_dir=context.evidence_dir,
                run_id=context.run_id,
                case="L3-process-interruption",
            )
        else:
            barrier.release()
            barrier.close()
