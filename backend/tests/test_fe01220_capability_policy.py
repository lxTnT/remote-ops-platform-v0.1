"""Pure capability-policy checks; no container, Nginx or database is contacted."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fixtures.fe01220_isolated import guard


def proof(profile="B", policy=False):
    cid = "a" * 64
    target = {
        "container_id": "b" * 64,
        "image_id": "sha256:" + "c" * 64,
        "image_digest": "sha256:" + "c" * 64,
        "server_uuid": "11111111-2222-4333-8444-555555555556",
        "network_id": "d" * 64,
        "alias": "fe01220-mysql",
        "port": 3306,
        "run_id": "11111111-2222-4333-8444-555555555555",
        "schemas": sorted(
            "fe01220_test_r1_" + role + "_case"
            for role in (
                "m1",
                "m2",
                "m3a",
                "m3b",
                "m3c",
                "m3d",
                "m3e",
                "backend_preflight",
                "gateway_preflight",
            )
        ),
    }
    value = {
        "schema": guard.PROOF_SCHEMA,
        "profile": profile,
        "run_id": target["run_id"],
        "container_id": cid,
        "hostname": cid[:12],
        "image_id": "sha256:" + "e" * 64,
        "image_digest": "sha256:" + "e" * 64,
        "source_commit": guard.FROZEN_SOURCE_SHA,
        "source_hashes": {"source.py": "f" * 64},
        "source_hash_manifest_sha256": "f" * 64,
        "fixture_hashes": {path: "f" * 64 for path in guard.FIXTURE_HASH_PATHS},
        "observed_at_utc": "2026-09-30T00:00:00Z",
        "network_mode": "isolated" if profile == "B" else "none",
        "networks": [{"id": "d" * 64, "internal": True}] if profile == "B" else [],
        "published_ports": [],
        "mysql_refused_endpoint": {"host": "fe01220-refused", "port": 3306}
        if profile == "B"
        else None,
        "mysql_target": target if profile == "B" else None,
        "pid_mode": "private",
        "init_enabled": True,
        "privileged": False,
        "cap_add": [],
        "cap_drop": ["ALL"],
        "host_inspect_verified": True,
        "mounts": [
            {"source": "/tmp/source", "target": "/source", "read_only": True},
            {"source": "/tmp/proof", "target": "/proof", "read_only": True},
            {"source": "/tmp/evidence", "target": "/evidence", "read_only": False},
        ],
    }
    if policy:
        value.update(
            capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE,
            cap_add=["CHOWN", "DAC_OVERRIDE"],
            process_capabilities={
                role: {"CapEff": "0000000000000003", "CapBnd": "0000000000000003", "NoNewPrivs": 1}
                for role in ("pid1", "probe")
            },
        )
    return value


def test_explicit_policy_binds_environment_inspect_and_processes():
    policy = guard.capability_profile_from_environment(
        {"FE01220_R1_CAPABILITY_PROFILE": guard.ENTRYPOINT_FILESYSTEM_PROFILE}, "B"
    )
    guard.validate_proof_document(proof(policy=True), "B", capability_profile=policy)
    reordered = proof(policy=True)
    reordered["cap_add"].reverse()
    guard.validate_proof_document(reordered, "B", capability_profile=policy)


@pytest.mark.parametrize("profile", ["A", "B"])
def test_absent_environment_preserves_legacy_proof(profile):
    assert guard.capability_profile_from_environment({}, profile) is None
    guard.validate_proof_document(proof(profile), profile)
    invalid = proof(profile)
    invalid["cap_add"] = ["CHOWN"]
    with pytest.raises(guard.IsolationGuardError):
        guard.validate_proof_document(invalid, profile)


@pytest.mark.parametrize("value", ["", "unknown", "entrypoint-filesystem-v2", None])
def test_unknown_environment_policy_is_rejected(value):
    with pytest.raises(guard.IsolationGuardError, match="CAPABILITY_PROFILE_INVALID"):
        guard.capability_profile_from_environment({"FE01220_R1_CAPABILITY_PROFILE": value}, "B")


def test_new_policy_cannot_be_selected_for_a_or_inferred_from_proof():
    with pytest.raises(guard.IsolationGuardError, match="CAPABILITY_PROFILE_INVALID"):
        guard.capability_profile_from_environment(
            {"FE01220_R1_CAPABILITY_PROFILE": guard.ENTRYPOINT_FILESYSTEM_PROFILE}, "A"
        )
    with pytest.raises(guard.IsolationGuardError):
        guard.validate_proof_document(
            proof("A", policy=True), "A", capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE
        )
    with pytest.raises(guard.IsolationGuardError):
        guard.validate_proof_document(proof(policy=True), "B")


@pytest.mark.parametrize(
    "added",
    [
        [],
        ["CHOWN"],
        ["DAC_OVERRIDE"],
        ["CHOWN", "DAC_OVERRIDE", "SYS_ADMIN"],
        ["CHOWN", "CHOWN"],
        ["ALL"],
        ["CHOWN", "UNKNOWN"],
        ["CHOWN", None],
        None,
    ],
)
def test_added_capabilities_are_exact_and_not_duplicated(added):
    value = proof(policy=True)
    value["cap_add"] = added
    with pytest.raises(guard.IsolationGuardError, match="CAPABILITY_PROOF_INVALID"):
        guard.validate_proof_document(
            value, "B", capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE
        )


@pytest.mark.parametrize("dropped", [[], ["ALL", "ALL"], ["ALL", "NET_ADMIN"], None])
def test_new_policy_drop_is_exact_all(dropped):
    value = proof(policy=True)
    value["cap_drop"] = dropped
    with pytest.raises(guard.IsolationGuardError, match="CAPABILITY_PROOF_INVALID"):
        guard.validate_proof_document(
            value, "B", capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE
        )


@pytest.mark.parametrize("role", ["pid1", "probe"])
@pytest.mark.parametrize(
    "key,bad",
    [
        ("CapEff", "0000000000000001"),
        ("CapBnd", "0000000000000002"),
        ("CapEff", "0000000000200003"),
        ("CapBnd", "bad"),
        ("CapEff", 3),
        ("NoNewPrivs", 0),
        ("NoNewPrivs", True),
    ],
)
def test_configured_caps_do_not_replace_actual_process_facts(role, key, bad):
    value = proof(policy=True)
    value["process_capabilities"][role][key] = bad
    with pytest.raises(guard.IsolationGuardError, match="CAPABILITY_PROCESS_INVALID"):
        guard.validate_proof_document(
            value, "B", capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE
        )


def test_missing_or_mismatched_policy_and_process_records_fail():
    for key in ("capability_profile", "process_capabilities"):
        value = proof(policy=True)
        del value[key]
        with pytest.raises(guard.IsolationGuardError):
            guard.validate_proof_document(
                value, "B", capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE
            )
    value = proof(policy=True)
    value["capability_profile"] = "other"
    with pytest.raises(guard.IsolationGuardError):
        guard.validate_proof_document(
            value, "B", capability_profile=guard.ENTRYPOINT_FILESYSTEM_PROFILE
        )


def test_load_passes_explicit_selection_to_the_read_only_proof(tmp_path, monkeypatch):
    import json

    value = proof(policy=True)
    stored = tmp_path / "inspect.json"
    stored.write_text(json.dumps(value), encoding="utf-8")
    real_path = guard.Path
    source, evidence = tmp_path / "source", tmp_path / "evidence"
    path_map = {guard.PROOF_PATH: stored, guard.SOURCE_PATH: source, guard.EVIDENCE_PATH: evidence}
    monkeypatch.setattr(guard, "Path", lambda p: path_map.get(str(p), real_path(p)))
    monkeypatch.setattr(
        guard,
        "os",
        SimpleNamespace(
            name="posix",
            lstat=lambda p: SimpleNamespace(st_mode=0o100444, st_nlink=1, st_uid=0),
            stat=lambda p: SimpleNamespace(st_mode=0o40755),
            access=lambda p, mode: p == evidence,
            W_OK=2,
        ),
    )
    environ = {
        "FE01220_R1_OPT_IN": "1",
        "FE01220_R1_PROFILE": "B",
        "FE01220_R1_SOURCE_ROOT": guard.SOURCE_PATH,
        "FE01220_R1_EVIDENCE_DIR": guard.EVIDENCE_PATH,
        "FE01220_R1_ISOLATION_PROOF": guard.PROOF_PATH,
        "FE01220_R1_CAPABILITY_PROFILE": guard.ENTRYPOINT_FILESYSTEM_PROFILE,
    }
    context = guard.load_authorized_profile(
        "B", environ=environ, platform="linux", effective_uid=0, hostname=value["hostname"]
    )
    assert context.proof == value
    legacy_env = deepcopy(environ)
    del legacy_env["FE01220_R1_CAPABILITY_PROFILE"]
    with pytest.raises(guard.IsolationGuardError):
        guard.load_authorized_profile(
            "B", environ=legacy_env, platform="linux", effective_uid=0, hostname=value["hostname"]
        )
