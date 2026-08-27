#!/usr/bin/env python3
"""Validate the isolated FE012-04 POC without claiming company evidence.

The package validator accepts only empty runtime placeholders.  The runtime
validator accepts generated secrets and operator-supplied input only after
``prepare.sh`` has run.  The two states are intentionally separate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import zipfile
from pathlib import Path

COMPANY_FIELDS = (
    "POC_PACKAGE_OR_SOURCE_MATCH",
    "DYNAMIC_LEASE_POLICY",
    "WINDOWS_VIRTUAL_DRIVE",
    "UPLOAD_EVENT_ACCURATE",
    "DOWNLOAD_EVENT_ACCURATE",
    "DIRECTION_BLOCKING",
    "CONCURRENCY_LIMIT",
    "GLOBAL_CANCEL",
    "AUDIT_FAIL_CLOSED",
    "LEASE_DIRECTORY_ISOLATION",
    "CLEANUP_WITHOUT_RDP_BREAK",
    "POC_RESULT",
)

LOCAL_FIELDS = (
    "LOCAL_CONTRACT_SCOPE",
    "LOCAL_CONTRACT_COMPOSE_ISOLATION",
    "LOCAL_CONTRACT_RUNTIME_REALPATH",
    "LOCAL_CONTRACT_COMPANION_TLS",
    "LOCAL_CONTRACT_JAR_BINDING",
    "LOCAL_CONTRACT_ARCHIVE_ENTRIES",
    "LOCAL_CONTRACT_EXACT_PROTOCOL_SOURCE",
)

POC_PROVIDER = "org.apache.guacamole.remoteops.poc.Fe01204AuthenticationProvider"
POC_CLASS_PREFIX = "org/apache/guacamole/remoteops/poc/"
POC_JAR_RELATIVE = Path("runtime/extension/remote-ops-fe012-04-poc.jar")
SECRET_NAMES = ("mysql_password", "mysql_root_password", "poc_redeem_secret")
IMAGE_KEYS = ("GUACAMOLE", "GUACD", "MYSQL", "COMPANION")
LEASE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
TEXT_SUFFIXES = {
    ".example",
    ".json",
    ".md",
    ".properties",
    ".ps1",
    ".py",
    ".sh",
    ".txt",
    ".yml",
    ".yaml",
}
FORMAL_MATERIAL_RE = re.compile(
    r"(?:deploy/p2-003/(?:extensions|runtime)|remote-ops-guacamole\.jar|guac-mysql-data)",
    re.IGNORECASE,
)


class ValidationError(RuntimeError):
    """A safe, user-actionable local contract failure."""


def fail(message: str) -> int:
    print("RESULT: FAIL")
    print(f"REASON: {message}", file=sys.stderr)
    return 1


def read_utf8(path: Path, *, strict_lines: bool = False) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        raise ValidationError(f"UTF-8 BOM is forbidden: {path}")
    if strict_lines and b"\r" in data:
        raise ValidationError(f"CRLF/CR is forbidden: {path}")
    if strict_lines and (not data or not data.endswith(b"\n")):
        raise ValidationError(f"final LF is missing: {path}")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError(f"file is not strict UTF-8: {path}") from error


def ensure_within(root: Path, candidate: Path, label: str) -> Path:
    requested_root = root.absolute()
    if requested_root.is_symlink():
        raise ValidationError(f"{label} root is a symlink")
    root = requested_root.resolve(strict=True)
    requested = candidate.absolute()
    if requested.is_symlink():
        raise ValidationError(f"{label} is a symlink")
    try:
        resolved = requested.resolve(strict=True)
    except FileNotFoundError as error:
        raise ValidationError(f"{label} is missing: {candidate}") from error
    if resolved != requested:
        raise ValidationError(f"{label} resolves through a symlink")
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ValidationError(f"{label} escapes the isolated runtime root") from error
    return resolved


def validate_no_symlinks(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValidationError(f"symlink is forbidden in POC package/runtime: {path}")


def validate_env_example(path: Path) -> dict[str, str]:
    text = read_utf8(path, strict_lines=True)
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValidationError(f"invalid .env.example line: {line}")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z0-9_]+", key):
            raise ValidationError(f"invalid .env.example key: {key}")
        values[key] = value
    for suffix in IMAGE_KEYS:
        image_key = f"FE012_04_POC_{suffix}_IMAGE"
        digest_key = f"{image_key}_DIGEST"
        image = values.get(image_key, "")
        digest = values.get(digest_key, "")
        if not image or "@" in image or not re.fullmatch(r"[A-Za-z0-9./:_-]+", image):
            raise ValidationError(f"{image_key} must be a name without a mutable tag digest")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValidationError(f"{digest_key} is not a fixed SHA-256 digest")
    if FORMAL_MATERIAL_RE.search(text):
        raise ValidationError(".env.example references formal P2-003 material")
    if re.search(r"(?i)(POC-FIXTURE|synthetic\.invalid|CHANGE-ME)", text):
        raise ValidationError(".env.example contains fixture or synthetic deployment input")
    return values


def validate_compose(compose_path: Path) -> None:
    compose = read_utf8(compose_path, strict_lines=True)
    if not re.search(r"^name:\s*\$\{FE012_04_POC_COMPOSE_PROJECT_NAME", compose, re.MULTILINE):
        raise ValidationError("Compose project name is not parameterized in the FE012-04 namespace")
    if "remote-ops-fe012-04-poc-" not in compose:
        raise ValidationError("POC Compose resources are not explicitly namespaced")
    if FORMAL_MATERIAL_RE.search(compose):
        raise ValidationError("formal P2-003 material is referenced by isolated Compose")
    if re.search(r"(?:0\.0\.0\.0|\[::\]):", compose):
        raise ValidationError("public host binding is present")
    if "build:" not in compose or "dockerfile: companion/Dockerfile" not in compose:
        raise ValidationError("isolated companion build is missing")
    if "POC_BIND_HOST: 0.0.0.0" not in compose:
        raise ValidationError("companion bind contract is missing")
    if "REMOTE_OPS_POC_" in compose:
        raise ValidationError("legacy non-isolated Java environment name is present")
    required_environment = (
        "REMOTE_OPS_FE01204_POC_RUNTIME_ROOT",
        "REMOTE_OPS_FE01204_POC_CATALOG_PATH",
        "REMOTE_OPS_FE01204_POC_AUDIT_PATH",
        "REMOTE_OPS_FE01204_POC_TRANSFER_ROOT",
        "REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT",
        "REMOTE_OPS_FE01204_POC_REDEEM_CA",
        "REMOTE_OPS_FE01204_POC_STATUS_ENDPOINT",
        "REMOTE_OPS_FE01204_POC_STATUS_POLL_MILLIS",
    )
    if any(name not in compose for name in required_environment):
        raise ValidationError("Java POC runtime environment contract is incomplete")
    for environment_name in ("REDEEM_ENDPOINT", "STATUS_ENDPOINT"):
        if not re.search(
            rf"REMOTE_OPS_FE01204_POC_{environment_name}:\s*https://", compose
        ):
            raise ValidationError(f"POC {environment_name.lower()} is not HTTPS")
    if "watcher" in compose.lower():
        raise ValidationError("filesystem watcher is not an exact event source")
    if not re.search(r"target:\s*/poc-runtime/transfer\s*\n\s*read_only:\s*false", compose):
        raise ValidationError("guacd transfer bind is missing")
    if "no-new-privileges:true" not in compose or "cap_drop:" not in compose:
        raise ValidationError("container hardening contract is incomplete")
    if not re.search(r"entrypoint:\s*\n\s*- /bin/sh", compose):
        raise ValidationError("Guacamole wrapper is not invoked through /bin/sh")
    if not re.search(r"pull_policy:\s*never", compose):
        raise ValidationError("offline image pull policy is missing")
    image_lines = [line for line in compose.splitlines() if re.match(r"\s*image:", line)]
    if len(image_lines) != 4 or any("_IMAGE_DIGEST" not in line for line in image_lines):
        raise ValidationError("every service image must use its fixed digest variable")
    if "source: ${FE012_04_POC_RUNTIME_ROOT_HOST_PATH" in compose:
        raise ValidationError("broad runtime bind mount is forbidden")
    for line in compose.splitlines():
        if re.search(r"^\s*source:\s*(?:/|[A-Za-z]:[\\/])", line):
            raise ValidationError("absolute host bind path is forbidden")
        if re.search(r"^\s*source:.*\.\.[\\/]", line):
            raise ValidationError("traversing host bind path is forbidden")
    if re.search(
        r"^\s*FE012_04_POC_(?:MYSQL_PASSWORD|MYSQL_ROOT_PASSWORD|REDEEM_SECRET)=",
        compose,
        re.MULTILINE,
    ):
        raise ValidationError("inline secret environment variable is forbidden")
    if re.search(r"target:\s*/poc-runtime/.*companion-key|companion-key\.pem.*read_only:\s*false", compose):
        raise ValidationError("Guacamole/companion TLS private-key exposure is invalid")


def validate_template(template_path: Path) -> None:
    template = read_utf8(template_path, strict_lines=True)
    missing = [
        field
        for field in COMPANY_FIELDS
        if not re.search(rf"^{field}=PENDING$", template, re.MULTILINE)
    ]
    if missing:
        raise ValidationError(
            "12-field template must initialize every company field to PENDING: "
            + ", ".join(missing)
        )


def validate_runtime(runtime_root: Path) -> tuple[Path, str]:
    requested_root = runtime_root.absolute()
    if requested_root.is_symlink():
        raise ValidationError("runtime root must not be a symlink")
    runtime_root = requested_root.resolve(strict=True)
    validate_no_symlinks(runtime_root)
    for relative in (
        Path("catalog/connection-catalog.properties"),
        Path("audit/audit.jsonl"),
        Path("ca/companion-ca.pem"),
        Path("ca/companion-key.pem"),
        Path("input/rdp_host"),
        Path("input/rdp_username"),
        Path("input/rdp_password"),
    ):
        path = ensure_within(runtime_root, runtime_root / relative, str(relative))
        if not path.is_file():
            raise ValidationError(f"runtime input is not a file: {relative}")
    for name in SECRET_NAMES:
        path = ensure_within(runtime_root, runtime_root / "secrets" / name, f"secret {name}")
        if not path.is_file() or not re.fullmatch(
            r"[0-9a-f]{64}\n", read_utf8(path, strict_lines=True)
        ):
            raise ValidationError(f"runtime secret is not a generated 256-bit value: {name}")
    catalog = read_utf8(
        runtime_root / "catalog/connection-catalog.properties", strict_lines=True
    )
    if re.search(r"(?i)synthetic\.invalid|POC-FIXTURE|CHANGE-ME", catalog):
        raise ValidationError("runtime catalog contains fixture/synthetic input")
    host = read_utf8(runtime_root / "input/rdp_host", strict_lines=True).strip()
    if not host or re.search(r"(?i)synthetic|\.invalid$|^(localhost|127\.|0\.0\.0\.0|::1)$", host):
        raise ValidationError("runtime RDP host is synthetic or loopback")
    transfer = ensure_within(runtime_root, runtime_root / "transfer", "transfer root")
    audit = ensure_within(runtime_root, runtime_root / "audit", "audit root")
    ca = ensure_within(runtime_root, runtime_root / "ca", "CA root")
    for directory, label in ((transfer, "transfer root"), (audit, "audit root"), (ca, "CA root")):
        if not directory.is_dir():
            raise ValidationError(f"{label} is not a directory")
    if os.name != "nt":
        transfer_stat = transfer.stat()
        if stat.S_IMODE(transfer_stat.st_mode) != 0o555 or transfer_stat.st_uid != 0:
            raise ValidationError("transfer root must be root-owned mode 0555")
    leases: list[Path] = []
    for entry in transfer.iterdir():
        if entry.name == ".keep":
            if entry.is_symlink() or not entry.is_file():
                raise ValidationError("transfer root placeholder is not a file")
            continue
        if entry.is_symlink() or not entry.is_dir():
            raise ValidationError("transfer root contains a non-directory entry")
        leases.append(entry)
    if not leases:
        raise ValidationError("transfer root has no pre-created lease directory")
    for lease in leases:
        if not LEASE_PATTERN.fullmatch(lease.name) or not lease.is_dir() or lease.is_symlink():
            raise ValidationError("transfer root contains an invalid lease entry")
        if os.name != "nt" and stat.S_IMODE(lease.stat().st_mode) != 0o700:
            raise ValidationError("lease directory must be mode 0700")
    jar = ensure_within(runtime_root, runtime_root / "extension/remote-ops-fe012-04-poc.jar", "POC JAR")
    if not jar.is_file():
        raise ValidationError("POC runtime JAR is not a file")
    return jar, (runtime_root / "secrets/poc_redeem_secret").read_text().strip()


def validate_package_runtime(package_root: Path) -> Path:
    runtime_root = ensure_within(package_root, package_root / "runtime", "runtime root")
    allowed = {
        "catalog": {".keep"},
        "secrets": {".keep"},
        "ca": {".keep", "README.txt"},
        "audit": {".keep"},
        "transfer": {".keep"},
        "input": {".keep", "README.txt"},
        "extension": {"remote-ops-fe012-04-poc.jar"},
    }
    for directory, names in allowed.items():
        path = ensure_within(runtime_root, runtime_root / directory, f"runtime/{directory}")
        if not path.is_dir():
            raise ValidationError(f"runtime/{directory} is not a directory")
        actual = {child.name for child in path.iterdir()}
        if not actual.issubset(names):
            raise ValidationError(f"runtime/{directory} contains non-placeholder material")
        if ".keep" not in actual and directory != "extension":
            raise ValidationError(f"runtime/{directory} is missing .keep")
    jar = ensure_within(runtime_root, runtime_root / "extension/remote-ops-fe012-04-poc.jar", "POC JAR")
    for name in SECRET_NAMES:
        if (runtime_root / "secrets" / name).exists():
            raise ValidationError("package contains a secret value")
    if any(path.name not in {".keep", "README.txt"} for path in (runtime_root / "ca").iterdir()):
        raise ValidationError("package contains a CA/private key")
    input_dir = runtime_root / "input"
    for path in input_dir.iterdir():
        if path.name not in {".keep", "README.txt"}:
            raise ValidationError("package contains operator RDP input")
    return jar


def validate_jar(jar_path: Path, source_commit: str) -> None:
    required = {
        "META-INF/MANIFEST.MF",
        "guac-manifest.json",
        f"{POC_CLASS_PREFIX}Fe01204AuthenticationProvider.class",
        f"{POC_CLASS_PREFIX}Fe01204CompanionMonitor.class",
        f"{POC_CLASS_PREFIX}Fe01204TransferSocket.class",
        f"{POC_CLASS_PREFIX}Fe01204TransferDirectoryGuard.class",
        f"{POC_CLASS_PREFIX}Fe01204JsonCodec.class",
    }
    try:
        with zipfile.ZipFile(jar_path) as jar:
            names = set(jar.namelist())
            missing = sorted(required - names)
            if missing:
                raise ValidationError("POC JAR entries are missing: " + ", ".join(missing))
            manifest = jar.read("META-INF/MANIFEST.MF").decode("utf-8")
            if not re.search(
                rf"(?m)^RemoteOps-Source-Commit:\s*{re.escape(source_commit)}\s*$",
                manifest,
            ):
                raise ValidationError("POC JAR source commit does not match SOURCE-COMMIT.txt")
            guac_manifest = json.loads(jar.read("guac-manifest.json").decode("utf-8"))
            providers = guac_manifest.get("authProviders", [])
            if POC_PROVIDER not in providers:
                raise ValidationError("POC root guac-manifest does not register the POC provider")
    except ValidationError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, zipfile.BadZipFile) as error:
        raise ValidationError(f"POC JAR inspection failed: {error}") from error


def validate_images(package_root: Path) -> None:
    manifest = package_root / "images/IMAGE-MANIFEST.txt"
    tarball = package_root / "images/remote-ops-fe012-04-poc-companion.tar"
    text = read_utf8(manifest, strict_lines=True)
    companion = re.search(
        r"(?m)^companion-image=([A-Za-z0-9./:_-]+)$", text
    )
    if companion is None:
        raise ValidationError("companion image name is missing")
    companion_digest = re.search(
        r"(?m)^companion-image-digest=(sha256:[0-9a-f]{64})$", text
    )
    if companion_digest is None:
        raise ValidationError("companion image digest is missing")
    if not re.search(r"(?m)^maven-image=maven:3\.9-eclipse-temurin-8@sha256:[0-9a-f]{64}$", text):
        raise ValidationError("Maven builder image is not fixed to a digest")
    if not re.search(r"(?m)^python-image=python:3\.12-alpine@sha256:[0-9a-f]{64}$", text):
        raise ValidationError("Python base image is not fixed to a digest")
    for image_name in ("guacamole-image", "guacd-image", "mysql-image"):
        if not re.search(
            rf"(?m)^{image_name}=[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{{64}}$", text
        ):
            raise ValidationError(f"{image_name} is not fixed to a digest")
    if not re.search(r"(?m)^companion-tar-sha256=[0-9a-f]{64}$", text):
        raise ValidationError("companion image tar digest is missing")
    if not tarball.is_file():
        raise ValidationError("companion image tar is missing")
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    recorded = re.search(r"(?m)^companion-tar-sha256=([0-9a-f]{64})$", text)
    if recorded is None or recorded.group(1) != digest:
        raise ValidationError("companion image tar SHA does not match IMAGE-MANIFEST.txt")
    env = validate_env_example(package_root / ".env.example")
    if env.get("FE012_04_POC_COMPANION_IMAGE") != companion.group(1):
        raise ValidationError("companion image name does not match .env.example")
    if env.get("FE012_04_POC_COMPANION_IMAGE_DIGEST") != companion_digest.group(1):
        raise ValidationError("companion image digest does not match .env.example")


def validate_package(package_root: Path) -> tuple[Path, str]:
    package_root = package_root.resolve(strict=True)
    if package_root.is_symlink():
        raise ValidationError("package root must not be a symlink")
    validate_no_symlinks(package_root)
    source_path = ensure_within(package_root, package_root / "SOURCE-COMMIT.txt", "SOURCE-COMMIT.txt")
    source_commit = read_utf8(source_path, strict_lines=True).strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}", source_commit):
        raise ValidationError("SOURCE-COMMIT.txt is not a full SHA")
    status = read_utf8(package_root / "POC-STATUS.txt", strict_lines=True)
    if f"SOURCE-COMMIT={source_commit}" not in status or "NON-DELIVERY" not in status:
        raise ValidationError("POC-STATUS.txt is not bound to SOURCE-COMMIT.txt")
    validate_env_example(package_root / ".env.example")
    validate_compose(package_root / "docker-compose.yml")
    validate_template(package_root / "templates/POC-12-FIELDS.template.md")
    jar = validate_package_runtime(package_root)
    validate_jar(jar, source_commit.lower())
    validate_images(package_root)
    source_pom = package_root / "source/gateway/guacamole-extension/production/pom.xml"
    if "fe012-04-poc" not in read_utf8(source_pom, strict_lines=True):
        raise ValidationError("bundled Maven source does not contain the POC profile")
    for path in package_root.rglob("*"):
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
            read_utf8(path, strict_lines=True)
    return jar, source_commit.lower()


def validate_manifest_sha(package_root: Path) -> None:
    manifest_path = package_root / "MANIFEST-SHA256.txt"
    lines = read_utf8(manifest_path, strict_lines=True).splitlines()
    listed: dict[str, str] = {}
    for line in lines:
        match = re.fullmatch(r"([0-9a-fA-F]{64})  ([^\s].*)", line)
        if match is None:
            raise ValidationError(f"invalid MANIFEST-SHA256 line: {line}")
        digest, relative = match.groups()
        if relative == "MANIFEST-SHA256.txt" or relative in listed:
            raise ValidationError(f"duplicate/self MANIFEST-SHA256 path: {relative}")
        candidate = ensure_within(package_root, package_root / relative, "Manifest entry")
        if not candidate.is_file():
            raise ValidationError(f"Manifest entry is not a file: {relative}")
        actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
        if actual != digest.lower():
            raise ValidationError(f"Manifest SHA mismatch: {relative}")
        listed[relative] = digest.lower()
    actual_files = {
        path.relative_to(package_root).as_posix()
        for path in package_root.rglob("*")
        if path.is_file() and path.name != "MANIFEST-SHA256.txt"
    }
    if actual_files != set(listed):
        raise ValidationError("Manifest file set does not match package file set")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compose-file", type=Path, required=True)
    parser.add_argument("--report-template", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--package-root", type=Path)
    args = parser.parse_args()
    try:
        validate_compose(args.compose_file)
        validate_template(args.report_template)
        package_jar = None
        if args.package_root is not None:
            package_jar, _ = validate_package(args.package_root)
            validate_manifest_sha(args.package_root)
        if args.runtime_root is not None:
            runtime_jar, _ = validate_runtime(args.runtime_root)
            if package_jar is not None and runtime_jar.name != package_jar.name:
                raise ValidationError("runtime JAR does not match package JAR")
    except (OSError, ValidationError) as error:
        return fail(str(error))

    local = {
        "LOCAL_CONTRACT_SCOPE": "PASS",
        "LOCAL_CONTRACT_COMPOSE_ISOLATION": "PASS",
        "LOCAL_CONTRACT_RUNTIME_REALPATH": "PASS" if args.runtime_root or args.package_root else "PENDING",
        "LOCAL_CONTRACT_COMPANION_TLS": "PASS",
        "LOCAL_CONTRACT_JAR_BINDING": "PASS" if args.runtime_root or args.package_root else "PENDING",
        "LOCAL_CONTRACT_ARCHIVE_ENTRIES": "PASS" if args.package_root else "PENDING",
        "LOCAL_CONTRACT_EXACT_PROTOCOL_SOURCE": "PENDING",
    }
    print("FE012-04 LOCAL CONTRACT GATE")
    for field in LOCAL_FIELDS:
        print(f"{field}={local[field]}")
    print("FE012-04 COMPANY EVIDENCE FIELDS")
    for field in COMPANY_FIELDS:
        print(f"{field}=PENDING")
    print("RESULT: PASS")
    print("REASON: local isolated contract passed; company Windows/Guacamole evidence remains PENDING")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
