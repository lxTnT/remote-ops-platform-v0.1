"""An existing config effect can complete with a freshly verified C2 identity."""

import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release import application, c2_config, c2_producer
from runtime_release.c2_shared import source
from runtime_release.core import ReleaseError, canonical_bytes, read_ordinary, sha256
from runtime_release.operations import ActionOutcome, OperationEngine, OperationPlan


def _write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = canonical_bytes(value)
    path.write_bytes(raw)
    path.chmod(0o600)
    return sha256(raw)


@pytest.fixture
def continuation(tmp_path, monkeypatch):
    def read_test_file(path, **kwargs):
        kwargs["expected_uid"] = os.geteuid() if os.name == "posix" else None
        return read_ordinary(path, **kwargs)

    monkeypatch.setattr(application, "_trusted_file", lambda path, **kwargs: path)
    monkeypatch.setattr(application, "read_ordinary", read_test_file)
    monkeypatch.setattr(c2_config, "read_ordinary", read_test_file)
    monkeypatch.setattr(c2_config, "provider_binding", lambda *args, **kwargs: "bound-provider")
    app = object.__new__(application.RuntimeApplication)
    app.environment = "fixture"
    app.registry_root = tmp_path
    plan = OperationPlan(
        "11111111-1111-4111-8111-111111111111", "config", "fixture", "test-project", "cfg-new",
        version_root=str(tmp_path), source_commit="a" * 40, services=("api", "guacamole"),
        base_revision="cfg-old",
    )
    journal = {
        "plan": plan.as_dict(), "operation_id": plan.operation_id, "kind": "config",
        "environment": plan.environment, "external_effects_confirmed": True,
        "status": "FINALIZATION_PENDING", "phase": "FINALIZATION_PENDING",
    }
    app.engine = SimpleNamespace(
        _journal_path=lambda op: tmp_path / "journal" / f"{op}.json",
        _read_journal=lambda path: journal,
        metadata_resume_candidate=OperationEngine.metadata_resume_candidate,
    )
    physical = {"api": {"id": "f" * 64, "image_id": "sha256:" + "2" * 64}}
    monkeypatch.setattr(c2_producer, "DockerSourceReader", lambda *args: SimpleNamespace(
        service=lambda role: {"Id": physical[role]["id"], "Image": physical[role]["image_id"]},
    ))
    observed = []

    def verify_live(proof, values, **kwargs):
        observed.append(proof["guacamole_identity"]["id"])
        if proof["guacamole_identity"]["id"] != "d" * 64:
            raise ReleaseError("REGISTRATION_SOURCE_CHANGED")

    monkeypatch.setattr(c2_producer, "verify_live_proof", verify_live)
    projection = {
        "version": 1, "state": "ACTIVE", "declarations": [{
            "provider": "primary", "proxmox_node": "fixture-node", "proxmox_vm_id": 17,
            "connection_id": "fixture", "certificate_policy": "STRICT",
        }],
    }
    producer = {
        "producer": "C2_HOST_CONTROLLED_V1", "state": "ACTIVE", "environment": plan.environment,
        "version_root": plan.version_root, "source_commit": plan.source_commit,
        "project": plan.project, "catalog_sha256": "5" * 64, "database_identity": "bound-db",
        "provider_binding": "bound-provider", "exact_union_verified": True,
        "policy_verified": True, "loaded_catalog_verified": True,
    }

    def produce(index, *, mutate=None):
        old = index == 0
        root = tmp_path / f"producer-{index}"
        current = {**projection, "source_version_marker": str(UUID(int=index + 1))}
        proof = {
            **producer,
            "api_identity": {**physical["api"], "id": ("e" if old else "f") * 64},
            "guacamole_identity": {
                "id": ("c" if old else "d") * 64,
                "image_id": "sha256:" + "1" * 64, "project": plan.project,
                "started_at": f"2026-11-2{index}T10:00:00Z",
            },
        }
        if mutate is not None:
            mutate(current, proof)
        raw = source.canonical(current)
        proof["projection_sha256"] = sha256(raw)
        proof_path = root / "producer-proof.json"
        proof_sha = _write_private(proof_path, proof)
        values = {
            c2_config.JSON_KEY: raw.decode(), c2_config.ENABLED_KEY: "true",
            c2_config.PROOF_KEY: str(proof_path), c2_config.PROOF_SHA_KEY: proof_sha,
        }
        values_path = root / "config-values.json"
        values_sha = _write_private(values_path, values)
        return values, values_path, values_sha

    previous, _, _ = produce(0)
    revision = SimpleNamespace(values=previous, pve_host_mapping=None)
    witness = tmp_path / "journal" / plan.operation_id / "registration-proof-continuation.json"

    def prepare(*, change_proof=None, witness_override=None):
        _, path, digest = produce(1, mutate=change_proof)
        _write_private(witness, {
            "contract": "C2_CONFIG_FINALIZATION_PROOF_V1", "operation_id": plan.operation_id,
            "plan_sha256": sha256(canonical_bytes(plan.as_dict())), "target_revision": plan.target_revision,
            "source_commit": plan.source_commit, "old_proof_sha256": previous[c2_config.PROOF_SHA_KEY],
            "new_values_path": str(path), "new_values_sha256": digest, **(witness_override or {}),
        })

    return app, plan, revision, journal, physical, observed, prepare


def test_only_metadata_tail_reads_the_new_verified_receipt(continuation, tmp_path):
    app, plan, revision, _, _, observed, prepare = continuation
    old_proof = Path(revision.values[c2_config.PROOF_KEY]).read_bytes()
    prepare()
    app._validate_completion_registration(plan, revision, tmp_path)
    assert observed == ["c" * 64, "d" * 64]
    assert Path(revision.values[c2_config.PROOF_KEY]).read_bytes() == old_proof
    with pytest.raises(ReleaseError, match="REGISTRATION_SOURCE_CHANGED"):
        app._validate_completion_registration(replace(plan, kind="deploy"), revision, tmp_path)


def test_config_stage_reads_staged_proof_from_selected_runtime(continuation, tmp_path, monkeypatch):
    app, plan, revision, _, _, _, _ = continuation
    app.version_root = tmp_path
    revision.source = SimpleNamespace(source_commit=plan.source_commit)
    app.store = SimpleNamespace(read_revision=lambda revision_id: revision)
    plan = replace(plan, metadata={"config_plan": {"target_revision": plan.target_revision}})
    projection = source.strict_json(revision.values[c2_config.JSON_KEY])
    projection["state"] = "STAGED"
    raw = source.canonical(projection)
    proof_path = Path(revision.values[c2_config.PROOF_KEY])
    proof = source.strict_json(proof_path.read_bytes())
    proof.update(state="STAGED", projection_sha256=sha256(raw),
                 runtime_root=str(tmp_path / "retained-source"),
                 loaded_catalog_verified=False, guacamole_identity=None)
    revision.values.update({
        c2_config.JSON_KEY: raw.decode(), c2_config.ENABLED_KEY: "false",
        c2_config.PROOF_SHA_KEY: _write_private(proof_path, proof),
    })

    def read_live(observed, values, *, runtime_root, **kwargs):
        assert observed["runtime_root"] != str(runtime_root)
        assert runtime_root == tmp_path

    class ReachedRenderer(Exception):
        pass

    def ready():
        raise ReachedRenderer

    monkeypatch.setattr(c2_producer, "verify_live_proof", read_live)
    monkeypatch.setattr(app, "_ensure_renderer", ready)
    with pytest.raises(ReachedRenderer):
        app._publish_config_files(plan, "stage")


def test_existing_effect_receipt_requires_exact_continuation_bytes(continuation, tmp_path, monkeypatch):
    app, plan, revision, _, _, _, prepare = continuation
    prepare()
    operation_dir = tmp_path / "journal" / plan.operation_id
    witness = operation_dir / "registration-proof-continuation.json"
    matched = app._validate_completion_registration(plan, revision, tmp_path)
    assert matched["witness_sha256"] == sha256(witness.read_bytes())
    assert len(matched["new_proof_sha256"]) == 64
    app.store = SimpleNamespace(read_revision=lambda revision_id: revision)
    app.engine.completion_selection_evidence = lambda plan: ActionOutcome("PASS", "FIXTURE")
    app.engine.service_receipt_evidence = lambda operation_id: True
    monkeypatch.setattr(app, "_validate_target_layout", lambda revision, root: None)
    monkeypatch.setattr(c2_producer, "verify_api_projection", lambda *args: None)
    env, compose = (tmp_path / filename for filename in (".env", "docker-compose.yml"))
    env_sha = _write_private(env, {})
    compose_sha = _write_private(compose, {})
    _write_private(operation_dir / "effects.json", {
        "operation_id": plan.operation_id, "source_commit": plan.source_commit,
        "target_revision": plan.target_revision, "version_root": plan.version_root,
        "env_sha256": env_sha, "compose_sha256": compose_sha, "status": "EFFECTS_CONFIRMED",
        "env_identity": app._effect_identity(env), "compose_identity": app._effect_identity(compose),
        "control_observation": None, "registration_proof_continuation": matched,
    })
    witness.write_bytes(witness.read_bytes() + b"\n")
    result = app._verify_completion(plan)
    assert (result.status, result.code) == ("UNKNOWN", "EFFECT_RECEIPT_MISMATCH")


@pytest.mark.parametrize("change", (
    "witness-hash", "external-effects", "database", "declarations", "wrong-live-api",
))
def test_continuation_rejects_evidence_or_stable_fact_drift(continuation, tmp_path, change):
    app, plan, revision, journal, physical, _, prepare = continuation

    def mutate(projection, proof):
        if change == "database":
            proof["database_identity"] = "different-db"
        if change == "declarations":
            projection["declarations"] = []

    prepare(
        change_proof=mutate,
        witness_override={"plan_sha256": "0" * 64} if change == "witness-hash" else None,
    )
    if change == "external-effects":
        journal["external_effects_confirmed"] = False
    if change == "wrong-live-api":
        physical["api"]["id"] = "9" * 64
    with pytest.raises(ReleaseError, match="REGISTRATION_PROOF_CONTINUATION_INVALID"):
        app._validate_completion_registration(plan, revision, tmp_path)
