"""Optional C2 configuration projection, strict role readback and provenance."""

from pathlib import Path
import json

from .core import (
    ReleaseError,
    read_ordinary,
    canonical_bytes,
    sha256,
)
from .c2_shared import source

JSON_KEY = "APP_REGISTRATION_SOURCE_JSON"
ENABLED_KEY = "APP_REGISTRATION_ENABLED"
PROOF_KEY = "REGISTRATION_SOURCE_PROOF_FILE"
PROOF_SHA_KEY = "REGISTRATION_SOURCE_PROOF_SHA256"
KEYS = (JSON_KEY, ENABLED_KEY, PROOF_KEY, PROOF_SHA_KEY)
ROLES = {"api", "p2-003e-readiness", "p2-003e-readiness-gate"}
COMPANY_CERTIFICATE_POLICY_KEY = "APP_COMPANY_TEST_RDP_CERTIFICATE_EXCEPTION_ENABLED"
CERTIFICATE_EXCEPTION_APPROVAL = "COMPANY-TEST-RDP-EXCEPTION-20261020"


def provider_binding(values, *, version_root, pve_host_mapping=None):
    """Private binding of the controlled provider inputs, never an API field."""
    from .config import validate_runtime_ca_bundle

    try:

        def read(key, private):
            path = Path(values[key])
            if not path.is_absolute():
                path = Path(version_root) / path
            return read_ordinary(path, private=private)

        ca = read("PROXMOX_CA_CERT_HOST_PATH", False)
        validate_runtime_ca_bundle(ca)
        token = read("PROXMOX_API_TOKEN_FILE", True)
        if not token.strip():
            raise ValueError()
        return sha256(
            canonical_bytes(
                {
                    "endpoint": values["APP_PROXMOX_API_BASE_URL"].rstrip("/"),
                    "ca_sha256": sha256(ca),
                    "token_sha256": sha256(token),
                    "resolver": dict(pve_host_mapping or {}),
                    "database_scope": {
                        k: values.get(k, "")
                        for k in (
                            "APP_MYSQL_DATABASE",
                            "APP_MYSQL_USER",
                            "APP_MYSQL_VOLUME_NAME",
                        )
                    },
                }
            )
        )
    except (OSError, KeyError, ValueError, TypeError):
        raise ReleaseError("REGISTRATION_PROVIDER_BINDING_INVALID") from None


def validate_values(values):
    raw = values.get(JSON_KEY)
    enabled = str(values.get(ENABLED_KEY, "false")).lower() == "true"
    if not raw:
        if enabled:
            raise ReleaseError("REGISTRATION_SOURCE_INVALID")
        return None
    try:
        parsed = source.parse_source(raw)
        if enabled != (parsed.state == "ACTIVE"):
            raise source.SourceError()
        return parsed
    except (source.SourceError, TypeError, ValueError):
        raise ReleaseError("REGISTRATION_SOURCE_INVALID") from None


def validate_proof(
    values,
    *,
    environment=None,
    version_root=None,
    source_commit=None,
    live=False,
    docker="docker",
    pve_host_mapping=None,
    runtime_root=None,
):
    parsed = validate_values(values)
    if parsed is None:
        return
    try:
        path = Path(values[PROOF_KEY])
        if not path.is_absolute():
            raise ValueError()
        raw = read_ordinary(path, private=True)
        if sha256(raw) != values[PROOF_SHA_KEY]:
            raise ValueError()
        proof = json.loads(raw)
        if proof["projection_sha256"] != sha256(source.canonical(parsed.mapping())):
            raise ValueError()
        if (
            proof["state"] != parsed.state
            or proof["producer"] != "C2_HOST_CONTROLLED_V1"
        ):
            raise ValueError()
        has_company_policy = any(
            item.get("certificate_policy") == "COMPANY_TEST_VM_EXCEPTION"
            for item in parsed.declared
        )
        policy_enabled = proof.get("certificate_policy_enabled")
        if type(policy_enabled) is not bool:
            if has_company_policy:
                raise ValueError()
            policy_enabled = False
        if has_company_policy and (
            policy_enabled is not True
            or proof.get("certificate_exception_approval") != CERTIFICATE_EXCEPTION_APPROVAL
        ):
            raise ValueError()
        if not has_company_policy and policy_enabled not in {True, False}:
            raise ValueError()
        if (
            proof["exact_union_verified"] is not True
            or proof["policy_verified"] is not True
        ):
            raise ValueError()
        if version_root is not None and proof.get(
            "provider_binding"
        ) != provider_binding(
            values, version_root=version_root, pve_host_mapping=pve_host_mapping
        ):
            raise ValueError()
        for key, expected in (
            ("environment", environment),
            ("version_root", version_root),
            ("source_commit", source_commit),
        ):
            if expected is not None and proof[key] != str(expected):
                raise ValueError()
        if parsed.state == "ACTIVE":
            if proof.get("loaded_catalog_verified") is not True or not proof.get(
                "guacamole_identity"
            ):
                raise ValueError()
        if live:
            from .c2_producer import verify_live_proof

            verify_live_proof(proof, values, docker=docker, runtime_root=runtime_root)
    except (OSError, KeyError, ValueError, TypeError):
        raise ReleaseError("REGISTRATION_SOURCE_PROOF_INVALID") from None


def project_compose(text, values):
    if JSON_KEY not in values:
        return text
    validate_values(values)
    # Add fixed interpolation names, never raw caller text, to exact roles.
    lines = text.splitlines(keepends=True)
    result = []
    role = None
    inserted = set()
    import re

    for line in lines:
        match = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*\n?", line)
        if match:
            role = match.group(1)
        result.append(line)
        if role in ROLES and line.strip() == "environment:":
            result.append("      " + JSON_KEY + ": ${" + JSON_KEY + "}\n")
            if role == "api":
                result.append(
                    "      " + ENABLED_KEY + ": ${" + ENABLED_KEY + ":-false}\n"
                )
            inserted.add(role)
    if inserted != ROLES:
        raise ReleaseError("REGISTRATION_SOURCE_ROLE_MISSING")
    return "".join(result)


def role_environment(role, environment, values):
    result = dict(environment)
    if JSON_KEY in values and role in ROLES:
        result[JSON_KEY] = values[JSON_KEY]
        if role == "api":
            result[ENABLED_KEY] = values.get(ENABLED_KEY, "false")
    return result


def validate_render(rendered, values):
    if JSON_KEY not in values:
        return
    validate_values(values)
    from .config import decode_compose_serialized_value

    for role, item in rendered.get("services", {}).items():
        env = item.get("environment") or {}
        if not isinstance(env, dict):
            raise ReleaseError("REGISTRATION_SOURCE_READBACK_INVALID")
        if role in ROLES:
            if (
                decode_compose_serialized_value(str(env.get(JSON_KEY, "")))
                != values[JSON_KEY]
            ):
                raise ReleaseError("REGISTRATION_SOURCE_READBACK_INVALID")
            if role == "api" and str(env.get(ENABLED_KEY, "")).lower() != values.get(
                ENABLED_KEY, "false"
            ):
                raise ReleaseError("REGISTRATION_SOURCE_READBACK_INVALID")
        elif any(k in env for k in KEYS):
            raise ReleaseError("REGISTRATION_SOURCE_ROLE_VIOLATION")
        if PROOF_KEY in env or PROOF_SHA_KEY in env:
            raise ReleaseError("REGISTRATION_SOURCE_ROLE_VIOLATION")
