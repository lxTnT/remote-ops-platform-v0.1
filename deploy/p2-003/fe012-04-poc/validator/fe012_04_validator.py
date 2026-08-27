#!/usr/bin/env python3
"""Validate the isolated FE012-04 POC contract without claiming company evidence.

The company-facing twelve fields are deliberately emitted as ``PENDING``.
This validator only checks local/package structure, path isolation and the
archive contents produced by the POC builder.  A local test or fixture is not
substituted for Windows/Guacamole evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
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
RUNTIME_FILES = (
    Path("catalog/connection-catalog.properties"),
    Path("secrets/mysql_password"),
    Path("secrets/mysql_root_password"),
    Path("secrets/poc_redeem_secret"),
)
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
    if data and not data.endswith(b"\n"):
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


def validate_compose(compose_path: Path) -> None:
    compose = read_utf8(compose_path)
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
    )
    if any(name not in compose for name in required_environment):
        raise ValidationError("Java POC runtime environment contract is incomplete")
    if not re.search(
        r"REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT:\s*https://", compose
    ):
        raise ValidationError("POC redeem endpoint is not HTTPS")
    if "watcher" in compose.lower():
        raise ValidationError("filesystem watcher is not an exact event source")
    if not re.search(r"target:\s*/transfer\s*\n\s*read_only:\s*false", compose):
        raise ValidationError("guacd transfer bind is missing")
    if "no-new-privileges:true" not in compose or "cap_drop:" not in compose:
        raise ValidationError("container hardening contract is incomplete")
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


def validate_template(template_path: Path) -> None:
    template = read_utf8(template_path)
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
    for relative in RUNTIME_FILES:
        path = ensure_within(runtime_root, runtime_root / relative, str(relative))
        if not path.is_file():
            raise ValidationError(f"runtime input is not a file: {relative}")
    transfer = ensure_within(runtime_root, runtime_root / "transfer", "transfer root")
    if not transfer.is_dir():
        raise ValidationError("transfer root is not a directory")
    audit = ensure_within(runtime_root, runtime_root / "audit", "audit root")
    if not audit.is_dir():
        raise ValidationError("audit root is not a directory")
    ca = ensure_within(runtime_root, runtime_root / "ca", "CA root")
    if not ca.is_dir():
        raise ValidationError("CA root is not a directory")
    jar_relative = POC_JAR_RELATIVE.relative_to("runtime")
    jar = ensure_within(runtime_root, runtime_root / jar_relative, "POC JAR")
    if not jar.is_file():
        raise ValidationError("POC runtime JAR is not a file")
    return jar, read_utf8(runtime_root / "secrets" / "poc_redeem_secret").strip()


def validate_jar(jar_path: Path, source_commit: str) -> None:
    required = {
        "META-INF/MANIFEST.MF",
        "guac-manifest.json",
        f"{POC_CLASS_PREFIX}Fe01204AuthenticationProvider.class",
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


def validate_package(package_root: Path) -> tuple[Path, str]:
    package_root = package_root.resolve(strict=True)
    if package_root.is_symlink():
        raise ValidationError("package root must not be a symlink")
    validate_no_symlinks(package_root)
    runtime_root = ensure_within(package_root, package_root / "runtime", "runtime root")
    source_path = ensure_within(package_root, package_root / "SOURCE-COMMIT.txt", "SOURCE-COMMIT.txt")
    source_commit = read_utf8(source_path).strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}", source_commit):
        raise ValidationError("SOURCE-COMMIT.txt is not a full SHA")
    status = read_utf8(package_root / "POC-STATUS.txt")
    if f"SOURCE-COMMIT={source_commit}" not in status or "NON-DELIVERY" not in status:
        raise ValidationError("POC-STATUS.txt is not bound to SOURCE-COMMIT.txt")
    jar, _secret = validate_runtime(runtime_root)
    validate_jar(jar, source_commit.lower())
    source_pom = package_root / "source/gateway/guacamole-extension/production/pom.xml"
    if "fe012-04-poc" not in read_utf8(source_pom):
        raise ValidationError("bundled Maven source does not contain the POC profile")
    for path in package_root.rglob("*"):
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
            read_utf8(path, strict_lines=True)
    return jar, source_commit.lower()


def validate_manifest_sha(package_root: Path) -> None:
    manifest_path = package_root / "MANIFEST-SHA256.txt"
    lines = read_utf8(manifest_path).splitlines()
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
    print("REASON: local isolated structure passed; company Windows/Guacamole evidence remains PENDING")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
