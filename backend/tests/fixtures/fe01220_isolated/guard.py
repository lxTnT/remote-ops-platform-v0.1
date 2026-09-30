"""Fail-closed opt-in checks for FE-012-20 R1 isolated Linux assets.

The proof document is a read-only copy of the host launcher's Docker inspect
evidence. It prevents accidental execution on a developer host; it is not a
security credential against a malicious launcher or host.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

FROZEN_SOURCE_SHA = "7263ab32b2875415fcbd53b3f635941f3577707a"
PROOF_SCHEMA = "fe01220-r1-isolation-proof-v1"
PROOF_PATH = "/proof/inspect.json"
SOURCE_PATH = "/source"
EVIDENCE_PATH = "/evidence"
FIXTURE_HASH_PATHS = frozenset(
    {
        "backend/tests/fixtures/fe01220_isolated/__init__.py",
        "backend/tests/fixtures/fe01220_isolated/guard.py",
        "backend/tests/fixtures/fe01220_isolated/docker_adapter.py",
        "backend/tests/fixtures/fe01220_isolated/profile_b_gate.py",
        "backend/tests/fixtures/fe01220_isolated/README.md",
        "backend/tests/test_fe01220_linux_entrypoints.py",
        "backend/tests/test_fe01220_mysql_recovery.py",
        "backend/tests/test_fe01220_control.py",
    }
)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_NETWORK_ID = re.compile(r"^[0-9a-f]{12,64}$")
_MYSQL_SCHEMA_PATTERNS = (
    re.compile(r"^fe01220_test_r1_m1_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_m2_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_m3a_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_m3b_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_m3c_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_m3d_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_m3e_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_backend_preflight_[a-z0-9_]+$"),
    re.compile(r"^fe01220_test_r1_gateway_preflight_[a-z0-9_]+$"),
)
_MOUNT_TARGETS = {
    SOURCE_PATH: True,
    PROOF_PATH.rsplit("/", 1)[0]: True,
    EVIDENCE_PATH: False,
}
PROFILE_B_MYSQL_ALIAS = "fe01220-mysql"
PROFILE_B_MYSQL_PORT = 3306
ENTRYPOINT_FILESYSTEM_PROFILE = "entrypoint-filesystem-v1"
ENTRYPOINT_FILESYSTEM_CAPS = frozenset({"CHOWN", "DAC_OVERRIDE"})
ENTRYPOINT_FILESYSTEM_MASK = 3  # CAP_CHOWN bit 0 and CAP_DAC_OVERRIDE bit 1.
PROFILE_B_PEER_URLS = (
    "FE01220_MYSQL_URL",
    "FE01220_R1_MYSQL_URL_M2",
    "FE01220_R1_MYSQL_URL_M3A",
    "FE01220_R1_MYSQL_URL_M3B",
    "FE01220_R1_MYSQL_URL_M3C",
    "FE01220_R1_MYSQL_URL_M3D",
    "FE01220_R1_MYSQL_URL_M3E",
    "FE01220_R1_BACKEND_PREFLIGHT_URL",
    "FE01220_R1_GATEWAY_PREFLIGHT_URL",
)
_PROFILE_B_SCHEMA_PATTERNS = {
    "FE01220_MYSQL_URL": re.compile(r"^fe01220_test_r1_m1_[a-z0-9_]+$"),
    "FE01220_R1_MYSQL_URL_M2": re.compile(r"^fe01220_test_r1_m2_[a-z0-9_]+$"),
    "FE01220_R1_MYSQL_URL_M3A": re.compile(r"^fe01220_test_r1_m3a_[a-z0-9_]+$"),
    "FE01220_R1_MYSQL_URL_M3B": re.compile(r"^fe01220_test_r1_m3b_[a-z0-9_]+$"),
    "FE01220_R1_MYSQL_URL_M3C": re.compile(r"^fe01220_test_r1_m3c_[a-z0-9_]+$"),
    "FE01220_R1_MYSQL_URL_M3D": re.compile(r"^fe01220_test_r1_m3d_[a-z0-9_]+$"),
    "FE01220_R1_MYSQL_URL_M3E": re.compile(r"^fe01220_test_r1_m3e_[a-z0-9_]+$"),
    "FE01220_R1_BACKEND_PREFLIGHT_URL": re.compile(
        r"^fe01220_test_r1_backend_preflight_[a-z0-9_]+$"
    ),
    "FE01220_R1_GATEWAY_PREFLIGHT_URL": re.compile(
        r"^fe01220_test_r1_gateway_preflight_[a-z0-9_]+$"
    ),
}


class IsolationGuardError(RuntimeError):
    """A fixed reason code safe to print in test output."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def validate_profile_b_database_url(
    environ: Mapping[str, str],
    variable: str,
    target: Mapping[str, object],
) -> tuple[str, str]:
    """Return only schema/user after exact Profile B target checks."""
    pattern = _PROFILE_B_SCHEMA_PATTERNS.get(variable)
    raw_url = environ.get(variable)
    schemas = target.get("schemas")
    if pattern is None:
        raise IsolationGuardError("PROFILE_B_DATABASE_ROLE_UNKNOWN")
    if not isinstance(raw_url, str) or not raw_url:
        raise IsolationGuardError("PROFILE_B_DATABASE_URL_MISSING")
    if not isinstance(schemas, list) or any(not isinstance(value, str) for value in schemas):
        raise IsolationGuardError("PROFILE_B_MYSQL_SCHEMAS_INVALID")
    try:
        url = make_url(raw_url)
    except Exception:
        raise IsolationGuardError("PROFILE_B_DATABASE_URL_INVALID") from None
    schema = url.database
    if (
        url.drivername != "mysql+pymysql"
        or url.host != PROFILE_B_MYSQL_ALIAS
        or url.host != target.get("alias")
        or url.port != PROFILE_B_MYSQL_PORT
        or url.port != target.get("port")
        or not isinstance(schema, str)
        or not pattern.fullmatch(schema)
        or schema not in schemas
        or not url.username
        or not url.password
        or dict(url.query) not in ({}, {"charset": "utf8mb4"})
    ):
        raise IsolationGuardError("PROFILE_B_DATABASE_URL_TARGET_MISMATCH")
    return schema, url.username


def validate_profile_b_database_urls(
    environ: Mapping[str, str],
    target: Mapping[str, object],
) -> dict[str, tuple[str, str]]:
    """Validate every Profile B peer URL before a caller opens any connection."""
    results: dict[str, tuple[str, str]] = {}
    schemas: set[str] = set()
    usernames: set[str] = set()
    for variable in PROFILE_B_PEER_URLS:
        schema, username = validate_profile_b_database_url(environ, variable, target)
        if schema in schemas or username in usernames:
            raise IsolationGuardError("PROFILE_B_DATABASE_PEER_REUSED")
        schemas.add(schema)
        usernames.add(username)
        results[variable] = (schema, username)
    if schemas != set(target.get("schemas", [])):
        raise IsolationGuardError("PROFILE_B_DATABASE_SCHEMA_ALLOWLIST_MISMATCH")
    return results


@dataclass(frozen=True)
class IsolationContext:
    profile: str
    run_id: str
    container_id: str
    source_root: Path
    evidence_dir: Path
    proof: Mapping[str, object]


def capability_profile_from_environment(
    environ: Mapping[str, str], expected_profile: str
) -> str | None:
    """Select the one explicit Profile B policy; an absent variable stays legacy."""
    key = "FE01220_R1_CAPABILITY_PROFILE"
    if key not in environ:
        return None
    value = environ[key]
    if value != ENTRYPOINT_FILESYSTEM_PROFILE or expected_profile != "B":
        raise IsolationGuardError("CAPABILITY_PROFILE_INVALID")
    return value


def validate_entrypoint_capabilities(document: Mapping[str, object]) -> None:
    """Bind inspect capability lists to the two actual process masks in the proof."""
    added = document.get("cap_add")
    if (
        document.get("capability_profile") != ENTRYPOINT_FILESYSTEM_PROFILE
        or not isinstance(added, list)
        or len(added) != 2
        or any(not isinstance(value, str) for value in added)
        or set(added) != ENTRYPOINT_FILESYSTEM_CAPS
        or document.get("cap_drop") != ["ALL"]
    ):
        raise IsolationGuardError("CAPABILITY_PROOF_INVALID")
    observed = document.get("process_capabilities")
    if not isinstance(observed, dict) or set(observed) != {"pid1", "probe"}:
        raise IsolationGuardError("CAPABILITY_PROCESS_INVALID")
    for row in observed.values():
        if not isinstance(row, dict) or set(row) != {"CapEff", "CapBnd", "NoNewPrivs"}:
            raise IsolationGuardError("CAPABILITY_PROCESS_INVALID")
        for key in ("CapEff", "CapBnd"):
            value = row[key]
            if (
                not isinstance(value, str)
                or re.fullmatch(r"[0-9a-f]{16}", value) is None
                or int(value, 16) != ENTRYPOINT_FILESYSTEM_MASK
            ):
                raise IsolationGuardError("CAPABILITY_PROCESS_INVALID")
        if type(row["NoNewPrivs"]) is not int or row["NoNewPrivs"] != 1:
            raise IsolationGuardError("CAPABILITY_PROCESS_INVALID")


def validate_proof_document(
    document: object,
    expected_profile: str,
    *,
    runtime_hostname: str | None = None,
    capability_profile: str | None = None,
) -> None:
    """Validate the launcher's normalized, redacted Docker inspect evidence."""
    if expected_profile not in {"A", "B"} or not isinstance(document, dict):
        raise IsolationGuardError("PROOF_INVALID")
    if capability_profile is not None and (
        capability_profile != ENTRYPOINT_FILESYSTEM_PROFILE or expected_profile != "B"
    ):
        raise IsolationGuardError("CAPABILITY_PROFILE_INVALID")
    required = {
        "schema",
        "profile",
        "run_id",
        "container_id",
        "hostname",
        "image_id",
        "image_digest",
        "source_commit",
        "source_hashes",
        "source_hash_manifest_sha256",
        "fixture_hashes",
        "observed_at_utc",
        "network_mode",
        "networks",
        "published_ports",
        "mysql_refused_endpoint",
        "mysql_target",
        "pid_mode",
        "init_enabled",
        "privileged",
        "cap_add",
        "cap_drop",
        "mounts",
        "host_inspect_verified",
    }
    if capability_profile == ENTRYPOINT_FILESYSTEM_PROFILE:
        required |= {"capability_profile", "process_capabilities"}
    if set(document) != required:
        raise IsolationGuardError("PROOF_INVALID")
    if capability_profile == ENTRYPOINT_FILESYSTEM_PROFILE:
        validate_entrypoint_capabilities(document)
    if (
        document.get("schema") != PROOF_SCHEMA
        or document.get("profile") != expected_profile
        or not isinstance(document.get("run_id"), str)
        or not _UUID.fullmatch(str(document.get("run_id")))
        or not isinstance(document.get("container_id"), str)
        or not _HEX64.fullmatch(str(document.get("container_id")))
        or not isinstance(document.get("hostname"), str)
        or not isinstance(document.get("image_id"), str)
        or not _SHA256.fullmatch(str(document.get("image_id")))
        or not isinstance(document.get("image_digest"), str)
        or not _SHA256.fullmatch(str(document.get("image_digest")))
        or document.get("source_commit") != FROZEN_SOURCE_SHA
        or document.get("pid_mode") != "private"
        or document.get("init_enabled") is not True
        or document.get("privileged") is not False
        or capability_profile is None and document.get("cap_add") != []
        or not isinstance(document.get("cap_drop"), list)
        or any(not isinstance(value, str) for value in document["cap_drop"])
        or document.get("host_inspect_verified") is not True
        or document.get("published_ports") != []
        or not isinstance(document.get("source_hash_manifest_sha256"), str)
        or not _HEX64.fullmatch(str(document.get("source_hash_manifest_sha256")))
    ):
        raise IsolationGuardError("PROOF_INVALID")
    for hashes_key in ("source_hashes", "fixture_hashes"):
        hashes = document.get(hashes_key)
        if not isinstance(hashes, dict) or not hashes:
            raise IsolationGuardError("PROOF_HASHES_INVALID")
        if hashes_key == "fixture_hashes" and set(hashes) != FIXTURE_HASH_PATHS:
            raise IsolationGuardError("PROOF_HASHES_INVALID")
        for relative_path, digest in hashes.items():
            if (
                not isinstance(relative_path, str)
                or not relative_path
                or relative_path.startswith("/")
                or ".." in Path(relative_path).parts
                or not isinstance(digest, str)
                or not _HEX64.fullmatch(digest)
            ):
                raise IsolationGuardError("PROOF_HASHES_INVALID")
    observed_at = document.get("observed_at_utc")
    if not isinstance(observed_at, str):
        raise IsolationGuardError("PROOF_TIME_INVALID")
    try:
        parsed_time = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except ValueError:
        raise IsolationGuardError("PROOF_TIME_INVALID") from None
    if not observed_at.endswith("Z") or parsed_time.utcoffset() is None:
        raise IsolationGuardError("PROOF_TIME_INVALID")

    hostname = document["hostname"]
    container_id = document["container_id"]
    if runtime_hostname is not None and hostname != runtime_hostname:
        raise IsolationGuardError("HOSTNAME_MISMATCH")
    if len(hostname) < 12 or container_id[: len(hostname)] != hostname:
        raise IsolationGuardError("CONTAINER_ID_MISMATCH")

    networks = document.get("networks")
    if not isinstance(networks, list):
        raise IsolationGuardError("PROOF_INVALID")
    if expected_profile == "A":
        if (
            document.get("network_mode") != "none"
            or networks
            or document.get("mysql_refused_endpoint") is not None
            or document.get("mysql_target") is not None
        ):
            raise IsolationGuardError("PROFILE_A_NETWORK_INVALID")
    else:
        if document.get("network_mode") != "isolated" or len(networks) != 1:
            raise IsolationGuardError("PROFILE_B_NETWORK_INVALID")
        network = networks[0]
        if (
            not isinstance(network, dict)
            or set(network) != {"id", "internal"}
            or not isinstance(network.get("id"), str)
            or not _NETWORK_ID.fullmatch(network["id"])
            or network.get("internal") is not True
        ):
            raise IsolationGuardError("PROFILE_B_NETWORK_INVALID")
        endpoint = document.get("mysql_refused_endpoint")
        if (
            not isinstance(endpoint, dict)
            or set(endpoint) != {"host", "port"}
            or endpoint.get("host") != "fe01220-refused"
            or type(endpoint.get("port")) is not int
            or endpoint.get("port") != 3306
        ):
            raise IsolationGuardError("PROFILE_B_ENDPOINT_INVALID")
        target = document.get("mysql_target")
        if (
            not isinstance(target, dict)
            or set(target)
            != {
                "container_id",
                "image_id",
                "image_digest",
                "server_uuid",
                "network_id",
                "alias",
                "port",
                "run_id",
                "schemas",
            }
            or not isinstance(target.get("container_id"), str)
            or not _HEX64.fullmatch(target["container_id"])
            or not isinstance(target.get("image_id"), str)
            or not _SHA256.fullmatch(target["image_id"])
            or not isinstance(target.get("image_digest"), str)
            or not _SHA256.fullmatch(target["image_digest"])
            or not isinstance(target.get("server_uuid"), str)
            or not _UUID.fullmatch(target["server_uuid"])
            or target.get("network_id") != network.get("id")
            or target.get("alias") != "fe01220-mysql"
            or type(target.get("port")) is not int
            or target.get("port") != 3306
            or target.get("run_id") != document.get("run_id")
        ):
            raise IsolationGuardError("PROFILE_B_MYSQL_TARGET_INVALID")
        schemas = target.get("schemas")
        if (
            not isinstance(schemas, list)
            or len(schemas) != len(_MYSQL_SCHEMA_PATTERNS)
            or any(not isinstance(schema, str) for schema in schemas)
            or schemas != sorted(set(schemas))
            or any(
                not any(pattern.fullmatch(schema) for pattern in _MYSQL_SCHEMA_PATTERNS)
                for schema in schemas
            )
        ):
            raise IsolationGuardError("PROFILE_B_MYSQL_SCHEMAS_INVALID")

    mounts = document.get("mounts")
    if not isinstance(mounts, list) or len(mounts) != len(_MOUNT_TARGETS):
        raise IsolationGuardError("MOUNTS_INVALID")
    observed_targets: set[str] = set()
    observed_sources: set[str] = set()
    for mount in mounts:
        if (
            not isinstance(mount, dict)
            or set(mount) != {"source", "target", "read_only"}
            or not isinstance(mount.get("source"), str)
            or not mount["source"].startswith("/")
            or not isinstance(mount.get("target"), str)
            or type(mount.get("read_only")) is not bool
        ):
            raise IsolationGuardError("MOUNTS_INVALID")
        source = mount["source"].lower()
        target = mount["target"]
        if (
            target not in _MOUNT_TARGETS
            or mount["read_only"] is not _MOUNT_TARGETS[target]
            or target in observed_targets
            or source in observed_sources
            or "docker.sock" in source
            or source in {"/", "/var/run", "/run", "/var/lib"}
        ):
            raise IsolationGuardError("MOUNTS_INVALID")
        observed_targets.add(target)
        observed_sources.add(source)
    if observed_targets != set(_MOUNT_TARGETS):
        raise IsolationGuardError("MOUNTS_INVALID")


def load_authorized_profile(
    expected_profile: str,
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
    effective_uid: int | None = None,
    hostname: str | None = None,
) -> IsolationContext:
    """Return an execution context only after all explicit opt-ins pass."""
    environment = os.environ if environ is None else environ
    if environment.get("FE01220_R1_OPT_IN") != "1":
        raise IsolationGuardError("NO_OPT_IN")
    if environment.get("FE01220_R1_PROFILE") != expected_profile:
        raise IsolationGuardError("PROFILE_MISMATCH")
    capability_profile = capability_profile_from_environment(environment, expected_profile)
    current_platform = sys.platform if platform is None else platform
    current_uid = getattr(os, "geteuid", lambda: -1)() if effective_uid is None else effective_uid
    current_hostname = socket.gethostname() if hostname is None else hostname
    if current_platform != "linux" or os.name == "nt":
        raise IsolationGuardError("LINUX_REQUIRED")
    if current_uid != 0:
        raise IsolationGuardError("CONTAINER_ROOT_REQUIRED")
    if (
        environment.get("FE01220_R1_SOURCE_ROOT") != SOURCE_PATH
        or environment.get("FE01220_R1_EVIDENCE_DIR") != EVIDENCE_PATH
        or environment.get("FE01220_R1_ISOLATION_PROOF") != PROOF_PATH
    ):
        raise IsolationGuardError("MOUNT_PATHS_INVALID")

    proof_path = Path(PROOF_PATH)
    try:
        proof_stat = os.lstat(proof_path)
        if (
            not stat.S_ISREG(proof_stat.st_mode)
            or stat.S_ISLNK(proof_stat.st_mode)
            or stat.S_IMODE(proof_stat.st_mode) & 0o222
            or proof_stat.st_nlink != 1
            or proof_stat.st_uid != 0
        ):
            raise IsolationGuardError("PROOF_NOT_READ_ONLY")
        with proof_path.open("r", encoding="utf-8") as stream:
            proof = json.load(stream)
    except IsolationGuardError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise IsolationGuardError("PROOF_UNREADABLE") from None
    validate_proof_document(
        proof,
        expected_profile,
        runtime_hostname=current_hostname,
        capability_profile=capability_profile,
    )

    source_root = Path(SOURCE_PATH)
    evidence_dir = Path(EVIDENCE_PATH)
    try:
        source_stat = os.stat(source_root)
        evidence_stat = os.stat(evidence_dir)
        if (
            not stat.S_ISDIR(source_stat.st_mode)
            or os.access(source_root, os.W_OK)
            or not stat.S_ISDIR(evidence_stat.st_mode)
            or not os.access(evidence_dir, os.W_OK)
        ):
            raise IsolationGuardError("SOURCE_OR_EVIDENCE_MOUNT_INVALID")
    except IsolationGuardError:
        raise
    except OSError:
        raise IsolationGuardError("SOURCE_OR_EVIDENCE_MOUNT_INVALID") from None
    return IsolationContext(
        profile=expected_profile,
        run_id=str(proof["run_id"]),
        container_id=str(proof["container_id"]),
        source_root=source_root,
        evidence_dir=evidence_dir,
        proof=proof,
    )


def verify_proof_hashes(
    context: IsolationContext,
    *,
    fixture_manifest: Path,
) -> None:
    """Verify frozen source inputs and test assets against the host evidence."""
    try:
        manifest_bytes = fixture_manifest.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise IsolationGuardError("HASH_MANIFEST_UNREADABLE") from None
    if hashlib.sha256(manifest_bytes).hexdigest() != context.proof.get(
        "source_hash_manifest_sha256"
    ):
        raise IsolationGuardError("HASH_MANIFEST_MISMATCH")
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"schema", "source_commit", "files"}
        or manifest.get("schema") != "fe01220-r1-source-hashes-v1"
        or manifest.get("source_commit") != FROZEN_SOURCE_SHA
        or manifest.get("files") != context.proof.get("source_hashes")
    ):
        raise IsolationGuardError("SOURCE_HASH_MAP_MISMATCH")

    source_hashes = context.proof.get("source_hashes")
    fixture_hashes = context.proof.get("fixture_hashes")
    if not isinstance(source_hashes, dict) or not isinstance(fixture_hashes, dict):
        raise IsolationGuardError("PROOF_HASHES_INVALID")
    for relative, expected in source_hashes.items():
        _verify_file_hash(context.source_root, relative, expected)
    for relative, expected in fixture_hashes.items():
        _verify_file_hash(context.source_root, relative, expected)


def _verify_file_hash(root: Path, relative: object, expected: object) -> None:
    if (
        not isinstance(relative, str)
        or not relative
        or relative.startswith("/")
        or ".." in Path(relative).parts
        or not isinstance(expected, str)
        or not _HEX64.fullmatch(expected)
    ):
        raise IsolationGuardError("PROOF_HASHES_INVALID")
    candidate = root / relative
    try:
        info = os.lstat(candidate)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise IsolationGuardError("HASHED_INPUT_INVALID")
        actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
    except IsolationGuardError:
        raise
    except OSError:
        raise IsolationGuardError("HASHED_INPUT_UNREADABLE") from None
    if actual != expected:
        raise IsolationGuardError("HASHED_INPUT_MISMATCH")
