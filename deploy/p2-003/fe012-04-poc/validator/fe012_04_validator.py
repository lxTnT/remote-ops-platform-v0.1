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
import tarfile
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
POC_PROJECT_NAME = "remote-ops-fe012-04-poc-v0-5-5-rc3"
POC_VOLUME_NAME = "remote-ops-fe012-04-poc-v0-5-5-rc3-mysql-data"
POC_INGRESS_NAMES = {
    "companion": "remote-ops-fe012-04-poc-v0-5-5-rc3-companion-ingress",
    "guacamole": "remote-ops-fe012-04-poc-v0-5-5-rc3-guacamole-ingress",
}
POC_SCHEMA_RELATIVE = Path("schema/guacamole-auth-jdbc-mysql-1.6.0.sql")
POC_RUNTIME_GATE_RELATIVE = Path("tools/validate-package-runtime.ps1")
POC_SCHEMA_PROVENANCE = (
    "-- Schema provenance: guacamole/guacamole:1.6.0 image",
    "-- /opt/guacamole/extensions/guacamole-auth-jdbc/mysql/schema/001-create-schema.sql",
)
SECRET_NAMES = (
    "mysql_password",
    "mysql_root_password",
    "poc_redeem_secret",
    "poc_activity_secret",
)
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
    ".sql",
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


CATALOG_SECURITY_LINE = "connection.poc-connection.parameter.security=nla"
CATALOG_IGNORE_CERT_LINE = "connection.poc-connection.parameter.ignore-cert=true"
CATALOG_PORT_LINE = "connection.poc-connection.parameter.port=3389"


def validate_catalog_contract(catalog: str) -> None:
    """Require exactly one locked security setting for the POC connection."""

    lines = catalog.splitlines()
    checks = (
        ("security", CATALOG_SECURITY_LINE),
        ("ignore-cert", CATALOG_IGNORE_CERT_LINE),
        ("port", CATALOG_PORT_LINE),
    )
    for label, expected in checks:
        prefix = expected.rsplit("=", 1)[0]
        matches = [
            line for line in lines
            if re.match(rf"^\s*{re.escape(prefix)}\s*=", line)
        ]
        if matches != [expected]:
            raise ValidationError(
                f"catalog must contain exactly one {label}={expected.rsplit('=', 1)[1]}"
            )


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
            raise ValidationError(f"{image_key} must be an explicit tagged name without @digest")
        if not re.search(r":[A-Za-z0-9._-]+$", image) or re.search(
            r":(?:latest|main|dev)$", image, re.IGNORECASE
        ):
            raise ValidationError(f"{image_key} must use a non-floating explicit tag")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValidationError(f"{digest_key} is not a fixed SHA-256 digest")
    if values.get("FE012_04_POC_COMPOSE_PROJECT_NAME") != POC_PROJECT_NAME:
        raise ValidationError(".env.example must use the v0.5.5-rc3 isolated Compose project name")
    if values.get("FE012_04_POC_COMPANION_IMAGE") != "remote-ops-fe012-04-poc-companion:v0.5.5-rc3":
        raise ValidationError(".env.example must use the v0.5.5-rc3 companion image tag")
    if FORMAL_MATERIAL_RE.search(text):
        raise ValidationError(".env.example references formal P2-003 material")
    if re.search(r"(?i)(POC-FIXTURE|synthetic\.invalid|CHANGE-ME)", text):
        raise ValidationError(".env.example contains fixture or synthetic deployment input")
    return values


def compose_service_block(compose: str, name: str) -> str:
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [a-z][a-z0-9-]*:\n|^secrets:\n|^volumes:\n|^networks:\n|\Z)",
        compose,
    )
    if match is None:
        raise ValidationError(f"Compose service is missing: {name}")
    return match.group("body")


def compose_network_block(compose: str, name: str) -> str:
    parts = compose.split("\nnetworks:\n", maxsplit=1)
    if len(parts) != 2:
        raise ValidationError("Compose top-level networks block is missing")
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [a-z][a-z0-9-]*:\n|\Z)",
        parts[1],
    )
    if match is None:
        raise ValidationError(f"Compose network is missing: {name}")
    return match.group("body")


def validate_schema(schema_path: Path) -> None:
    schema = read_utf8(schema_path, strict_lines=True)
    for marker in POC_SCHEMA_PROVENANCE:
        if marker not in schema:
            raise ValidationError(f"locked schema provenance marker is missing: {marker}")
    if re.search(r"(?i)\bguacadmin\b", schema):
        raise ValidationError("locked image-001 schema must not seed the default guacadmin user")
    table_names = re.findall(r"CREATE TABLE\s+`?([a-z0-9_]+)", schema)
    if len(set(table_names)) != 23:
        raise ValidationError(
            f"locked Guacamole 1.6 schema must contain exactly 23 tables, got {len(set(table_names))}"
        )


def validate_entrypoint(entrypoint_path: Path) -> None:
    entrypoint = read_utf8(entrypoint_path, strict_lines=True)
    for required in (
        "/run/secrets/mysql_password",
        "export MYSQL_PASSWORD=",
        "unset MYSQL_PASSWORD_FILE",
        "line_count",
        "must contain exactly one line",
        "secret is empty",
        "contains CR",
        "contains a control character",
    ):
        if required not in entrypoint:
            raise ValidationError(f"Guacamole entrypoint secret guard is incomplete: {required}")
    if re.search(r"(?m)^\s*echo\s+.*(?:MYSQL_PASSWORD|mysql_password)", entrypoint):
        raise ValidationError("Guacamole entrypoint must not print the MySQL password")


def validate_compose(compose_path: Path) -> None:
    compose = read_utf8(compose_path, strict_lines=True)
    if not re.search(
        rf"^name:\s*\$\{{FE012_04_POC_COMPOSE_PROJECT_NAME:-{re.escape(POC_PROJECT_NAME)}\}}$",
        compose,
        re.MULTILINE,
    ):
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
    if not re.search(
        r'user:\s*"\$\{FE012_04_POC_GUACAMOLE_UID:-1001\}:\$\{FE012_04_POC_GUACAMOLE_GID:-1001\}"',
        compose,
    ):
        raise ValidationError("Guacamole UID/GID must be explicit")
    if not re.search(r"group_add:\s*\n\s*- \"\$\{FE012_04_POC_GUACD_GID:-1000\}\"", compose):
        raise ValidationError("Guacamole supplemental guacd group is missing")
    if not re.search(r"secrets:\s*\n\s*- poc_redeem_secret\s*\n\s*- poc_activity_secret", compose):
        raise ValidationError("companion Docker secret mounts are missing")
    if "REMOTE_OPS_POC_" in compose:
        raise ValidationError("legacy non-isolated Java environment name is present")
    mysql = compose_service_block(compose, "mysql")
    companion = compose_service_block(compose, "companion")
    guacamole = compose_service_block(compose, "guacamole")
    if "- fe012-04-poc-db" not in mysql or "- fe012-04-poc-db" not in guacamole:
        raise ValidationError("MySQL and Guacamole must share the explicit isolated db network")
    if re.search(r"(?m)^\s+ports:\s*$", mysql):
        raise ValidationError("MySQL must not publish a host port")
    guacd = compose_service_block(compose, "guacd")
    service_blocks = {
        "mysql": mysql,
        "guacd": guacd,
        "companion": companion,
        "guacamole": guacamole,
    }
    if re.search(r"(?m)^    tmpfs:\s*$", guacd):
        raise ValidationError("guacd must use long-form type: tmpfs mounts")

    def volume_entries(service: str) -> list[dict[str, str]]:
        match = re.search(
            r"(?ms)^    volumes:\n(?P<body>.*?)(?=^    [a-z_][a-z0-9_-]*:\s*$|\Z)",
            service,
        )
        if match is None:
            raise ValidationError("guacd volumes section is missing")
        entries: list[dict[str, str]] = []
        current: dict[str, str] | None = None
        for line in match.group("body").splitlines():
            if re.match(r"^      - ", line):
                current = {}
                entries.append(current)
                value = line[8:].strip()
                if ":" in value:
                    key, scalar = value.split(":", 1)
                    current[key.strip()] = scalar.strip()
                else:
                    current["short"] = value
                continue
            if current is None:
                if line.strip() and not line.lstrip().startswith("#"):
                    raise ValidationError("guacd volumes entry is malformed")
                continue
            property_match = re.match(r"^        ([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
            if property_match:
                key, value = property_match.groups()
                if current.get("type") == "tmpfs" and key == "tmpfs" \
                        and value.strip() == "":
                    # `tmpfs:` is the long-form namespace; only its nested
                    # mode belongs to the normalized entry contract.
                    continue
                if key in current:
                    raise ValidationError("guacd volume property is duplicated")
                current[key] = value.strip()
                continue
            nested_match = re.match(r"^          ([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
            if nested_match:
                key, value = nested_match.groups()
                if current.get("bind") == "" and key == "create_host_path" \
                        and value.strip() == "false":
                    if "bind.create_host_path" in current:
                        raise ValidationError("guacd nested volume property is duplicated")
                    current["bind.create_host_path"] = value.strip()
                    continue
                if current.get("type") == "tmpfs" and key == "mode" \
                        and value.strip().strip("\"'") == "01777":
                    if "tmpfs.mode" in current:
                        raise ValidationError("guacd tmpfs mode is duplicated")
                    current["tmpfs.mode"] = value.strip().strip("\"'")
                    continue
                raise ValidationError("guacd nested volume property is invalid")
            if line.strip() and not line.lstrip().startswith("#"):
                raise ValidationError("guacd volume property is malformed")
        return entries

    volumes = volume_entries(guacd)
    tmpfs_entries = [entry for entry in volumes if entry.get("type") == "tmpfs"]
    if len(volumes) != 3 or len(tmpfs_entries) != 2:
        raise ValidationError("guacd must expose exactly two long-form tmpfs mounts and one bind")
    if any(set(entry) != {"type", "target", "tmpfs.mode"}
           or entry.get("tmpfs.mode") != "01777" for entry in tmpfs_entries):
        raise ValidationError("guacd tmpfs mounts must declare only mode 01777")
    if [entry.get("target") for entry in tmpfs_entries] != ["/tmp", "/home/guacd"]:
        raise ValidationError("guacd must have exactly ordered /tmp and /home/guacd tmpfs mounts")
    transfer_entries = [entry for entry in volumes if entry.get("target") == "/transfer"]
    if len(transfer_entries) != 1:
        raise ValidationError("guacd must have exactly one /transfer bind mount")
    transfer_entry = transfer_entries[0]
    if set(transfer_entry) != {
        "type",
        "source",
        "target",
        "read_only",
        "bind",
        "bind.create_host_path",
    }:
        raise ValidationError("guacd /transfer bind properties are not exact")
    if (
        transfer_entry.get("type") != "bind"
        or transfer_entry.get("source")
        != "${FE012_04_POC_TRANSFER_ROOT_HOST_PATH:?set FE012_04_POC_TRANSFER_ROOT_HOST_PATH}"
        or transfer_entry.get("read_only") != "false"
        or transfer_entry.get("bind.create_host_path") != "false"
    ):
        raise ValidationError("guacd /transfer must remain a writable bind mount")
    if re.search(r"(?m)^\s*(?:source:|target:)\s*/home/?\s*$", guacd):
        raise ValidationError("guacd HOME must not be a bind or broad home mount")
    if not re.search(r"(?m)^\s*read_only:\s*true\s*$", guacd):
        raise ValidationError("guacd root filesystem must remain read-only")
    if not re.search(r"(?ms)^\s*cap_drop:\s*\n\s*- ALL\s*$", guacd):
        raise ValidationError("guacd must retain cap_drop ALL")
    if not re.search(r"(?m)^\s*- no-new-privileges:true\s*$", guacd):
        raise ValidationError("guacd must retain no-new-privileges")
    for browser_service in ("companion", "guacamole"):
        network_key = f"fe012-04-poc-{browser_service}-ingress"
        ingress = compose_network_block(compose, network_key)
        if re.search(r"(?m)^\s+internal:\s*true\s*$", ingress):
            raise ValidationError(f"{browser_service} ingress must be non-internal")
        if f"name: {POC_INGRESS_NAMES[browser_service]}" not in ingress:
            raise ValidationError(f"{browser_service} ingress runtime name is not exact")
        for option in (
            'com.docker.network.bridge.enable_ip_masquerade: "false"',
            'com.docker.network.bridge.enable_icc: "false"',
        ):
            if option not in ingress:
                raise ValidationError(f"{browser_service} ingress options are not fail-closed")
        marker = f"- {network_key}"
        members = {name for name, block in service_blocks.items() if marker in block}
        if members != {browser_service}:
            raise ValidationError(f"{browser_service} ingress must have exactly one service member")
    if "fe012-04-poc-rdp-egress" in mysql:
        raise ValidationError("MySQL must not use the RDP egress network")
    if "- fe012-04-poc-extension-control" not in companion or "- fe012-04-poc-extension-control" not in guacamole:
        raise ValidationError("companion and Guacamole must share only the deterministic extension-control path")
    if "https://companion:" not in guacamole:
        raise ValidationError("Guacamole redeem/status endpoints must resolve companion by service hostname")
    if not re.search(
        r"(?ms)^  mysql:.*?source:\s*\./schema/guacamole-auth-jdbc-mysql-1\.6\.0\.sql\s*\n\s*target:\s*/docker-entrypoint-initdb\.d/01-guacamole-schema\.sql\s*\n\s*read_only:\s*true",
        compose,
    ):
        raise ValidationError("fresh MySQL volume must mount the locked schema read-only")
    if f"name: {POC_VOLUME_NAME}" not in compose:
        raise ValidationError("MySQL volume must use the new v0.5.5-rc3 isolated name")
    schema_path = compose_path.parent / POC_SCHEMA_RELATIVE
    if not schema_path.is_file():
        raise ValidationError("locked Guacamole 1.6 schema is missing beside Compose")
    validate_schema(schema_path)
    validate_entrypoint(compose_path.parent / "scripts" / "guacamole-entrypoint.sh")
    required_environment = (
        "REMOTE_OPS_FE01204_POC_RUNTIME_ROOT",
        "REMOTE_OPS_FE01204_POC_CATALOG_PATH",
        "REMOTE_OPS_FE01204_POC_AUDIT_PATH",
        "REMOTE_OPS_FE01204_POC_TRANSFER_ROOT",
        "REMOTE_OPS_FE01204_POC_AUDIT_FAULT_GENERATION",
        "REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT",
        "REMOTE_OPS_FE01204_POC_REDEEM_CA",
        "REMOTE_OPS_FE01204_POC_STATUS_ENDPOINT",
        "REMOTE_OPS_FE01204_POC_STATUS_POLL_MILLIS",
        "REMOTE_OPS_FE01204_POC_ACTIVITY_SECRET",
        "POC_ACTIVITY_SECRET_FILE",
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
    if "GUACD_HOSTNAME: guacd" not in compose:
        raise ValidationError("Compose guacd DNS binding is missing")
    if "/v1/activity" not in compose or "poc_activity_secret" not in compose:
        raise ValidationError("authenticated activity reporting contract is missing")
    if not re.search(r"target:\s*/poc-runtime/transfer\s*\n\s*read_only:\s*false", compose):
        raise ValidationError("guacd transfer bind is missing")
    if "no-new-privileges:true" not in compose or "cap_drop:" not in compose:
        raise ValidationError("container hardening contract is incomplete")
    if not re.search(r"entrypoint:\s*\n\s*- /bin/sh", compose):
        raise ValidationError("Guacamole wrapper is not invoked through /bin/sh")
    if "600-fe01204-tls.sh" not in compose:
        raise ValidationError("Guacamole HTTPS connector hook is not mounted")
    if not re.search(
        r"127\.0\.0\.1:\$\{FE012_04_POC_BIND_PORT:-8184\}:8443", compose
    ):
        raise ValidationError("Guacamole host binding must target internal HTTPS port 8443")
    if re.search(r"127\.0\.0\.1:[^\n]*:8080", compose):
        raise ValidationError("plain HTTP Guacamole host binding is forbidden")
    if not re.search(
        r"REMOTE_OPS_FE01204_POC_AUDIT_FAULT_GENERATION:\s*/poc-runtime/audit-fault/generation",
        guacamole,
    ):
        raise ValidationError("Guacamole audit-fault generation environment is missing")
    if not re.search(
        r"source:\s*\$\{FE012_04_POC_AUDIT_FAULT_HOST_PATH:\?set FE012_04_POC_AUDIT_FAULT_HOST_PATH\}\s*\n"
        r"\s*target:\s*/poc-runtime/audit-fault\s*\n\s*read_only:\s*true\s*\n\s*bind:\s*\n\s*create_host_path:\s*false",
        guacamole,
    ):
        raise ValidationError("Guacamole audit-fault control must be a read-only narrow bind")
    if not re.search(
        r"target:\s*/poc-runtime/ca/guacamole-key\.pem\s*\n\s*read_only:\s*true",
        compose,
    ):
        raise ValidationError("Guacamole TLS private key mount is missing or writable")
    if not re.search(
        r"target:\s*/run/poc-tls/companion-key\.pem\s*\n\s*read_only:\s*true",
        compose,
    ):
        raise ValidationError("companion TLS private key mount is missing or writable")
    hook = compose_path.parent / "scripts" / "tomcat-tls-entrypoint.sh"
    if not hook.is_file():
        raise ValidationError("Guacamole HTTPS connector hook is missing")
    hook_text = read_utf8(hook, strict_lines=True)
    for required in (
        'port=\\"8443\\"',
        "Http11AprProtocol",
        "certificateFile",
        "/poc-runtime/ca/companion-ca.pem",
        "certificateKeyFile",
        "/poc-runtime/ca/guacamole-key.pem",
    ):
        if required not in hook_text:
            raise ValidationError(f"Guacamole HTTPS connector hook is incomplete: {required}")
    if not re.search(r"pull_policy:\s*never", compose):
        raise ValidationError("offline image pull policy is missing")
    image_lines = [line for line in compose.splitlines() if re.match(r"\s*image:", line)]
    if len(image_lines) != 4 or any("_IMAGE:?set" not in line for line in image_lines):
        raise ValidationError("every service image must use its verified tagged-image variable")
    if any("_IMAGE_DIGEST" in line or "@${" in line for line in image_lines):
        raise ValidationError("Compose must not use registry digests that docker load cannot restore")
    if "source: ${FE012_04_POC_RUNTIME_ROOT_HOST_PATH" in compose:
        raise ValidationError("broad runtime bind mount is forbidden")
    for line in compose.splitlines():
        if re.search(r"^\s*source:\s*(?:/|[A-Za-z]:[\\/])", line):
            raise ValidationError("absolute host bind path is forbidden")
        if re.search(r"^\s*source:.*\.\.[\\/]", line):
            raise ValidationError("traversing host bind path is forbidden")
    if re.search(
        r"^\s*FE012_04_POC_(?:MYSQL_PASSWORD|MYSQL_ROOT_PASSWORD|REDEEM_SECRET|ACTIVITY_SECRET)=",
        compose,
        re.MULTILINE,
    ):
        raise ValidationError("inline secret environment variable is forbidden")
    if re.search(r"target:\s*/poc-runtime/.*companion-key|companion-key\.pem.*read_only:\s*false", compose):
        raise ValidationError("Guacamole/companion TLS private-key exposure is invalid")


def validate_template(template_path: Path) -> None:
    template = read_utf8(template_path, strict_lines=True)
    invalid = []
    for field in COMPANY_FIELDS:
        values = re.findall(
            rf"^{re.escape(field)}=(PASS|FAIL|PENDING)$", template, re.MULTILINE
        )
        if values != ["PENDING"]:
            invalid.append(field)
    if invalid:
        raise ValidationError(
            "12-field template must contain each company field exactly once as PENDING: "
            + ", ".join(invalid)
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
        Path("ca/guacamole-key.pem"),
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
    validate_catalog_contract(catalog)
    if "connection.poc-connection.parameter.guacd-host=guacd\n" not in catalog:
        raise ValidationError("runtime catalog must bind guacd to Compose DNS name")
    if "connection.poc-connection.parameter.guacd-port=4822\n" not in catalog:
        raise ValidationError("runtime catalog must bind guacd TCP port 4822")
    if re.search(r"(?i)synthetic\.invalid|POC-FIXTURE|CHANGE-ME", catalog):
        raise ValidationError("runtime catalog contains fixture/synthetic input")
    host = read_utf8(runtime_root / "input/rdp_host", strict_lines=True).strip()
    if not host or re.search(r"(?i)synthetic|\.invalid$|^(localhost|127\.|0\.0\.0\.0|::1)$", host):
        raise ValidationError("runtime RDP host is synthetic or loopback")
    transfer = ensure_within(runtime_root, runtime_root / "transfer", "transfer root")
    audit = ensure_within(runtime_root, runtime_root / "audit", "audit root")
    audit_fault = ensure_within(runtime_root, runtime_root / "audit-fault", "audit fault root")
    ca = ensure_within(runtime_root, runtime_root / "ca", "CA root")
    for directory, label in (
        (transfer, "transfer root"),
        (audit, "audit root"),
        (audit_fault, "audit fault root"),
        (ca, "CA root"),
    ):
        if not directory.is_dir():
            raise ValidationError(f"{label} is not a directory")
    if os.name != "nt":
        transfer_stat = transfer.stat()
        if stat.S_IMODE(transfer_stat.st_mode) != 0o555 or transfer_stat.st_uid != 0:
            raise ValidationError("transfer root must be root-owned mode 0555")
        audit_fault_stat = audit_fault.stat()
        if stat.S_IMODE(audit_fault_stat.st_mode) != 0o555 or audit_fault_stat.st_uid != 0:
            raise ValidationError("audit fault root must be root-owned mode 0555")
        marker = audit_fault / "generation"
        if marker.exists():
            if marker.is_symlink() or not marker.is_file():
                raise ValidationError("audit fault generation marker is not a regular file")
            marker_value = read_utf8(marker, strict_lines=True).strip()
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", marker_value):
                raise ValidationError("audit fault generation marker is invalid")
            marker_stat = marker.stat()
            if stat.S_IMODE(marker_stat.st_mode) != 0o644 or marker_stat.st_uid != 0:
                raise ValidationError("audit fault generation marker must be root-owned mode 0644")
        if stat.S_IMODE((runtime_root / "catalog/connection-catalog.properties").stat().st_mode) != 0o400:
            raise ValidationError("catalog must be mode 0400")
        for key_name in ("companion-key.pem", "guacamole-key.pem"):
            key_path = ca / key_name
            if stat.S_IMODE(key_path.stat().st_mode) != 0o600:
                raise ValidationError(f"{key_name} must be mode 0600")
        if (ca / "companion-key.pem").read_bytes() != (ca / "guacamole-key.pem").read_bytes():
            raise ValidationError("companion and Guacamole TLS keys do not match")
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
        if os.name != "nt" and stat.S_IMODE(lease.stat().st_mode) != 0o750:
            raise ValidationError("lease directory must be mode 0750")
    if os.name != "nt":
        guacd_gid = leases[0].stat().st_gid
        root_secret = runtime_root / "secrets/mysql_root_password"
        root_stat = root_secret.stat()
        if stat.S_IMODE(root_stat.st_mode) != 0o600 or root_stat.st_uid != 0 or root_stat.st_gid != 0:
            raise ValidationError("MySQL root secret must be root-owned mode 0600")
        for secret_name in ("mysql_password", "poc_redeem_secret", "poc_activity_secret"):
            secret_stat = (runtime_root / "secrets" / secret_name).stat()
            if (
                stat.S_IMODE(secret_stat.st_mode) != 0o440
                or secret_stat.st_uid != 0
                or secret_stat.st_gid != guacd_gid
            ):
                raise ValidationError(
                    f"{secret_name} must be root-owned, guacd-group mode 0440"
                )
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
        "audit-fault": {".keep", "README.txt"},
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
        f"{POC_CLASS_PREFIX}Fe01204TransferDiagnostics.class",
        f"{POC_CLASS_PREFIX}Fe01204AuditStartFault.class",
        f"{POC_CLASS_PREFIX}Fe01204AuditStartFaultInjector.class",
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
    runtime_image_count_contract = "runtime-image-count=4"
    manifest = package_root / "images/IMAGE-MANIFEST.txt"
    tarball = package_root / "images/remote-ops-fe012-04-poc-images.tar"
    old_tarball = package_root / "images/remote-ops-fe012-04-poc-companion.tar"
    text = read_utf8(manifest, strict_lines=True)
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            raise ValidationError(f"invalid IMAGE-MANIFEST line: {line}")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[a-z0-9-]+", key) or not value or key in values:
            raise ValidationError(f"invalid or duplicate IMAGE-MANIFEST key: {key}")
        values[key] = value
    if values.get("format") != "fe012-04-poc-image-manifest-v0.5.5-rc3":
        raise ValidationError("IMAGE-MANIFEST format is not v0.5.5-rc3")
    if values.get("archive-format") != "canonical-docker-save-v1":
        raise ValidationError("runtime image archive format is not canonical-docker-save-v1")
    if f"runtime-image-count={values.get('runtime-image-count', '')}" != runtime_image_count_contract:
        raise ValidationError("runtime image count must be exactly four")
    if values.get("reproducibility") != (
        "two-no-cache-companion-builds-and-two-canonical-staging-archives"
    ):
        raise ValidationError("runtime image reproducibility contract is missing")
    companion = re.search(
        r"^([A-Za-z0-9./:_-]+)$", values.get("companion-image", "")
    )
    if companion is None:
        raise ValidationError("companion image name is missing")
    companion_digest = re.search(
        r"^(sha256:[0-9a-f]{64})$", values.get("companion-image-digest", "")
    )
    if companion_digest is None:
        raise ValidationError("companion image digest is missing")
    if values.get("companion-repro-image-digest-1") != values.get("companion-image-digest") \
            or values.get("companion-repro-image-digest-2") != values.get("companion-image-digest"):
        raise ValidationError("companion no-cache image IDs are not equal")
    if not re.fullmatch(
        r"maven:3\.9-eclipse-temurin-8@sha256:[0-9a-f]{64}",
        values.get("maven-image", ""),
    ):
        raise ValidationError("Maven builder image is not fixed to a digest")
    if not re.fullmatch(
        r"python:3\.12-alpine@sha256:[0-9a-f]{64}", values.get("python-image", "")
    ):
        raise ValidationError("Python base image is not fixed to a digest")
    runtime_refs = {
        "guacamole-image": values.get("guacamole-image", ""),
        "guacd-image": values.get("guacd-image", ""),
        "mysql-image": values.get("mysql-image", ""),
        "companion-image": values.get("companion-image", "")
        + "@"
        + values.get("companion-image-digest", ""),
    }
    for image_name, image_ref in runtime_refs.items():
        if not re.fullmatch(r"[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}", image_ref):
            raise ValidationError(f"{image_name} is not fixed to a digest")
        image_id = values.get(image_name + "-id", "")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise ValidationError(f"{image_name} portable image ID is missing")
    archive_digest = values.get("runtime-archive-sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", archive_digest):
        raise ValidationError("runtime image archive digest is missing")
    if values.get("runtime-archive-file") != tarball.name:
        raise ValidationError("runtime image archive filename is not fixed")
    if not tarball.is_file():
        raise ValidationError("runtime image archive is missing")
    if old_tarball.exists():
        raise ValidationError("stale companion-only image tar is present")
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    if digest != archive_digest:
        raise ValidationError("runtime image archive SHA does not match IMAGE-MANIFEST.txt")
    try:
        with tarfile.open(tarball, "r:*") as archive:
            members = archive.getmembers()
            names = {member.name for member in members}
            manifest_members = [member for member in members if member.name == "manifest.json"]
            if len(manifest_members) != 1:
                raise ValidationError("runtime image archive must contain one manifest.json")
            manifest_data = archive.extractfile(manifest_members[0])
            if manifest_data is None:
                raise ValidationError("runtime image archive manifest cannot be read")
            try:
                saved_images = json.loads(manifest_data.read(1024 * 1024).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValidationError("runtime image archive manifest is invalid JSON") from error
            if not isinstance(saved_images, list) or len(saved_images) != 4:
                raise ValidationError("runtime image archive must contain exactly four image records")
            for image_name, image_ref in runtime_refs.items():
                repository = image_ref.split("@", 1)[0]
                matching = [
                    item
                    for item in saved_images
                    if isinstance(item, dict)
                    and any(
                        isinstance(value, str)
                        and (
                            value == repository
                            or value.startswith(repository + ":")
                            or value.startswith(repository + "@")
                        )
                        for key in ("RepoTags", "RepoDigests")
                        for value in (item.get(key) or [])
                    )
                ]
                if len(matching) != 1:
                    raise ValidationError(
                        f"runtime image archive is missing a distinct image record: {repository}"
                    )
                config_name = matching[0].get("Config")
                if not isinstance(config_name, str) or config_name not in names:
                    raise ValidationError(f"runtime image config is missing: {repository}")
                config_match = re.fullmatch(
                    r"(?:blobs/sha256/)?([0-9a-f]{64})(?:\.json)?", config_name
                )
                expected_config = values.get(image_name + "-id", "").removeprefix("sha256:")
                if config_match is None or config_match.group(1) != expected_config:
                    raise ValidationError(
                        f"runtime image config digest does not match manifest: {repository}"
                    )
                config_file = archive.extractfile(config_name)
                if config_file is None:
                    raise ValidationError(f"runtime image config cannot be read: {repository}")
                try:
                    config = json.loads(config_file.read(1024 * 1024).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as error:
                    raise ValidationError(f"runtime image config is invalid: {repository}") from error
                if config.get("architecture") != "amd64" or config.get("os") != "linux":
                    raise ValidationError(f"runtime image is not linux/amd64: {repository}")
    except ValidationError:
        raise
    except (OSError, tarfile.TarError) as error:
        raise ValidationError(f"runtime image archive inspection failed: {error}") from error
    env = validate_env_example(package_root / ".env.example")
    if env.get("FE012_04_POC_COMPANION_IMAGE") != companion.group(1):
        raise ValidationError("companion image name does not match .env.example")
    if env.get("FE012_04_POC_COMPANION_IMAGE_DIGEST") != companion_digest.group(1):
        raise ValidationError("companion image digest does not match .env.example")
    env_refs = {
        "guacamole-image": env.get("FE012_04_POC_GUACAMOLE_IMAGE", "")
        + "@"
        + env.get("FE012_04_POC_GUACAMOLE_IMAGE_DIGEST", ""),
        "guacd-image": env.get("FE012_04_POC_GUACD_IMAGE", "")
        + "@"
        + env.get("FE012_04_POC_GUACD_IMAGE_DIGEST", ""),
        "mysql-image": env.get("FE012_04_POC_MYSQL_IMAGE", "")
        + "@"
        + env.get("FE012_04_POC_MYSQL_IMAGE_DIGEST", ""),
    }
    for key, image_ref in env_refs.items():
        if values.get(key) != image_ref:
            raise ValidationError(f"{key} does not match .env.example")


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
    expected_status = (
        f"POC ONLY / NON-DELIVERY / SOURCE-COMMIT={source_commit} / COMPANY=PENDING\n"
    )
    if status != expected_status:
        raise ValidationError(
            "POC-STATUS.txt must be exactly NON-DELIVERY and COMPANY=PENDING"
        )
    validate_env_example(package_root / ".env.example")
    validate_compose(package_root / "docker-compose.yml")
    validate_template(package_root / "templates/POC-12-FIELDS.template.md")
    jar = validate_package_runtime(package_root)
    validate_jar(jar, source_commit.lower())
    validate_images(package_root)
    source_pom = package_root / "source/gateway/guacamole-extension/production/pom.xml"
    if "fe012-04-poc" not in read_utf8(source_pom, strict_lines=True):
        raise ValidationError("bundled Maven source does not contain the POC profile")
    source_root = package_root / "source/gateway/guacamole-extension/production"
    main_sources = sorted((source_root / "src/main").rglob("*.java"))
    test_sources = sorted((source_root / "src/test").rglob("*.java"))
    if len(main_sources) < 20 or len(test_sources) < 10:
        raise ValidationError(
            "bundled Maven source is incomplete: expected full main/test source trees"
        )
    required_tests = {
        "ConnectionCatalogTest.java",
        "CookieClaimsTest.java",
        "JsonCodecTest.java",
        "Fe01204FileTransferPocTest.java",
        "Fe01204JsonCodecTest.java",
        "Fe01204RuntimeSettingsTest.java",
        "Fe01204TransferProtocolRegressionTest.java",
        "ProductionTunnelEventListenerTest.java",
        "SessionRevocationMonitorTest.java",
        "SessionStatusSchedulerTest.java",
    }
    if required_tests - {path.name for path in test_sources}:
        missing = sorted(required_tests - {path.name for path in test_sources})
        raise ValidationError("bundled Maven test classes are incomplete: " + ", ".join(missing))
    protocol_docs = {
        "COMPANY-AI-EXECUTION-PROMPT.md": (
            "audio",
            "clipboard",
            "未注册流",
            "FILE_TRANSFER_STREAM_NOT_STARTED",
            "client/server",
        ),
        "COMPANY-POC-RUNBOOK.md": (
            "audio",
            "clipboard",
            "未注册",
            "FILE_TRANSFER_STREAM_NOT_STARTED",
            "client/server",
        ),
        "templates/POC-12-FIELDS.template.md": (
            "rc2 外来协议流证据",
            "audio",
            "clipboard",
        ),
    }
    for relative, markers in protocol_docs.items():
        document = read_utf8(package_root / relative, strict_lines=True)
        missing_markers = [marker for marker in markers if marker not in document]
        if missing_markers:
            raise ValidationError(
                f"{relative} is missing rc2 foreign-stream evidence markers: "
                + ", ".join(missing_markers)
            )
    for required in (
        "tools/canonicalize_docker_archive.py",
        "tools/verify_local_image.py",
        "tools/validate_compose_ports.py",
        "tools/validate_runtime_ingress.py",
        "tools/validate_guacd_mounts.py",
        "tools/validate-package-runtime.ps1",
        "tools/validate-pending-contract.ps1",
        "tools/test_assembly_contract.py",
        "tools/test_entrypoint_secret.py",
        "tools/test_runtime_ingress.py",
        "tools/test_guacd_mounts.py",
        "schema/guacamole-auth-jdbc-mysql-1.6.0.sql",
        "COMPANY-AI-EXECUTION-PROMPT.md",
        "scripts/assert-runtime-ingress.sh",
        "scripts/arm-audit-fault.sh",
        "scripts/smoke-runtime-assembly.sh",
        "scripts/smoke-rest-tree.sh",
        "images/remote-ops-fe012-04-poc-images.tar",
    ):
        if not (package_root / required).is_file():
            raise ValidationError(f"required v0.5.5-rc3 package entry is missing: {required}")
    runtime_gate = read_utf8(package_root / POC_RUNTIME_GATE_RELATIVE, strict_lines=True)
    for marker in (
        "Expand-Archive",
        "images\\remote-ops-fe012-04-poc-images.tar",
        "docker load",
        "docker compose",
        "guacd",
        "--no-deps",
        "docker inspect",
        "validate_guacd_mounts.py",
        "finally",
        "remove-orphans",
    ):
        if marker not in runtime_gate:
            raise ValidationError(f"candidate ZIP runtime gate is missing: {marker}")
    if re.search(r"(?i)\b(?:skip|pending)\b", runtime_gate):
        raise ValidationError("candidate ZIP runtime gate must not permit skipped or pending execution")
    validate_env_example(package_root / ".env.example")
    validate_compose(package_root / "docker-compose.yml")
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
