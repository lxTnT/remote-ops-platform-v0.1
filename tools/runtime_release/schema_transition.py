"""Finite normal-deploy database transitions.

Issued effects are confirmed from their exact native identities on resume;
an absent receipt never authorizes replay. Historical plans omit this module.
"""

from __future__ import annotations
import json
import re
import os
import stat
from datetime import datetime
from dataclasses import replace
from pathlib import Path

from .core import (
    ReleaseError,
    read_ordinary,
    read_private_json,
    atomic_write,
    canonical_bytes,
    sha256,
    fsync_directory,
)
from .config import GUACD_IMAGE_KEY, HOSPITAL_ACCESS_KEY, STOCK_GUACD_IMAGE, parse_env
from .schema_versions import (
    BACKEND_0027,
    BACKEND_0028,
    BACKEND_0029,
    BACKEND_0030,
    BACKEND_0031,
    BACKEND_0032,
    BACKEND_0033,
    BACKEND_0034,
    BACKEND_0035,
    BACKEND_0036,
    BACKEND_0037,
    BACKEND_0038,
    BACKEND_0039,
    BACKEND_0040,
    BACKEND_0041,
    GATEWAY_0003,
    GATEWAY_0004,
    RETAINED_SCHEMA_PAIRS,
    require_schema_source_commit,
    schema_pair,
    spec_schema_pair,
)
from .material import verify_release
from .schema_native import (
    NativeSchemaTransition,
    guacd_retag_labels,
    FE010_WRITERS,
    SOURCE_HEAD,
    TARGET_HEAD,
    WRITERS,
    DATA,
)

_EXEC_DENIED_OPERATION = "4a20507c-d9c5-4cfb-b585-84eeaa2dc7b2"
_EXEC_DENIED_ATTEMPT = "9c64458b-c869-4149-accb-1cd50bb66a05"
_GUACD_REPLACEMENT_SERVICES = frozenset((*FE010_WRITERS, "frontend", "guacd"))


def fail(code):
    raise ReleaseError(code)


def valid_data_lifetimes(baseline):
    """The new issued-up path requires the complete original native record."""
    lifetimes = baseline.get("data_lifetimes")
    if not isinstance(lifetimes, dict) or set(lifetimes) != set(DATA):
        return False
    fields = {"identity", "started_at", "restart_count", "pid", "running",
              "entrypoint", "cmd", "stop_signal", "stop_timeout"}
    for role, item in lifetimes.items():
        if not isinstance(item, dict) or set(item) != fields:
            return False
        identity = item["identity"]
        if (not isinstance(identity, dict)
                or identity != baseline["data_objects"][role]
                or set(identity) != {"id", "image_id", "mounts", "networks"}
                or not isinstance(identity["id"], str)
                or re.fullmatch(r"[0-9a-f]{64}", identity["id"]) is None
                or not isinstance(identity["image_id"], str)
                or re.fullmatch(r"sha256:[0-9a-f]{64}", identity["image_id"]) is None
                or not isinstance(identity["mounts"], list)
                or not isinstance(identity["networks"], dict)
                or item["running"] is not True
                or type(item["pid"]) is not int or item["pid"] <= 0
                or type(item["restart_count"]) is not int or item["restart_count"] < 0
                or not isinstance(item["started_at"], str)
                or re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z", item["started_at"]) is None):
            return False
        for mount in identity["mounts"]:
            if (not isinstance(mount, dict)
                    or set(mount) != {"Type", "Source", "Destination", "RW", "Name"}
                    or not isinstance(mount["Type"], str) or not mount["Type"]
                    or not isinstance(mount["Destination"], str)
                    or not mount["Destination"].startswith("/")
                    or type(mount["RW"]) is not bool
                    or any(value is not None and not isinstance(value, str)
                           for value in (mount["Source"], mount["Name"]))):
                return False
        if any(not isinstance(name, str) or not name or not isinstance(value, str)
               or re.fullmatch(r"[0-9a-f]{64}", value) is None
               for name, value in identity["networks"].items()):
            return False
        try:
            if datetime.fromisoformat(item["started_at"].replace("Z", "+00:00")).year <= 1:
                return False
        except ValueError:
            return False
        if any(value is not None and (
            not isinstance(value, list) or any(not isinstance(arg, str) for arg in value)
        ) for value in (item["entrypoint"], item["cmd"])):
            return False
        if (item["stop_signal"] is not None and not isinstance(item["stop_signal"], str)
                or item["stop_timeout"] is not None and (
                    type(item["stop_timeout"]) is not int or item["stop_timeout"] < -1)):
            return False
    return True


def validated_source_abort(journal_dir, context):
    """Only this operation's durable pre-DDL restoration can close its pending gate."""
    try:
        plan = context["plan"]
        spec = plan["metadata"]["schema_transition"]
        source_head, _target_head = spec_schema_pair(spec)
        if (
            context.get("kind") != "deploy"
            or context.get("schema_phase") != "SOURCE_RESTORED"
            or context.get("schema_effects", {}).get("migration") is not None
            or spec["source"]["head"] != source_head
        ):
            return False
        path = (
            Path(journal_dir)
            / context["operation_id"]
            / "schema-transition/source-restored.json"
        )
        raw = read_ordinary(path, private=True)
        if sha256(raw) != context.get("schema_restore_receipt_sha256"):
            return False
        value = json.loads(raw)
        return (
            value.get("operation_id") == context["operation_id"]
            and value.get("plan_sha256") == sha256(canonical_bytes(plan))
            and value.get("source_head") == source_head
            and value.get("source_restored") is True
            and value.get("ddl_never_issued") is True
            and value.get("target_published") is False
        )
    except (OSError, ReleaseError, ValueError, KeyError, TypeError):
        return False


def material_schema(root):
    release = verify_release(root)
    rows = release.version_record["required_db_schemas"]
    result = {x["service"]: x for x in rows}
    if set(result) != {"backend", "gateway"} or any(
        len(x["heads"]) != 1 for x in result.values()
    ):
        fail("SCHEMA_MATERIAL_CONTRACT_INVALID")
    return release, result


def _migration_intent(plan, binding, backup):
    return {
        "plan_sha256": sha256(canonical_bytes(plan.as_dict())),
        "backup_sha256": backup["sha256"],
        "database": binding["database"],
        "image_id": binding["target"]["image_id"],
        "container_name": binding["migration_container"],
        "source_head": binding["source"]["head"],
        "target_head": binding["target"]["head"],
    }


def _same_migration(first, second):
    return {k: v for k, v in first.items() if k != "confirmed_at_ns"} == {
        k: v for k, v in second.items() if k != "confirmed_at_ns"
    }


def fe010_schema_mode(source, target, services):
    """Keep ordinary deploy from bypassing the same-head writer fence."""
    source_heads = tuple(tuple(source[role]["heads"]) for role in ("backend", "gateway"))
    target_heads = tuple(tuple(target[role]["heads"]) for role in ("backend", "gateway"))
    old = ((BACKEND_0027,), (GATEWAY_0003,))
    new = ((BACKEND_0028,), (GATEWAY_0004,))
    asset_lists = ((BACKEND_0029,), (GATEWAY_0004,))
    hospital_access = ((BACKEND_0030,), (GATEWAY_0004,))
    domain_admission = ((BACKEND_0031,), (GATEWAY_0004,))
    business_settings = ((BACKEND_0032,), (GATEWAY_0004,))
    power = ((BACKEND_0033,), (GATEWAY_0004,))
    preference = ((BACKEND_0034,), (GATEWAY_0004,))
    snapshots = ((BACKEND_0035,), (GATEWAY_0004,))
    asset_snapshots = ((BACKEND_0036,), (GATEWAY_0004,))
    grant_rules = ((BACKEND_0037,), (GATEWAY_0004,))
    lease_allocations = ((BACKEND_0038,), (GATEWAY_0004,))
    access_info = ((BACKEND_0039,), (GATEWAY_0004,))
    capacity = ((BACKEND_0040,), (GATEWAY_0004,))
    network = ((BACKEND_0041,), (GATEWAY_0004,))
    recent = {network, capacity, access_info, grant_rules, lease_allocations, new, asset_lists, hospital_access, domain_admission, business_settings, power, preference, snapshots, asset_snapshots}
    if not any(
        set(pair[0]) & {BACKEND_0028, BACKEND_0029, BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}
        or GATEWAY_0004 in pair[1]
        for pair in (source_heads, target_heads)
    ):
        return None
    if (source_heads, target_heads) == (old, new):
        return "dual_upgrade"
    if (source_heads, target_heads) in {
        (new, asset_lists), (asset_lists, hospital_access), (hospital_access, domain_admission),
        (domain_admission, business_settings), (business_settings, power), (business_settings, preference), (power, preference), (preference, snapshots),
        (preference, asset_snapshots), (snapshots, asset_snapshots), (asset_snapshots, grant_rules), (grant_rules, lease_allocations), (lease_allocations, access_info),
        (access_info, capacity), (capacity, network),
    }:
        return "app_upgrade"
    if source_heads != target_heads or source_heads not in recent:
        fail("SCHEMA_TRANSITION_UNSUPPORTED")
    if set(services) & (set(FE010_WRITERS) | set(DATA) | {"app-migrate", "gateway-migrate"}):
        return "retained_rollback"
    return None


def require_hospital_access_transition(source_head, target_head, source_values, target_values):
    """Keep the additive migration staged and never turn an active policy off."""
    source = source_values.get(HOSPITAL_ACCESS_KEY, "false")
    target = target_values.get(HOSPITAL_ACCESS_KEY, "false")
    if source not in {"false", "true"} or target not in {"false", "true"}:
        fail("SCHEMA_HOSPITAL_ACCESS_SETTING_INVALID")
    if source == "true" and target != "true":
        fail("SCHEMA_HOSPITAL_ACCESS_DOWNGRADE_FORBIDDEN")
    domain_upgrade = (source_head, target_head) == (BACKEND_0030, BACKEND_0031)
    same_grant_schema = source_head == target_head and source_head in {BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}
    preserves_access_policy = (source_head, target_head) in {
        (BACKEND_0039, BACKEND_0040), (BACKEND_0040, BACKEND_0041),
        (BACKEND_0031, BACKEND_0032), (BACKEND_0032, BACKEND_0033), (BACKEND_0032, BACKEND_0034), (BACKEND_0033, BACKEND_0034), (BACKEND_0034, BACKEND_0035), (BACKEND_0034, BACKEND_0036), (BACKEND_0035, BACKEND_0036), (BACKEND_0036, BACKEND_0037), (BACKEND_0037, BACKEND_0038), (BACKEND_0038, BACKEND_0039)
    }
    if preserves_access_policy and (source != target or source_values.get("APP_LDAP_SELF_SERVICE_ENABLED", "false")
                             != target_values.get("APP_LDAP_SELF_SERVICE_ENABLED", "false")):
        fail("SCHEMA_SETTINGS_ACCESS_POLICY_DRIFT")
    if (domain_upgrade and source != "true") or (
        target == "true" and not (domain_upgrade or preserves_access_policy or same_grant_schema)
    ):
        fail("SCHEMA_HOSPITAL_ACCESS_MUST_BE_STAGED")
    activating_access = source == "false" and target == "true"
    admission_flag = "APP_LDAP_SELF_SERVICE_ENABLED"
    if (
        (domain_upgrade or activating_access)
        and target_values.get(admission_flag, "false") != "false"
    ) or (activating_access and source_values.get(admission_flag, "false") != "false"):
        fail("SCHEMA_DOMAIN_SELF_SERVICE_MUST_BE_STAGED")
    return activating_access


def _migration_graph(contract, source_head, target_head):
    graph = contract.get("revisions")
    # Company upgrades may span the exact intermediate revision tested in isolation.
    intermediate = {
        (BACKEND_0032, BACKEND_0034): BACKEND_0033,
        (BACKEND_0034, BACKEND_0036): BACKEND_0035,
    }.get((source_head, target_head))
    if (
        not isinstance(graph, dict)
        or graph.get(target_head) != (intermediate or source_head)
        or (intermediate is not None and graph.get(intermediate) != source_head)
    ):
        fail("SCHEMA_MIGRATION_GRAPH_INVALID")
    seen = set()
    cursor = target_head
    while cursor is not None:
        if cursor in seen or cursor not in graph:
            fail("SCHEMA_MIGRATION_GRAPH_INVALID")
        seen.add(cursor)
        cursor = graph[cursor]
    return sha256(canonical_bytes(graph))


def _gateway_migration_graph(contract, source_head, target_head):
    if source_head == target_head:
        return None
    return _migration_graph(contract, source_head, target_head)


def _guacd_manifest_row(root, material, tag):
    version = material.version_record
    if tag != STOCK_GUACD_IMAGE and tag != f"remote-ops/guacd:{version.get('image_tag')}":
        fail("SCHEMA_GUACD_MATERIAL_MISMATCH")
    rows = json.loads(read_ordinary(root / "offline-images" / "MANIFEST.json"))
    matches = [row for row in rows if row.get("image") == tag]
    if len(matches) != 1 or not re.fullmatch(r"sha256:[0-9a-f]{64}", matches[0].get("image_id", "")):
        fail("SCHEMA_GUACD_MATERIAL_MISMATCH")
    return matches[0]


def _guacd_replacement(plan, native, old, new, source_root, target_root, target_env):
    source_tag = old.version_record.get("guacd_image", STOCK_GUACD_IMAGE)
    target_tag = new.version_record.get("guacd_image", STOCK_GUACD_IMAGE)
    if source_tag == target_tag:
        return None
    if (
        native.values.get(GUACD_IMAGE_KEY, STOCK_GUACD_IMAGE) != source_tag
        or target_env.get(GUACD_IMAGE_KEY, STOCK_GUACD_IMAGE) != target_tag
        or "guacd" not in plan.services
    ):
        fail("SCHEMA_GUACD_REPLACEMENT_UNBOUND")
    source_image = _guacd_manifest_row(source_root, old, source_tag)
    target_image = _guacd_manifest_row(target_root, new, target_tag)
    retag_provenance = None
    retag_labels = {}
    if STOCK_GUACD_IMAGE in {source_tag, target_tag}:
        stock, patched = (source_image, target_image) if source_tag == STOCK_GUACD_IMAGE else (
            target_image, source_image
        )
        if (
            patched["image_id"] == stock["image_id"]
            or patched.get("baseline_image_id") != stock["image_id"]
        ):
            fail("SCHEMA_GUACD_MATERIAL_MISMATCH")
    else:
        fields = ("baseline_reference", "baseline_image_id", "baseline_original_revision", "patch_sha256")
        if (
            source_image["image_id"] != target_image["image_id"]
            or any(source_image.get(key) != target_image.get(key) for key in fields)
            or any(entry.get("build_mode") != "guacd-patched" for entry in (source_image, target_image))
        ):
            fail("SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED")
        retag_provenance = {key: source_image.get(key) for key in fields}
        retag_labels = guacd_retag_labels(retag_provenance, source_image["image_id"])
    for tag, entry in ((source_tag, source_image), (target_tag, target_image)):
        observed = json.loads(native.run(["image", "inspect", tag]))
        if (
            len(observed) != 1
            or observed[0].get("Id") != entry["image_id"]
            or observed[0].get("Os") != "linux"
            or observed[0].get("Architecture") != "amd64"
            or tag not in (observed[0].get("RepoTags") or [])
        ):
            fail("SCHEMA_GUACD_IMAGE_MISMATCH")
        labels = observed[0].get("Config", {}).get("Labels") or {}
        if any(labels.get(key) != value for key, value in retag_labels.items()):
            fail("SCHEMA_GUACD_IMAGE_MISMATCH")

    row = native.service("guacd")
    identity = native.identity(row)
    if (
        row["State"]["Running"] is not True or row["Config"]["Image"] != source_tag
        or identity["image_id"] != source_image["image_id"]
    ):
        fail("SCHEMA_GUACD_SOURCE_MISMATCH")
    transfer_name = native.values.get("GUAC_TRANSFER_VOLUME_NAME")
    mounts = [mount for mount in identity["mounts"] if mount["Destination"] == "/transfer"]
    if (
        not transfer_name or target_env.get("GUAC_TRANSFER_VOLUME_NAME") != transfer_name
        or len(mounts) != 1 or mounts[0]["Type"] != "volume"
        or mounts[0]["Name"] != transfer_name or mounts[0]["RW"] is not True
    ):
        fail("SCHEMA_GUACD_TRANSFER_VOLUME_CHANGED")
    volumes = json.loads(native.run(["volume", "inspect", transfer_name]))
    if (
        len(volumes) != 1 or volumes[0].get("Name") != transfer_name
        or volumes[0].get("Driver") != "local"
        or volumes[0].get("Mountpoint") != mounts[0]["Source"]
        or not volumes[0].get("CreatedAt")
    ):
        fail("SCHEMA_GUACD_TRANSFER_VOLUME_CHANGED")
    return {
        "source": {"tag": source_tag, "image_id": source_image["image_id"], "object": identity},
        "target": {"tag": target_tag, "image_id": target_image["image_id"]},
        "guac_db": native.identity(native.service("guac-db")),
        **({"retag_provenance": retag_provenance} if retag_provenance is not None else {}),
        "transfer_volume": {
            "name": transfer_name,
            "mountpoint": volumes[0]["Mountpoint"],
            "created_at": volumes[0]["CreatedAt"],
            "driver": volumes[0]["Driver"],
        },
    }


def _target_up_intent(plan, spec):
    intent = {"target": spec["target"], "services": list(plan.services)}
    if "guacd_replacement" in spec:
        intent["guacd_replacement"] = spec["guacd_replacement"]
    return intent


def optional_plan(plan, source_revision, *, docker="docker", default_services=False):
    source_root = Path(source_revision.source.version_root)
    target_root = Path(plan.version_root)
    from .source_material import verify_bound_source

    old = verify_bound_source(source_root, source_revision.source)
    source = {x["service"]: x for x in old.version_record["required_db_schemas"]}
    new, target = material_schema(target_root)
    if set(source) != {"backend", "gateway"} or any(
        len(contract["heads"]) != 1 for contract in source.values()
    ):
        fail("SCHEMA_MATERIAL_CONTRACT_INVALID")
    mode = fe010_schema_mode(source, target, plan.services)
    retained = plan.metadata.get("profile") == "retained-rollback" or mode == "retained_rollback"
    app_upgrade = mode == "app_upgrade"
    source_head, target_head = (source["backend"]["heads"][0], target["backend"]["heads"][0])
    activates_hospital_access = False
    if {BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}.intersection((source_head, target_head)):
        activates_hospital_access = require_hospital_access_transition(
            source_head, target_head,
            parse_env(read_ordinary(source_root / ".env", private=True).decode()),
            parse_env(read_ordinary(target_root / ".env", private=True).decode()),
        )
        if activates_hospital_access and not retained:
            fail("SCHEMA_HOSPITAL_ACCESS_COORDINATED_SWITCH_REQUIRED")
    changing_guacd = old.version_record.get("guacd_image", STOCK_GUACD_IMAGE) != (
        new.version_record.get("guacd_image", STOCK_GUACD_IMAGE)
    )
    if changing_guacd and (
        mode not in {"retained_rollback", "app_upgrade"} or default_services or "guacd" not in plan.services
    ):
        fail("SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED")
    if retained:
        plan = replace(plan, metadata={**plan.metadata, "profile": "retained-rollback"})
    if (
        not retained
        and source["backend"]["heads"] == target["backend"]["heads"]
        and source["gateway"]["heads"] == target["gateway"]["heads"]
    ):
        return plan
    if plan.metadata.get("profile") not in {"ordinary", "retained-rollback"}:
        fail("SCHEMA_TRANSITION_UNSUPPORTED")
    if retained:
        if (source_head, target_head) not in RETAINED_SCHEMA_PAIRS:
            fail("SCHEMA_TRANSITION_UNSUPPORTED")
    else:
        schema_pair(source_head, target_head)
    require_schema_source_commit(source_head, target_head, source_revision.source.source_commit)
    paired = retained or app_upgrade or (source_head, target_head) == (BACKEND_0027, BACKEND_0028)
    old_gateway = source["gateway"]["heads"][0]
    new_gateway = target["gateway"]["heads"][0]
    if paired and (old_gateway, new_gateway) != (GATEWAY_0004 if retained or app_upgrade else GATEWAY_0003, GATEWAY_0004):
        fail("SCHEMA_TRANSITION_UNSUPPORTED")
    if not paired and old_gateway != new_gateway:
        fail("SCHEMA_TRANSITION_UNSUPPORTED")
    if paired and default_services:
        # Fresh-install defaults include data roles. A paired migration owns
        # only the writers and must preserve every existing data container.
        plan = replace(plan, services=tuple(dict.fromkeys((
            *(service for service in plan.services if service not in DATA), *WRITERS,
        ))))
    spec = {
        "version": 2 if paired else 1,
        "source": {
            "root": str(source_root),
            "source_commit": source_revision.source.source_commit,
            "head": source_head,
        },
        "target": {
            "root": str(target_root),
            "source_commit": plan.source_commit,
            "head": target_head,
            "graph_sha256": None if retained else _migration_graph(target["backend"], source_head, target_head),
        },
        "gateway_head": old_gateway,
        "migration_container": "remoteops-c2-migrate-" + plan.operation_id,
        "database": {},
    }
    if retained:
        spec["mode"] = "retained_rollback"
    elif app_upgrade:
        spec["mode"] = "app_upgrade"
    if paired:
        spec["gateway"] = {
            "database": {},
            "source": {"head": old_gateway},
            "target": {
                "head": new_gateway,
                "graph_sha256": _gateway_migration_graph(target["gateway"], old_gateway, new_gateway),
            },
            "migration_container": "remoteops-fe010-gateway-migrate-" + plan.operation_id,
        }
    temporary = replace(plan, metadata={**plan.metadata, "schema_transition": spec})
    native = NativeSchemaTransition(
        temporary,
        target_root / "private" / "schema-plan" / plan.operation_id,
        docker=docker,
    )
    spec["database"] = native.identity(native.service("app-mysql"))
    if native.schema()["head"] != source_head:
        fail("SCHEMA_SOURCE_HEAD_MISMATCH")
    target_env = parse_env(read_ordinary(target_root / ".env", private=True).decode())
    if (
        target_env["COMPOSE_PROJECT_NAME"] != plan.project
        or native.values["COMPOSE_PROJECT_NAME"] != plan.project
    ):
        fail("SCHEMA_PROJECT_MISMATCH")
    if target_env.get("APP_REGISTRATION_ENABLED", "false") != "false":
        fail("SCHEMA_C2_MUST_BE_STAGED")
    if paired and target_env.get("REMOTE_OPS_COLLABORATION_ENABLED", "false") != "false":
        fail("SCHEMA_FE010_MUST_BE_DISABLED")
    if (retained or app_upgrade) and native.values.get("REMOTE_OPS_COLLABORATION_ENABLED", "false") != "false":
        fail("SCHEMA_FE010_MUST_BE_DISABLED")
    manifest = json.loads(
        read_ordinary(target_root / "offline-images" / "MANIFEST.json")
    )
    expected = {x["image"]: x["image_id"] for x in manifest}
    for tag, image_id in expected.items():
        actual = json.loads(native.run(["image", "inspect", tag]))
        if len(actual) != 1 or actual[0]["Id"] != image_id:
            fail("SCHEMA_TARGET_IMAGE_MISMATCH")
    bindings = [("api", "API_IMAGE", spec)]
    if paired:
        gateway = spec["gateway"]
        if any(target_env.get(key) != native.values.get(key) for key in (
            "APP_MYSQL_DATABASE", "APP_MYSQL_USER", "GATEWAY_MYSQL_DATABASE", "GATEWAY_MYSQL_USER",
        )):
            fail("SCHEMA_DATABASE_CONFIG_CHANGED")
        gateway["database"] = native.identity(native.service("gateway-db"))
        if gateway["database"]["id"] == spec["database"]["id"]:
            fail("SCHEMA_DATABASE_IDENTITY_CHANGED")
        if native.gateway().schema()["head"] != old_gateway:
            fail("SCHEMA_SOURCE_HEAD_MISMATCH")
        bindings.append(("gateway", "GATEWAY_IMAGE", gateway))
    for role, image_key, binding in bindings:
        source_role = native.service(role)
        if (source_role["Config"].get("Labels") or {}).get(
            "org.opencontainers.image.revision"
        ) != source_revision.source.source_commit:
            fail("SCHEMA_SOURCE_IMAGE_MISMATCH")
        tag = target_env[image_key]
        target_image = json.loads(native.run(["image", "inspect", tag]))
        if (
            len(target_image) != 1
            or target_image[0].get("Id") != expected.get(tag)
            or (target_image[0]["Config"].get("Labels") or {}).get(
                "org.opencontainers.image.revision"
            ) != plan.source_commit
        ):
            fail("SCHEMA_TARGET_IMAGE_MISMATCH")
        binding["source"]["image_id"] = source_role["Image"]
        binding["target"]["image_id"] = target_image[0]["Id"]
    for axis, root in [("source", source_root), ("target", target_root)]:
        for key, path in [
            ("h_sha256", "scripts/fe012-21-contract-preflight.sh"),
            ("env_sha256", ".env"),
            ("compose_sha256", "docker-compose.yml"),
        ]:
            spec[axis][key] = sha256(
                read_ordinary(
                    root / path,
                    private=path.startswith(".") or path == "docker-compose.yml",
                )
            )
        values = parse_env(read_ordinary(root / ".env", private=True).decode())
        values.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", None)
        spec[axis]["semantic_env_sha256"] = sha256(canonical_bytes(values))
    if not (
        set(WRITERS) | {"frontend", "gateway", "gateway-worker", "guacamole"}
    ) <= set(plan.services):
        fail("SCHEMA_WRITER_TARGET_INCOMPLETE")
    allowed_data = {"guacd"} if changing_guacd else set()
    if (set(plan.services) & set(DATA)) - allowed_data:
        fail("SCHEMA_DATA_RECREATE_FORBIDDEN")
    if changing_guacd:
        if set(plan.services) != _GUACD_REPLACEMENT_SERVICES:
            fail("SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED")
        spec["guacd_replacement"] = _guacd_replacement(
            plan, native, old, new, source_root, target_root, target_env
        )
    if source_head in {BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
        native.assert_hospital_access_source()
    if target_env.get(HOSPITAL_ACCESS_KEY) == "true":
        native.assert_hospital_access_target()
    if activates_hospital_access:
        spec["hospital_access_activation"] = native.hospital_access_baseline()
    return replace(plan, metadata={**plan.metadata, "schema_transition": spec})


class SchemaTransition:
    def __init__(self, engine, native_factory=NativeSchemaTransition):
        self.engine = engine
        self.native_factory = native_factory
        self.source_head, self.target_head = SOURCE_HEAD, TARGET_HEAD

    def save(self, context, phase=None):
        if phase:
            context["schema_phase"] = phase
            context["phase"] = phase
        self.engine._write_journal(context)

    def exec_denied_continuation(self, context, high, native, plan, path, forward_path,
                                bound, binding_path, directory, capture, healthy_target):
        """One expressly approved first entry after the exact D6 OS denial."""
        from .source_material import verify_controller_source
        engine = self.engine
        approval_raw = read_ordinary(Path(path), private=True)
        a = json.loads(approval_raw)
        attempt = _EXEC_DENIED_ATTEMPT
        if (plan.operation_id != _EXEC_DENIED_OPERATION
                or bound["native_invocation_id"] != attempt
                or bound["controller_source"] != "d6cf7c9d88c377bcb43f08ac8124ccea8a365146"
                or bound["controller_manifest_sha256"] != "f970c30933034ddbabeaf10aefa2b0078f71df312504cc94a425d970034c6f67"
                or bound["native_script_sha256"] != "e036ad4b6af595343d021f66cdb32c7e0014cd62b8ad132a4db52156a85ce34e"
                or a.get("contract") != "C2_PERMISSION_DENIED_EXEC_CONTINUATION_V1"
                or a.get("version") != 1 or a.get("approved_by") != "PM"
                or a.get("operation_id") != plan.operation_id or a.get("attempt_id") != attempt
                or a.get("native_binding_sha256") != sha256(read_ordinary(binding_path, private=True))
                or a.get("forward_approval_sha256") != sha256(read_ordinary(Path(forward_path), private=True))
                or context["schema_effects"]["enable"]["state"] not in {"ISSUED", "CONFIRMED"}):
            fail("EXEC_CONTINUATION_APPROVAL_INVALID")
        executor = a["executor"]
        root = verify_controller_source(executor)
        if root != Path(__file__).resolve().parents[2] or stat.S_IMODE(root.stat().st_mode) != 0o700:
            fail("EXEC_CONTINUATION_EXECUTOR_INVALID")
        execution_identity = engine.adapter.native_execution_identity()
        if (a.get("execution_identity") != execution_identity or execution_identity["host_runtime"] is None
                or execution_identity["interpreter"] is None
                or execution_identity["interpreter"]["path"] != "/usr/bin/bash"):
            fail("EXEC_CONTINUATION_EXECUTOR_CHANGED")
        original_paths = {"claim": directory.parent / "single-attempt.json", "attempt_intent": directory / "intent.json",
                          "approval_consumed": directory / "approval-consumed.json", "original_unknown": directory / "original-unknown.json",
                          "denied_intent": capture / "intent.json", "denied_outcome": capture / "outcome.json",
                          "denied_stdout": capture / "stdout.private", "denied_stderr": capture / "stderr.private"}
        if set(a["original_files"]) != set(original_paths):
            fail("EXEC_CONTINUATION_ORIGINAL_CHANGED")
        for key, original in original_paths.items():
            if sha256(read_ordinary(original, private=True)) != a["original_files"][key]:
                fail("EXEC_CONTINUATION_ORIGINAL_CHANGED")
        old_intent = read_private_json(capture / "intent.json")
        denied = read_private_json(capture / "outcome.json")
        script = Path(bound["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
        if (stat.S_IMODE(script.lstat().st_mode) != 0o644 or os.access(script, os.X_OK)
                or old_intent.get("actual_script") != str(script) or old_intent.get("actual_script_sha256") != bound["native_script_sha256"]
                or old_intent.get("native_controller_binding") != str(binding_path)
                or old_intent.get("action") != "enable" or old_intent.get("parent_journal") != str(engine._journal_path(plan.operation_id))
                or old_intent.get("source_commit") != plan.source_commit or old_intent.get("plan_sha256") != bound["plan_sha256"]
                or old_intent.get("parent_sha256") != read_private_json(Path(forward_path))["original_unknown_journal_sha256"]
                or type(old_intent.get("parent_fd")) is not int
                or old_intent.get("argv") != [str(script), "--controller-binding", str(binding_path), "enable", "--reason", "ACTIVATION_BEGIN",
                    "--parent-fd", str(old_intent["parent_fd"]), "--parent-journal", str(engine._journal_path(plan.operation_id))]
                or denied.get("status") != "UNKNOWN" or denied.get("code") != "CONTROL_EXECUTION_UNKNOWN"
                or denied.get("exception") != "PermissionError" or denied.get("timeout") is not False or denied.get("exit") is not None
                or denied.get("parent_journal") != str(engine._journal_path(plan.operation_id))
                or denied.get("stdout_path") != str(capture / "stdout.private") or denied.get("stderr_path") != str(capture / "stderr.private")
                or denied.get("stdout_sha256") != sha256(b"") or denied.get("stderr_sha256") != sha256(b"")
                or read_ordinary(capture / "stdout.private", private=True) != b"" or read_ordinary(capture / "stderr.private", private=True) != b""):
            fail("EXEC_CONTINUATION_NOT_EXACT_OS_DENIAL")
        def approved_record(name):
            ref = a[name]
            raw = read_ordinary(Path(ref["path"]), private=True)
            if sha256(raw) != ref["sha256"]:
                fail("EXEC_CONTINUATION_ORIGINAL_CHANGED")
            return json.loads(raw)
        invocation = approved_record("denied_invocation")
        output = approved_record("denied_output")
        install = approved_record("native_installation")
        if type(invocation.get("pid")) is not int or invocation["pid"] <= 0:
            fail("EXEC_CONTINUATION_ORIGINAL_PROCESS_UNPROVEN")
        proc = Path("/proc") / str(invocation["pid"]) / "stat"
        if (invocation.get("operation_id") != plan.operation_id or invocation.get("attempt_id") != attempt
                or invocation.get("controller_source") != bound["controller_source"]
                or proc.exists() and proc.read_text().rsplit(")", 1)[1].split()[0] != "Z"
                or output.get("status") != "UNKNOWN" or output.get("operation_id") != plan.operation_id
                or install.get("source") != bound["controller_source"] or install.get("files") != 1071
                or install.get("full_hash_mode_owner_nlink_exact_files_dirs") is not True
                or install.get("no_extra_cache") is not True):
            fail("EXEC_CONTINUATION_ORIGINAL_PROCESS_UNPROVEN")
        execution = {"approval_sha256": sha256(approval_raw), "executor": executor,
                     "native_controller_source": bound["controller_source"], "material_source": plan.source_commit,
                     "attempt_id": attempt, "original_files": a["original_files"], "execution_identity": execution_identity,
                     "parent_sha256": a["failed_journal_sha256"]}
        extra = capture / "exec-continuation"
        execution_intent = extra / "intent.json"
        if execution_intent.exists():
            if read_private_json(execution_intent) != execution or sha256(read_ordinary(extra / "denied-journal.json", private=True)) != a["failed_journal_sha256"]:
                fail("EXEC_CONTINUATION_INTENT_CHANGED")
            if read_private_json(extra / "approval-consumed.json").get("approval_sha256") != sha256(approval_raw):
                fail("EXEC_CONTINUATION_CONSUMPTION_INVALID")
            return execution
        if extra.exists() or os.path.lexists(Path("/var/lib/remote-ops/native-control-captures") / attempt):
            fail("EXEC_CONTINUATION_ALREADY_ENTERED_OR_RESERVED")
        parent = engine._journal_path(plan.operation_id)
        parent_raw = read_ordinary(parent, private=True)
        if (sha256(parent_raw) != a["failed_journal_sha256"]
                or json.loads(parent_raw).get("detail") != "ENABLE_FORWARD_NATIVE_UNCONFIRMED"
                or json.loads(parent_raw).get("status") != "UNKNOWN"
                or context["schema_effects"]["enable"]["state"] != "ISSUED"):
            fail("EXEC_CONTINUATION_JOURNAL_CHANGED")
        if native.read_backup() != context["schema_backup"]:
            fail("EXEC_CONTINUATION_BACKUP_CHANGED")
        fresh = native.confirm_migration()
        if {k:v for k,v in fresh.items() if k != "confirmed_at_ns"} != {k:v for k,v in context["schema_migration_receipt"].items() if k != "confirmed_at_ns"}:
            fail("EXEC_CONTINUATION_MIGRATION_CHANGED")
        with high.control(engine.control_lock_path):
            healthy_target()
            facts = native.forward_enable_no_commit(read_private_json(Path(forward_path)))
            high.assert_valid()
            extra.mkdir(mode=0o700)
            fsync_directory(extra.parent)
            atomic_write(extra / "denied-journal.json", parent_raw, replace=False)
            atomic_write(extra / "approval-consumed.json", canonical_bytes({"approval_sha256": sha256(approval_raw), "facts": facts}), replace=False)
            atomic_write(execution_intent, canonical_bytes(execution), replace=False)
        adapter = engine.adapter
        adapter.native_controller_binding = binding_path
        adapter.native_capture_id = attempt
        adapter.exec_continuation_context = execution
        adapter.control_receipt_sink = None
        result = engine._control_call("enable", high, parent)
        if getattr(result, "status", None) != "PASS":
            fail("EXEC_CONTINUATION_NATIVE_UNCONFIRMED")
        return execution

    def install_control_sink(
        self, context, native, plan, action, *, parent_journal=None
    ):
        path = native.directory / ("control-native-" + action + ".json")
        parent = parent_journal or self.engine._journal_path(plan.operation_id)
        parent_digest = (
            sha256(read_ordinary(parent, private=True)) if parent_journal else None
        )
        expected = (
            "ENABLE_CONFIRMED" if action == "enable" else "DISABLE_DRAIN_CONFIRMED"
        )

        def sink(actual, journal_path, outcome, stdout_sha256):
            if (
                actual != action
                or Path(journal_path) != parent
                or parent_digest is not None
                and sha256(read_ordinary(parent, private=True)) != parent_digest
                or outcome.status != "PASS"
                or outcome.code != expected
                or outcome.fields.get("RESULT") != "PASS"
            ):
                fail("SCHEMA_CONTROL_NATIVE_RECEIPT_INVALID")
            value = {
                "operation_id": plan.operation_id,
                "action": action,
                "plan_sha256": sha256(canonical_bytes(plan.as_dict())),
                "status": outcome.status,
                "code": outcome.code,
                "fields": dict(outcome.fields),
                "stdout_sha256": stdout_sha256,
                "source_parent_sha256": parent_digest,
            }
            atomic_write(path, canonical_bytes(value), mode=0o600, replace=False)

        self.engine.adapter.control_receipt_sink = sink

        def read():
            value = read_private_json(path)
            if (
                value.get("operation_id") != plan.operation_id
                or value.get("action") != action
                or value.get("plan_sha256") != sha256(canonical_bytes(plan.as_dict()))
                or value.get("status") != "PASS"
                or value.get("code") != expected
                or value.get("fields", {}).get("RESULT") != "PASS"
                or value.get("source_parent_sha256") != parent_digest
                or parent_digest is not None
                and sha256(read_ordinary(parent, private=True)) != parent_digest
            ):
                fail("SCHEMA_CONTROL_NATIVE_RECEIPT_INVALID")
            return value

        return read

    def source_restore_parent(self, context, high, native, plan):
        """A separate source-bound native parent, linked to the immutable deploy."""
        from uuid import UUID, uuid5

        engine = self.engine
        high.assert_valid()
        source = plan.metadata["schema_transition"]["source"]
        if not plan.base_revision:
            fail("SCHEMA_SOURCE_RESTORE_REVISION_MISSING")
        disable = context.get("schema_effects", {}).get("disable", {})
        if disable.get("state") != "CONFIRMED":
            fail("SCHEMA_SOURCE_RESTORE_DRAIN_PROOF_MISSING")
        proof = self.install_control_sink(context, native, plan, "disable")()
        child_id = str(uuid5(UUID(plan.operation_id), "schema-pre-ddl-source-restore"))
        child_plan = replace(
            plan,
            operation_id=child_id,
            version_root=source["root"],
            source_commit=source["source_commit"],
            target_revision=plan.base_revision,
            metadata={
                "previous_version_root": source["root"],
                "previous_source_commit": source["source_commit"],
                "source_restore_of": plan.operation_id,
                "source_image_id": source["image_id"],
            },
        )
        payload = engine._initial_context(child_plan)
        payload["source_restore_authority"] = {
            "deployment_operation_id": plan.operation_id,
            "deployment_plan_sha256": sha256(canonical_bytes(plan.as_dict())),
            "source": source,
            "original_admission": context["admission_before"],
            "disable_receipt_sha256": sha256(canonical_bytes(proof)),
            "ddl_never_issued": True,
        }
        directory = native.directory / "source-control-parent"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / (child_id + ".json")
        raw = canonical_bytes(payload)
        if path.exists():
            if read_ordinary(path, private=True) != raw:
                fail("SCHEMA_SOURCE_RESTORE_PARENT_CHANGED")
        else:
            atomic_write(path, raw, mode=0o600, replace=False)
        context["schema_source_control_parent"] = {
            "path": str(path),
            "sha256": sha256(raw),
        }
        self.save(context)
        return path

    def effect(self, context, high, name, intent, issue, confirm):
        high.assert_valid()
        effects = context.setdefault("schema_effects", {})
        effect = effects.get(name)
        if effect is not None:
            if effect.get("intent") != intent:
                fail("SCHEMA_EFFECT_INTENT_CHANGED")
            if effect.get("state") == "CONFIRMED":
                return effect["receipt"]
            # Already issued: never run issue again, including absence of a container.
            receipt = confirm()
        else:
            effects[name] = {"state": "ISSUED", "intent": intent}
            self.save(context)
            receipt = issue()
        if receipt is None:
            fail("SCHEMA_EFFECT_UNCONFIRMED")
        effects[name].update(state="CONFIRMED", receipt=receipt)
        self.save(context)
        return receipt

    def backup_databases(self, context, high, native, plan):
        spec = plan.metadata["schema_transition"]
        native.confirm_stopped(context["schema_source_baseline"])
        context["schema_backup"] = self.effect(
            context, high, "backup",
            {"database": spec["database"], "head": spec["source"]["head"]},
            native.backup, native.read_backup,
        )
        if spec["version"] == 2:
            gateway = native.gateway()
            binding = spec["gateway"]
            context["schema_gateway_backup"] = self.effect(
                context, high, "gateway-backup",
                {"database": binding["database"], "head": binding["source"]["head"]},
                gateway.backup, gateway.read_backup,
            )

    def migrate_databases(self, context, high, native, plan):
        """Recover only issued identities, then migrate each role exactly once."""
        spec = plan.metadata["schema_transition"]
        if spec["version"] == 1:
            native.confirm_stopped(context["schema_source_baseline"])
            native.read_backup()
            context["schema_migration_receipt"] = self.effect(
                context, high, "migration",
                _migration_intent(plan, spec, context["schema_backup"]),
                native.issue_migration, native.confirm_migration,
            )
            native.assert_data(context["schema_data_baseline"])
            return

        members = (
            (native, spec, "backup", "migration", "schema_backup", "schema_migration_receipt"),
            (native.gateway(), spec["gateway"], "gateway-backup", "gateway-migration",
             "schema_gateway_backup", "schema_gateway_migration_receipt"),
        )
        effects = context.get("schema_effects", {})
        app_upgrade = spec.get("mode") == "app_upgrade"
        # Check both protected backups before either permanent DDL operation.
        for role, binding, backup_name, _, backup_key, _ in members:
            record = effects.get(backup_name, {})
            backup = context[backup_key]
            if (
                record.get("state") != "CONFIRMED"
                or record.get("intent") != {"database": binding["database"], "head": binding["source"]["head"]}
                or record.get("receipt") != backup
                or role.read_backup() != backup
            ):
                fail("SCHEMA_PAIRED_BACKUP_UNCONFIRMED")

        # A previous process may have exited between issuing the command and
        # recording its native receipt. Read back those one-shots before
        # the stopped-writer event audit examines their Docker lifecycle.
        migration_members = members[:1] if app_upgrade else members
        if app_upgrade:
            self.retained_gateway_proof(context, native, plan)
        for role, binding, _, migration_name, backup_key, receipt_key in migration_members:
            issued = effects.get(migration_name)
            if issued is None:
                if role.migration_object() is not None or role.schema()["head"] != binding["source"]["head"]:
                    fail("SCHEMA_PAIRED_UNISSUED_STATE_CHANGED")
                continue
            intent = _migration_intent(plan, binding, context[backup_key])
            if issued.get("intent") != intent:
                fail("SCHEMA_EFFECT_INTENT_CHANGED")
            high.assert_valid()
            fresh = role.confirm_migration()
            if issued.get("state") == "CONFIRMED":
                if not _same_migration(fresh, issued["receipt"]):
                    fail("SCHEMA_PAIRED_MIGRATION_CHANGED")
            elif issued.get("state") == "ISSUED":
                issued.update(state="CONFIRMED", receipt=fresh)
                self.save(context)
            else:
                fail("SCHEMA_PAIRED_EFFECT_INVALID")
            context[receipt_key] = issued["receipt"]

        for role, binding, _, migration_name, backup_key, receipt_key in migration_members:
            native.confirm_stopped(context["schema_source_baseline"])
            native.assert_data(context["schema_data_baseline"])
            context[receipt_key] = self.effect(
                context, high, migration_name,
                _migration_intent(plan, binding, context[backup_key]),
                role.issue_migration, role.confirm_migration,
            )
        native.assert_data(context["schema_data_baseline"])
        native.confirm_stopped(context["schema_source_baseline"])
        if app_upgrade:
            context["schema_gateway_retained"] = self.retained_gateway_proof(context, native, plan)

    def retained_gateway_proof(self, context, native, plan):
        """The application-only upgrade preserves the exact Gateway database."""
        spec = plan.metadata["schema_transition"]
        binding = spec["gateway"]
        gateway = native.gateway()
        effects = context.get("schema_effects", {})
        backup = context.get("schema_gateway_backup")
        baseline = context["schema_data_baseline"]
        if (
            spec.get("mode") != "app_upgrade"
            or "gateway-migration" in effects
            or gateway.migration_object() is not None
            or gateway.schema()["head"] != binding["target"]["head"]
            or binding["source"]["head"] != binding["target"]["head"]
            or baseline["gateway_schema"]["head"] != binding["source"]["head"]
            or baseline["data_objects"].get("gateway-db") != binding["database"]
            or effects.get("gateway-backup", {}).get("state") != "CONFIRMED"
            or not isinstance(backup, dict) or not backup.get("sha256")
            or gateway.read_backup() != backup
        ):
            fail("SCHEMA_TARGET_UP_GATEWAY_PROOF_CHANGED")
        return {
            "gateway_head": binding["target"]["head"],
            "gateway_data_baseline": baseline["gateway_data"],
            "backup_sha256": backup["sha256"],
            "migration_issued": False,
        }

    def issued_target_basis(self, context, native, plan):
        """The original pre-up preservation gates precede the durable up intent.

        Once that intent exists, old writers may have been replaced and normal
        target startup may have written data. Confirm the issued effect from
        its original migration/backup/phase evidence and retained physical data.
        """
        spec = plan.metadata["schema_transition"]
        if spec.get("mode") == "retained_rollback":
            self.confirm_retained_databases(context, native, plan, target_issued=True)
            return
        self.source_head, self.target_head = spec_schema_pair(spec)
        effects = context.get("schema_effects", {})
        if not isinstance(effects, dict):
            fail("SCHEMA_TARGET_UP_PRIOR_PROOF_INVALID")
        up = effects.get("target-up", {})
        backup = context.get("schema_backup")
        migration = context.get("schema_migration_receipt")
        data = context.get("schema_data_baseline", {})
        source = context.get("schema_source_baseline", {})
        if not all(isinstance(value, dict) for value in (
            up, data, source, effects.get("backup", {}), effects.get("migration", {}),
            effects.get("stop-writers", {}),
        )):
            fail("SCHEMA_TARGET_UP_PRIOR_PROOF_INVALID")
        expected_migration = _migration_intent(plan, spec, backup) if (
            isinstance(backup, dict) and backup.get("sha256")
        ) else None
        if (
            context.get("schema_phase") not in {"MIGRATION_CONFIRMED", "DATABASES_CONFIRMED"}
            or up.get("state") not in {"ISSUED", "CONFIRMED"}
            or up.get("intent") != _target_up_intent(plan, spec)
            or not isinstance(backup, dict) or not backup.get("sha256")
            or effects.get("backup", {}).get("state") != "CONFIRMED"
            or effects["backup"].get("receipt") != backup
            or effects.get("migration", {}).get("state") != "CONFIRMED"
            or effects["migration"].get("intent") != expected_migration
            or not isinstance(migration, dict)
            or effects["migration"].get("receipt") != migration
            or effects.get("stop-writers", {}).get("state") != "CONFIRMED"
            or effects["stop-writers"].get("intent") != source.get("writers")
            or effects["stop-writers"].get("receipt", {}).get("writers_stopped") is not True
            or not data.get("data")
            or data.get("schema", {}).get("head") != self.source_head
            or source.get("schema", {}).get("head") != self.source_head
            or set(data.get("data_objects", {})) != set(DATA)
            or data["data_objects"] != source.get("data_objects")
            or data["data_objects"].get("app-mysql") != spec["database"]
            or not valid_data_lifetimes(data)
            or up.get("state") == "CONFIRMED" and not all(
                up.get("receipt", {}).get(key) is True for key in
                ("source_verified", "images_verified", "schema_verified", "dependencies_verified", "healthy")
            )
        ):
            fail("SCHEMA_TARGET_UP_PRIOR_PROOF_INVALID")
        if native.read_backup() != backup:
            fail("SCHEMA_TARGET_UP_BACKUP_CHANGED")
        if not _same_migration(native.confirm_migration(), migration):
            fail("SCHEMA_TARGET_UP_MIGRATION_CHANGED")
        if spec.get("mode") == "app_upgrade":
            if context.get("schema_gateway_retained") != self.retained_gateway_proof(context, native, plan):
                fail("SCHEMA_TARGET_UP_GATEWAY_PROOF_CHANGED")
        elif spec["version"] == 2:
            binding = spec["gateway"]
            gateway = native.gateway()
            gateway_backup = context.get("schema_gateway_backup")
            gateway_migration = context.get("schema_gateway_migration_receipt")
            if (
                not isinstance(gateway_backup, dict) or not gateway_backup.get("sha256")
                or not isinstance(gateway_migration, dict)
                or data["data_objects"].get("gateway-db") != binding["database"]
                or data.get("gateway_schema", {}).get("head") != binding["source"]["head"]
                or not data.get("gateway_data")
                or effects.get("gateway-backup", {}).get("state") != "CONFIRMED"
                or effects["gateway-backup"].get("receipt") != gateway_backup
                or effects.get("gateway-migration", {}).get("state") != "CONFIRMED"
                or effects["gateway-migration"].get("intent") != _migration_intent(plan, binding, gateway_backup)
                or effects["gateway-migration"].get("receipt") != gateway_migration
                or gateway.read_backup() != gateway_backup
                or not _same_migration(gateway.confirm_migration(), gateway_migration)
            ):
                fail("SCHEMA_TARGET_UP_GATEWAY_PROOF_CHANGED")
        replacement = spec.get("guacd_replacement")
        if replacement is None:
            native.assert_objects(data)
        else:
            native.assert_objects(
                data, guacd_replacement=replacement,
                guacd_target_required=up["state"] == "CONFIRMED",
            )

    def confirm_retained_databases(self, context, native, plan, *, target_issued=False):
        """A code rollback keeps both new database schemas and their rows."""
        spec = plan.metadata["schema_transition"]
        gateway = native.gateway()
        effects = context.get("schema_effects", {})
        source = context["schema_source_baseline"]
        data = context["schema_data_baseline"]
        if (
            "migration" in effects
            or "gateway-migration" in effects
            or native.migration_object() is not None
            or gateway.migration_object() is not None
            or native.schema()["head"] != spec["target"]["head"]
            or gateway.schema()["head"] != spec["gateway"]["target"]["head"]
            or effects.get("stop-writers", {}).get("state") != "CONFIRMED"
            or effects["stop-writers"]["receipt"].get("writers_stopped") is not True
            or effects["stop-writers"]["intent"] != source["writers"]
            or data["data_objects"] != source["data_objects"]
            or data["data_objects"].get("app-mysql") != spec["database"]
            or data["data_objects"].get("gateway-db") != spec["gateway"]["database"]
            or not valid_data_lifetimes(data)
        ):
            fail("SCHEMA_RETAINED_ROLLBACK_UNCONFIRMED")
        receipt = {
            "data_baseline_sha256": sha256(canonical_bytes(data)),
            "application_head": spec["target"]["head"],
            "gateway_head": spec["gateway"]["target"]["head"],
            "migration_issued": False,
        }
        activation = spec.get("hospital_access_activation")
        if activation is not None:
            if not target_issued and native.hospital_access_baseline() != activation:
                fail("SCHEMA_HOSPITAL_ACCESS_BASELINE_CHANGED")
            receipt["hospital_access_activation"] = activation
        replacement = spec.get("guacd_replacement")
        if replacement is not None:
            if (data["data_objects"].get("guacd") != replacement["source"]["object"]
                or data["data_objects"].get("guac-db") != replacement["guac_db"]):
                fail("SCHEMA_GUACD_SOURCE_MISMATCH")
            receipt["guacd_replacement_sha256"] = sha256(canonical_bytes(replacement))
        if target_issued:
            up = effects.get("target-up", {})
            if (
                context.get("schema_phase") != "DATABASES_CONFIRMED"
                or context.get("schema_retained_receipt") != receipt
                or up.get("state") not in {"ISSUED", "CONFIRMED"}
                or up.get("intent") != _target_up_intent(plan, spec)
                or (replacement is not None and up["state"] == "CONFIRMED"
                    and up.get("receipt", {}).get("guacd_replacement_sha256")
                    != receipt["guacd_replacement_sha256"])
            ):
                fail("SCHEMA_RETAINED_ROLLBACK_PRIOR_PROOF_INVALID")
            if replacement is None:
                native.assert_objects(data)
            else:
                native.assert_objects(
                    data, guacd_replacement=replacement,
                    guacd_target_required=up["state"] == "CONFIRMED",
                )
        else:
            native.confirm_stopped(source)
            native.assert_data(data)
        return receipt

    def restore_source(self, context, high, native, plan):
        from .operations import _observe, _outcome

        engine = self.engine
        spec = plan.metadata["schema_transition"]
        self.source_head, self.target_head = spec_schema_pair(spec)
        if (
            context.get("schema_effects", {}).get("migration") is not None
            or context.get("schema_effects", {}).get("target-up") is not None
            or native.migration_object() is not None
        ):
            fail("SCHEMA_SOURCE_RESTORE_DDL_NOT_PROVEN_UNISSUED")
        if spec["version"] == 2:
            gateway = native.gateway()
            if (
                context.get("schema_effects", {}).get("gateway-migration") is not None
                or gateway.migration_object() is not None
                or gateway.schema()["head"] != spec["gateway"]["source"]["head"]
            ):
                fail("SCHEMA_SOURCE_RESTORE_DDL_NOT_PROVEN_UNISSUED")
        if native.schema()["head"] != self.source_head:
            fail("SCHEMA_SOURCE_RESTORE_SCHEMA_CHANGED")
        if engine.revision_store is not None:
            current = engine.revision_store.current()
            if current is None or current.revision != plan.base_revision:
                fail("SCHEMA_SOURCE_RESTORE_POINTER_CHANGED")
        engine.adapter = engine.source_adapter_factory(spec["source"])
        source_plan = replace(
            plan,
            version_root=spec["source"]["root"],
            source_commit=spec["source"]["source_commit"],
        )
        baseline = context.get("schema_source_baseline")
        if baseline is None:
            if context.get("schema_effects"):
                fail("SCHEMA_SOURCE_RESTORE_BASELINE_MISSING")
        else:
            self.effect(
                context,
                high,
                "source-restore-writers",
                baseline["writers"],
                lambda: native.restore_source_writers(baseline),
                lambda: native.confirm_source_writers(baseline),
            )
        # Read-only health retries; never restart or recreate an already-issued writer.
        import time

        deadline = time.monotonic() + 40
        while True:
            checked = _outcome(engine.adapter.validate_deployment(source_plan, "after"))
            if checked.status == "PASS":
                break
            if time.monotonic() >= deadline:
                fail("SCHEMA_SOURCE_RESTORE_HEALTH_UNCONFIRMED")
            time.sleep(0.25)
        if baseline is not None:
            # A confirmed restart receipt never substitutes for fresh original CIDs.
            native.confirm_source_writers(baseline)
        observed = engine._with_admission(_observe(engine.adapter.observe()))
        before = context.get("admission_before", observed.admission)
        if observed.inflight is not False or type(before) is not bool:
            fail("SCHEMA_SOURCE_RESTORE_CONTROL_UNKNOWN")
        restore_enable = context.get("schema_effects", {}).get("source-restore-enable")
        if (
            before
            and baseline is not None
            and restore_enable is None
            and observed.admission is True
        ):
            fail("SCHEMA_SOURCE_RESTORE_UNRELATED_ON")
        if before and (observed.admission is not True or restore_enable is not None):
            parent = self.source_restore_parent(context, high, native, plan)
            proof = self.install_control_sink(
                context, native, plan, "enable", parent_journal=parent
            )

            def confirmed():
                receipt = proof()
                o = engine._with_admission(_observe(engine.adapter.observe()))
                if (
                    o.admission is not True
                    or o.db_enabled is not True
                    or o.inflight is not False
                ):
                    fail("SCHEMA_SOURCE_RESTORE_CONTROL_UNKNOWN")
                return receipt

            def issue():
                result = _outcome(engine._control_call("enable", high, parent))
                if result.status != "PASS":
                    fail("SCHEMA_SOURCE_RESTORE_CONTROL_UNKNOWN")
                return confirmed()

            self.effect(
                context,
                high,
                "source-restore-enable",
                {"source": spec["source"], "operation_id": plan.operation_id},
                issue,
                confirmed,
            )
        elif not before and (
            observed.admission is not False or observed.db_enabled is not False
        ):
            fail("SCHEMA_SOURCE_RESTORE_ORIGINAL_OFF_CHANGED")
        receipt = {
            "operation_id": plan.operation_id,
            "plan_sha256": sha256(canonical_bytes(plan.as_dict())),
            "source_head": self.source_head,
            "source_restored": True,
            "ddl_never_issued": True,
            "original_admission": before,
            "target_published": False,
        }
        path = native.directory / "source-restored.json"
        atomic_write(path, canonical_bytes(receipt), mode=0o600)
        context["schema_restore_receipt_sha256"] = sha256(
            read_ordinary(path, private=True)
        )
        context["schema_phase"] = "SOURCE_RESTORED"
        context["phase"] = "SOURCE_RESTORED"
        context["status"] = "ABORTED_SOURCE_RESTORED"
        context["detail"] = "TARGET_NOT_DEPLOYED_SOURCE_RESTORED"
        self.save(context)
        return engine._result(context)

    def forward_enable(self, context, high, native, plan, approval_path):
        """Explicit linked new attempt; the lost original return stays unknown."""
        from .source_material import verify_native_controller_binding, verify_native_enable_capture
        from .operations import _outcome
        engine = self.engine
        original_path = engine._journal_path(plan.operation_id)
        approval_raw = read_ordinary(Path(approval_path), private=True)
        approval = json.loads(approval_raw)
        expected_intent = {"operation_id": plan.operation_id, "target": native.spec["target"]}
        enable = context.get("schema_effects", {}).get("enable", {})
        up = context.get("schema_effects", {}).get("target-up", {})
        if (approval.get("version") != 1 or approval.get("approved_by") != "PM"
                or approval.get("contract") != "C2_ISSUED_ENABLE_FORWARD_ONCE_V1"
                or approval.get("operation_id") != plan.operation_id
                or context.get("schema_phase") != "TARGET_VALIDATED"
                or enable.get("state") not in {"ISSUED", "CONFIRMED"}
                or enable.get("intent") != expected_intent
                or up.get("state") != "CONFIRMED"
                or up.get("intent") != {"target": native.spec["target"], "services": list(plan.services)}
                or context.get("admission_before") is not True
                or approval.get("plan_sha256") != sha256(canonical_bytes(plan.as_dict()))
                or approval.get("enable_intent_sha256") != sha256(canonical_bytes(expected_intent))
                or approval.get("up_intent_sha256") != sha256(canonical_bytes(up["intent"]))
                or approval.get("original_capture_missing") is not True
                or approval.get("data_baseline") != context.get("schema_data_baseline")
                or context.get("schema_effects", {}).get("migration", {}).get("state") != "CONFIRMED"
                or context["schema_effects"]["migration"].get("receipt") != context.get("schema_migration_receipt")
                or context.get("schema_effects", {}).get("backup", {}).get("state") != "CONFIRMED"
                or context["schema_effects"]["backup"].get("receipt") != context.get("schema_backup")
                or context.get("schema_effects", {}).get("stop-writers", {}).get("state") != "CONFIRMED"
                or not valid_data_lifetimes(approval.get("data_baseline", {}))):
            fail("ENABLE_FORWARD_APPROVAL_INVALID")
        import uuid
        attempt_id = approval["attempt_id"]
        if str(uuid.UUID(attempt_id)) != attempt_id:
            fail("ENABLE_FORWARD_APPROVAL_INVALID")
        binding_path = Path(approval["native_controller_binding"])
        if sha256(read_ordinary(binding_path, private=True)) != approval["native_controller_binding_sha256"]:
            fail("ENABLE_FORWARD_BINDING_CHANGED")
        bound = verify_native_controller_binding(binding_path, parent_journal=original_path)
        if (bound["native_invocation_id"] != attempt_id or bound.get("action") != "enable"
                or bound["controller_source"] != approval["controller_source"]):
            fail("ENABLE_FORWARD_BINDING_CHANGED")
        directory = native.directory / "enable-forward" / attempt_id
        intent_path = directory / "intent.json"
        link_path = directory / "linked-success.json"
        claim_path = native.directory / "enable-forward" / "single-attempt.json"
        intent = {"approval_sha256": sha256(approval_raw), "operation_id": plan.operation_id,
                  "attempt_id": attempt_id, "plan_sha256": approval["plan_sha256"],
                  "original_enable_intent": expected_intent,
                  "original_unknown_sha256": approval["original_unknown_journal_sha256"],
                  "original_capture_missing": True, "native_binding_sha256": approval["native_controller_binding_sha256"]}
        capture = original_path.parent / original_path.stem / "native-control-captures" / attempt_id
        execution = None

        def healthy_target():
            validation = _outcome(engine.adapter.validate_deployment(plan, "after"))
            if validation.status != "PASS" or not all(validation.fields.get(key) is True for key in
                    ("source_verified", "images_verified", "schema_verified", "dependencies_verified", "healthy")):
                fail(validation.code or "ENABLE_FORWARD_TARGET_UNVERIFIED")

        def confirm():
            healthy_target()
            consumed = read_private_json(directory / "approval-consumed.json")
            actual_capture = capture / "exec-continuation" / "capture" if execution is not None else capture
            parent_sha256 = execution["parent_sha256"] if execution is not None else approval["original_unknown_journal_sha256"]
            captured_intent = read_private_json(actual_capture / "intent.json")
            outcome = read_private_json(actual_capture / "outcome.json")
            result = read_private_json(Path("/var/lib/remote-ops/native-control-captures") / attempt_id / "native-return.json")
            native_chain = verify_native_enable_capture(bound, binding_path, original_path,
                parent_sha256)
            if (consumed.get("attempt_id") != attempt_id or consumed.get("approval_sha256") != sha256(approval_raw)
                    or captured_intent.get("action") != "enable"
                    or captured_intent.get("parent_journal") != str(original_path)
                    or captured_intent.get("parent_sha256") != parent_sha256
                    or captured_intent.get("actual_script") != str(Path(bound["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh")
                    or captured_intent.get("actual_script_sha256") != bound["native_script_sha256"]
                    or captured_intent.get("native_controller_binding") != str(binding_path)
                    or outcome.get("parent_journal") != str(original_path)
                    or result.get("parent_journal") != str(original_path)
                    or result.get("binding_path") != str(binding_path)
                    or result.get("material_root") != plan.version_root
                    or result.get("source_commit") != plan.source_commit
                    or outcome.get("status") != "PASS" or outcome.get("code") != "ENABLE_CONFIRMED"
                    or outcome.get("exit") != 0 or outcome.get("timeout") is not False
                    or result.get("native_invocation_id") != attempt_id
                    or result.get("action") != "enable" or result.get("result") != "PASS"
                    or result.get("code") != "ENABLE_CONFIRMED"
                    or outcome.get("stdout_sha256") != sha256(read_ordinary(actual_capture / "stdout.private", private=True))
                    or outcome.get("stderr_sha256") != sha256(read_ordinary(actual_capture / "stderr.private", private=True))):
                fail("ENABLE_FORWARD_NATIVE_UNCONFIRMED")
            if execution is not None:
                identity = execution["execution_identity"]
                script = str(Path(bound["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh")
                if (captured_intent.get("exec_continuation") != execution
                        or captured_intent.get("interpreter") != identity["interpreter"]
                        or captured_intent.get("host_runtime") != identity["host_runtime"]
                        or outcome.get("interpreter") != identity["interpreter"]
                        or outcome.get("host_runtime") != identity["host_runtime"]
                        or captured_intent.get("argv") != [identity["interpreter"]["path"], script,
                            "--controller-binding", str(binding_path), "enable", "--reason", "ACTIVATION_BEGIN",
                            "--parent-fd", str(captured_intent.get("parent_fd")), "--parent-journal", str(original_path)]):
                    fail("EXEC_CONTINUATION_SUCCESS_IDENTITY_INVALID")
            observed = engine.adapter.observe()
            if not all(getattr(observed, k, None) is True for k in ("admission", "db_enabled", "env_enabled")) or observed.inflight is not False:
                fail("ENABLE_FORWARD_ON_UNCONFIRMED")
            native.assert_objects(context["schema_data_baseline"])
            native.confirm_target_roles(True)
            link = {**intent, **native_chain, "native_outcome_sha256": sha256(canonical_bytes(outcome)),
                    "native_return_sha256": sha256(canonical_bytes(result)), "original_return_reconstructed": False,
                    "status": "PASS", "code": "ENABLE_CONFIRMED"}
            if execution is not None:
                completion = {**execution, "new_outcome_sha256": sha256(canonical_bytes(outcome)),
                              "native_return_sha256": sha256(canonical_bytes(result)), **native_chain,
                              "old_permission_error_preserved": True, "status": "PASS"}
                completed_path = capture / "exec-continuation" / "completed-link.json"
                if completed_path.exists():
                    if read_private_json(completed_path) != completion:
                        fail("EXEC_CONTINUATION_COMPLETION_CHANGED")
                else:
                    atomic_write(completed_path, canonical_bytes(completion), replace=False)
                link["exec_continuation"] = {"path": str(completed_path), "sha256": sha256(canonical_bytes(completion)),
                                              "executor_source": execution["executor"]["controller_source"],
                                              "native_source": bound["controller_source"]}
            if link_path.exists():
                if read_private_json(link_path) != link:
                    fail("ENABLE_FORWARD_LINK_CHANGED")
            else:
                atomic_write(link_path, canonical_bytes(link), replace=False)
            return link

        if claim_path.exists():
            if read_private_json(claim_path) != intent:
                fail("ENABLE_FORWARD_ANOTHER_ATTEMPT_FORBIDDEN")
            if read_private_json(intent_path) != intent:
                fail("ENABLE_FORWARD_INTENT_CHANGED")
            extra_approval = getattr(engine, "enable_exec_continuation", None)
            if extra_approval is not None:
                execution = self.exec_denied_continuation(context, high, native, plan, extra_approval, approval_path,
                    bound, binding_path, directory, capture, healthy_target)
            # A durable attempt is confirm-only even when its native call returned nothing.
            linked = confirm()
        else:
            if getattr(engine, "enable_exec_continuation", None) is not None:
                fail("EXEC_CONTINUATION_ORIGINAL_CLAIM_REQUIRED")
            snapshot = read_ordinary(Path(approval["original_unknown_journal"]), private=True)
            old = json.loads(snapshot)
            if (sha256(snapshot) != approval["original_unknown_journal_sha256"]
                    or old.get("status") != "UNKNOWN" or old.get("schema_phase") != "TARGET_VALIDATED"
                    or old.get("detail") != "SCHEMA_CONTROL_NATIVE_RECEIPT_INVALID"
                    or old["plan"] != plan.as_dict()
                    or old.get("schema_effects", {}).get("enable", {}).get("state") != "ISSUED"
                    or read_ordinary(original_path, private=True) != snapshot):
                fail("ENABLE_FORWARD_ORIGINAL_UNKNOWN_CHANGED")
            # Fresh original backup/native H25, prior preservation and target proof.
            if native.read_backup() != context["schema_backup"]:
                fail("ENABLE_FORWARD_BACKUP_CHANGED")
            fresh = native.confirm_migration()
            if {k:v for k,v in fresh.items() if k != "confirmed_at_ns"} != {k:v for k,v in context["schema_migration_receipt"].items() if k != "confirmed_at_ns"}:
                fail("ENABLE_FORWARD_MIGRATION_CHANGED")
            with high.control(engine.control_lock_path):
                healthy_target()
                facts = native.forward_enable_no_commit(approval)
                high.assert_valid()
                claim_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                atomic_write(claim_path, canonical_bytes(intent), replace=False)
                directory.mkdir(mode=0o700, parents=True, exist_ok=False)
                atomic_write(directory / "original-unknown.json", snapshot, replace=False)
                atomic_write(directory / "approval-consumed.json", canonical_bytes({"approval_sha256": sha256(approval_raw), "attempt_id": attempt_id, "facts": facts}), replace=False)
                atomic_write(intent_path, canonical_bytes(intent), replace=False)
            adapter = engine.adapter
            adapter.native_controller_binding = binding_path
            adapter.native_capture_id = attempt_id
            # The schema success sink is deliberately bypassed only here: durable
            # raw outcome + native return are consumed by this explicit linked proof.
            adapter.control_receipt_sink = None
            result = engine._control_call("enable", high, original_path)
            if getattr(result, "status", None) != "PASS":
                fail("ENABLE_FORWARD_NATIVE_UNCONFIRMED")
            linked = confirm()
        context["schema_enable_forward_link"] = linked
        enable.update(state="CONFIRMED", receipt={"linked_forward_proof": str(link_path),
                      "linked_forward_sha256": sha256(canonical_bytes(linked)), "original_capture_missing": True})
        self.save(context)
        return linked

    def run(self, context, high, *, restore_source=False):
        from .operations import OperationPlan, _outcome, _observe

        engine = self.engine
        plan = OperationPlan.from_value(context["plan"])
        spec = plan.metadata["schema_transition"]
        self.source_head, self.target_head = spec_schema_pair(spec)
        paired = spec.get("version") == 2
        retained = spec.get("mode") == "retained_rollback"
        app_upgrade = spec.get("mode") == "app_upgrade"
        replacement = spec.get("guacd_replacement")
        if context.get("status") == "ABORTED_SOURCE_RESTORED":
            return engine._result(context)
        if (
            context.get("status") == "COMPLETE"
            and context.get("schema_phase") == "COMMITTED"
        ):
            return engine._result(context)
        if (
            plan.kind != "deploy"
            or spec.get("version") not in {1, 2}
            or (plan.metadata.get("profile") == "retained-rollback") != retained
            or spec["source"]["head"] != self.source_head
            or spec["target"]["head"] != self.target_head
        ):
            fail("SCHEMA_TRANSITION_INVALID")
        allowed_data = {"guacd"} if replacement is not None and (retained or app_upgrade) else set()
        if (set(plan.services) & set(DATA)) - allowed_data or (
            replacement is not None and ("guacd" not in plan.services or not (retained or app_upgrade))
        ):
            fail("SCHEMA_DATA_RECREATE_FORBIDDEN")
        if replacement is not None and set(plan.services) != _GUACD_REPLACEMENT_SERVICES:
            fail("SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED")
        require_schema_source_commit(self.source_head, self.target_head, spec["source"]["source_commit"])
        if (
            spec["target"]["root"] != plan.version_root
            or spec["target"]["source_commit"] != plan.source_commit
            or spec["source"]["root"] != plan.metadata.get("previous_version_root")
            or spec["source"]["source_commit"]
            != plan.metadata.get("previous_source_commit")
            or spec["migration_container"]
            != "remoteops-c2-migrate-" + plan.operation_id
        ):
            fail("SCHEMA_TRANSITION_IDENTITY_INVALID")
        if paired and spec["gateway"]["migration_container"] != (
            "remoteops-fe010-gateway-migrate-" + plan.operation_id
        ):
            fail("SCHEMA_TRANSITION_IDENTITY_INVALID")
        native = self.native_factory(
            plan, engine.journal_dir / plan.operation_id / "schema-transition"
        )
        phase = context.get("schema_phase", "PREPARED")
        try:
            high.assert_valid()
            engine._assert_operation_lock()
            if hasattr(native, 'bind_stop_lock'):
                native.bind_stop_lock(high)
            if native.identity(native.service("app-mysql")) != spec["database"]:
                fail("SCHEMA_DATABASE_IDENTITY_CHANGED")
            if paired and (
                native.identity(native.service("gateway-db")) != spec["gateway"]["database"]
                or spec["gateway"]["database"]["id"] == spec["database"]["id"]
            ):
                fail("SCHEMA_DATABASE_IDENTITY_CHANGED")
            # Immutable input files remain fenced at every continuation.
            access_values = {}
            for axis in ("source", "target"):
                root = Path(spec[axis]["root"])
                for key, name in [
                    ("h_sha256", "scripts/fe012-21-contract-preflight.sh"),
                    ("env_sha256", ".env"),
                    ("compose_sha256", "docker-compose.yml"),
                ]:
                    raw = read_ordinary(
                        root / name,
                        private=name.startswith(".") or name == "docker-compose.yml",
                    )
                    if paired and name == ".env" and (axis == "target" or retained or app_upgrade):
                        if parse_env(raw.decode()).get("REMOTE_OPS_COLLABORATION_ENABLED", "false") != "false":
                            fail("SCHEMA_FE010_MUST_BE_DISABLED")
                    if name == ".env" and {BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}.intersection(
                        (self.source_head, self.target_head)
                    ):
                        access_values[axis] = parse_env(raw.decode())
                    if sha256(raw) != spec[axis][key]:
                        values = parse_env(raw.decode()) if name == ".env" else {}
                        values.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", None)
                        issued = context.get("schema_effects", {}).get(
                            "disable" if axis == "source" else "enable"
                        )
                        if (
                            name != ".env"
                            or not issued
                            or sha256(canonical_bytes(values))
                            != spec[axis]["semantic_env_sha256"]
                        ):
                            fail("SCHEMA_TRANSITION_SOURCE_DRIFT")
            if access_values:
                activates_hospital_access = require_hospital_access_transition(
                    self.source_head, self.target_head, access_values["source"], access_values["target"],
                )
                activation = spec.get("hospital_access_activation")
                if activates_hospital_access:
                    if (not retained or not isinstance(activation, dict)
                            or set(activation) != {"snapshot_sha256", "operator_count", "hospital_count"}
                            or not re.fullmatch("[0-9a-f]{64}", str(activation["snapshot_sha256"]))
                            or any(type(activation[key]) is not int or activation[key] < 0
                                   for key in ("operator_count", "hospital_count"))):
                        fail("SCHEMA_HOSPITAL_ACCESS_BASELINE_INVALID")
                elif "hospital_access_activation" in spec:
                    fail("SCHEMA_HOSPITAL_ACCESS_BASELINE_INVALID")
            context["status"] = "IN_PROGRESS"
            if restore_source:
                return self.restore_source(context, high, native, plan)
            if phase == "PREPARED":
                if self.source_head in {BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041}:
                    native.assert_hospital_access_source()
                if access_values and access_values["target"].get(HOSPITAL_ACCESS_KEY) == "true":
                    native.assert_hospital_access_target()
                if engine.source_adapter_factory is None:
                    fail("SCHEMA_SOURCE_ADAPTER_MISSING")
                engine.adapter = engine.source_adapter_factory(spec["source"])
                source_plan = replace(
                    plan,
                    version_root=spec["source"]["root"],
                    source_commit=spec["source"]["source_commit"],
                )
                result = _outcome(
                    engine.adapter.validate_deployment(source_plan, "before")
                )
                if result.status != "PASS" or native.schema()["head"] != self.source_head:
                    fail("SCHEMA_SOURCE_VALIDATION_FAILED")
                if paired and native.gateway().schema()["head"] != spec["gateway"]["source"]["head"]:
                    fail("SCHEMA_SOURCE_VALIDATION_FAILED")
                # Target validation before DDL is material-only, never target SERVICE.
                target, contracts = material_schema(Path(plan.version_root))
                if target.layout.source_commit != plan.source_commit or contracts[
                    "backend"
                ]["heads"] != [self.target_head]:
                    fail("SCHEMA_TARGET_MATERIAL_CHANGED")
                if paired and (
                    contracts["gateway"]["heads"] != [spec["gateway"]["target"]["head"]]
                ):
                    fail("SCHEMA_TARGET_MATERIAL_CHANGED")
                if paired and not retained and (
                    _migration_graph(contracts["backend"], self.source_head, self.target_head)
                    != spec["target"]["graph_sha256"]
                    or _gateway_migration_graph(
                        contracts["gateway"], spec["gateway"]["source"]["head"],
                        spec["gateway"]["target"]["head"],
                    ) != spec["gateway"]["target"]["graph_sha256"]
                ):
                    fail("SCHEMA_TARGET_MATERIAL_CHANGED")
                if replacement is not None:
                    source_root = Path(spec["source"]["root"])
                    target_root = Path(spec["target"]["root"])
                    source_material = verify_release(
                        source_root, expected_source=spec["source"]["source_commit"]
                    )
                    target_env = parse_env(read_ordinary(target_root / ".env", private=True).decode())
                    if _guacd_replacement(
                        plan, native, source_material, target, source_root, target_root, target_env
                    ) != replacement:
                        fail("SCHEMA_GUACD_REPLACEMENT_UNBOUND")
                observed = engine._with_admission(_observe(engine.adapter.observe()))
                if observed.admission is None or observed.inflight is not False:
                    fail("SCHEMA_SOURCE_CONTROL_UNKNOWN")
                context["admission_before"] = observed.admission
                self.save(context, "SOURCE_VALIDATED")
                phase = "SOURCE_VALIDATED"
            if phase == "SOURCE_VALIDATED":
                engine.adapter = engine.source_adapter_factory(spec["source"])
                disable_proof = self.install_control_sink(
                    context, native, plan, "disable"
                )

                def disabled():
                    o = engine._with_admission(_observe(engine.adapter.observe()))
                    if (
                        o.db_enabled is not False
                        or o.admission is not False
                        or o.inflight is not False
                        or o.worker_state not in {"STOPPED", "NONE"}
                    ):
                        fail("SCHEMA_SOURCE_DRAIN_UNCONFIRMED")
                    return {"disabled": True, "native_receipt": disable_proof()}

                def disable():
                    result = _outcome(
                        engine._control_call(
                            "disable", high, engine._journal_path(plan.operation_id)
                        )
                    )
                    if result.status != "PASS":
                        fail("SCHEMA_SOURCE_DRAIN_UNCONFIRMED")
                    receipt = disabled()
                    receipt["native_code"] = result.code
                    return receipt

                self.effect(
                    context,
                    high,
                    "disable",
                    {"source": spec["source"]},
                    disable,
                    disabled,
                )
                baseline = context.get("schema_source_baseline")
                if baseline is None:
                    baseline = native.snapshot()
                    context["schema_source_baseline"] = baseline
                    self.save(context)
                self.effect(
                    context,
                    high,
                    "stop-writers",
                    baseline["writers"],
                    lambda: native.stop_writers(baseline, parent_lock=high),
                    lambda: native.confirm_stopped(baseline),
                )
                native.confirm_stopped(baseline)
                context["schema_data_baseline"] = native.snapshot()
                self.save(context, "WRITERS_DRAINED")
                phase = "WRITERS_DRAINED"
            if phase == "WRITERS_DRAINED":
                if retained:
                    context["schema_retained_receipt"] = self.confirm_retained_databases(context, native, plan)
                    phase = "DATABASES_CONFIRMED"
                else:
                    self.backup_databases(context, high, native, plan)
                    phase = "BACKUP_CONFIRMED"
                self.save(context, phase)
            if phase == "BACKUP_CONFIRMED":
                if retained:
                    fail("SCHEMA_RETAINED_ROLLBACK_PHASE_INVALID")
                self.migrate_databases(context, high, native, plan)
                phase = "DATABASES_CONFIRMED" if paired else "MIGRATION_CONFIRMED"
                self.save(context, phase)
            if phase in {"MIGRATION_CONFIRMED", "DATABASES_CONFIRMED"}:
                previous_up = context.get("schema_effects", {}).get("target-up")
                if previous_up is None:
                    if retained:
                        if self.confirm_retained_databases(context, native, plan) != context.get("schema_retained_receipt"):
                            fail("SCHEMA_RETAINED_ROLLBACK_PRIOR_PROOF_INVALID")
                    else:
                        native.confirm_migration()
                        if app_upgrade:
                            if context.get("schema_gateway_retained") != self.retained_gateway_proof(context, native, plan):
                                fail("SCHEMA_TARGET_UP_GATEWAY_PROOF_CHANGED")
                        elif paired:
                            native.gateway().confirm_migration()
                        native.confirm_stopped(context["schema_source_baseline"])
                        native.assert_data(context["schema_data_baseline"])
                    engine._bind_target(context)
                    result = _outcome(engine.adapter.validate_deployment(plan, "before"))
                    if result.status != "PASS":
                        fail("SCHEMA_TARGET_VALIDATION_FAILED")
                else:
                    self.issued_target_basis(context, native, plan)
                    engine._bind_target(context)

                def confirmed_up():
                    result = _outcome(engine.adapter.validate_deployment(plan, "after"))
                    if result.status != "PASS":
                        fail("SCHEMA_TARGET_UP_UNCONFIRMED")
                    native.confirm_target_roles(context["admission_before"])
                    receipt = dict(result.fields)
                    if replacement is not None:
                        native.assert_objects(
                            context["schema_data_baseline"], guacd_replacement=replacement
                        )
                        receipt["guacd_replacement_sha256"] = sha256(canonical_bytes(replacement))
                    return receipt

                def up():
                    services = engine._services_for_state(
                        tuple(x for x in plan.services if x not in {"app-migrate", "gateway-migrate"}),
                        context["admission_before"],
                    )
                    with high.control(engine.control_lock_path):
                        result = engine._service_up(context, plan, services)
                    if result.status != "PASS":
                        fail("SCHEMA_TARGET_UP_UNCONFIRMED")
                    return confirmed_up()

                if previous_up is not None and previous_up.get("state") == "CONFIRMED":
                    # effect() deliberately reuses a confirmed receipt; this
                    # recovery boundary also needs a fresh actual target view.
                    confirmed_up()
                context["activation_receipt"] = self.effect(
                    context,
                    high,
                    "target-up",
                    _target_up_intent(plan, spec),
                    up,
                    confirmed_up,
                )
                context["detail"] = ""
                if not context["admission_before"]:
                    self.effect(
                        context,
                        high,
                        "off-worker",
                        {"target": spec["target"]},
                        native.stage_off_worker,
                        native.confirm_off_worker,
                    )
                self.save(context, "TARGET_VALIDATED")
                phase = "TARGET_VALIDATED"
            if phase == "TARGET_VALIDATED":
                engine._bind_target(context)
                if context["admission_before"]:
                    enable_proof = self.install_control_sink(
                        context, native, plan, "enable"
                    )

                    def confirm_enabled():
                        # The adapter receipt sink binds the actual native success.
                        o = engine._with_admission(_observe(engine.adapter.observe()))
                        if (
                            o.admission is not True
                            or o.db_enabled is not True
                            or o.env_enabled is not True
                            or o.inflight is not False
                            or o.worker_state not in {"RUNNING", "ENABLED"}
                        ):
                            fail("SCHEMA_TARGET_ENABLE_UNCONFIRMED")
                        return enable_proof()

                    def enable():
                        result = _outcome(
                            engine._control_call(
                                "enable", high, engine._journal_path(plan.operation_id)
                            )
                        )
                        if result.status != "PASS":
                            fail("SCHEMA_TARGET_ENABLE_UNCONFIRMED")
                        return confirm_enabled()

                    forward_approval = getattr(engine, "enable_forward_approval", None)
                    if forward_approval is not None:
                        self.forward_enable(context, high, native, plan, forward_approval)
                    else:
                        self.effect(
                            context,
                            high,
                            "enable",
                            {"operation_id": plan.operation_id, "target": spec["target"]},
                            enable,
                            confirm_enabled,
                        )
                else:
                    o = engine._with_admission(_observe(engine.adapter.observe()))
                    if (
                        o.admission is not False
                        or o.db_enabled is not False
                        or o.inflight is not False
                    ):
                        fail("SCHEMA_ORIGINAL_OFF_CHANGED")
                self.save(context, "CONTROL_RESTORED")
                phase = "CONTROL_RESTORED"
            if phase == "CONTROL_RESTORED":
                engine._bind_target(context)
                if replacement is None:
                    native.assert_objects(context["schema_data_baseline"])
                else:
                    native.assert_objects(
                        context["schema_data_baseline"], guacd_replacement=replacement
                    )
                context["external_effects_confirmed"] = True
                self.save(context)
                if not engine._complete_effects(context, plan):
                    return engine._result(context)
                engine._publish_active(context, allow_retry=True)
                if context.get("status") == "UNKNOWN":
                    return engine._result(context)
                engine._publish_revision(context, allow_retry=True)
                if context.get("status") == "COMPLETE":
                    context["schema_phase"] = "COMMITTED"
                    engine._write_journal(context)
            return engine._result(context)
        except (ReleaseError, OSError, ValueError, KeyError, TypeError) as exc:
            engine._unknown(
                context,
                exc.code
                if isinstance(exc, ReleaseError)
                else "SCHEMA_TRANSITION_UNVERIFIED",
            )
            return engine._result(context)
        finally:
            if hasattr(native, 'close_stop_recorder'):
                native.close_stop_recorder()
