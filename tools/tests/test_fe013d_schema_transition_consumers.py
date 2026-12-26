"""FE-013D schema-version and native-consumer tests."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import ReleaseError
from runtime_release.operations import OperationPlan
from runtime_release.schema_native import NativeSchemaTransition
from runtime_release.schema_versions import (
    APPROVED_SCHEMA_PAIRS,
    BACKEND_0024,
    BACKEND_0025,
    BACKEND_0026,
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
    SOURCE_0025_COMMIT,
    require_schema_source_commit,
    schema_pair,
    spec_schema_pair,
)


def test_finite_schema_pairs_and_0025_source_commit_are_exact():
    assert APPROVED_SCHEMA_PAIRS == frozenset(
        {
            (BACKEND_0024, BACKEND_0025),
            (BACKEND_0025, BACKEND_0026),
            (BACKEND_0026, BACKEND_0027),
            (BACKEND_0027, BACKEND_0028),
            (BACKEND_0028, BACKEND_0029),
            (BACKEND_0029, BACKEND_0030),
            (BACKEND_0030, BACKEND_0031),
            (BACKEND_0031, BACKEND_0032),
            (BACKEND_0032, BACKEND_0033),
            (BACKEND_0032, BACKEND_0034),
            (BACKEND_0033, BACKEND_0034),
            (BACKEND_0034, BACKEND_0035),
            (BACKEND_0034, BACKEND_0036),
            (BACKEND_0035, BACKEND_0036),
            (BACKEND_0036, BACKEND_0037),
            (BACKEND_0037, BACKEND_0038),
            (BACKEND_0038, BACKEND_0039),
            (BACKEND_0039, BACKEND_0040),
            (BACKEND_0040, BACKEND_0041),
        }
    )
    assert schema_pair(BACKEND_0024, BACKEND_0025) == (BACKEND_0024, BACKEND_0025)
    assert schema_pair(BACKEND_0025, BACKEND_0026) == (BACKEND_0025, BACKEND_0026)
    for pair in ((BACKEND_0024, BACKEND_0026), (BACKEND_0025, BACKEND_0024)):
        with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
            schema_pair(*pair)
    assert spec_schema_pair(
        {"source": {"head": BACKEND_0024}, "target": {"head": BACKEND_0025}}
    ) == (
        BACKEND_0024,
        BACKEND_0025,
    )


def test_ldap_schema_upgrade_admits_exact_deployed_administrator_source():
    administrator_source = "71e0e323cb85055dedefcb5acc10b357c79dd866"
    require_schema_source_commit(BACKEND_0026, BACKEND_0027, administrator_source)
    require_schema_source_commit(
        BACKEND_0026, BACKEND_0027, "06b35a505c28a49b1d997049203a87f15d7fcce7"
    )
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0026, BACKEND_0027, "a" * 40)
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0025, BACKEND_0026, administrator_source)


def test_asset_lists_upgrade_requires_exact_deployed_source():
    require_schema_source_commit(
        BACKEND_0028, BACKEND_0029, "2c381597faf6843e4fd8790d26031c104409c65e"
    )
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0028, BACKEND_0029, "a" * 40)


def test_hospital_access_upgrade_requires_exact_deployed_source():
    require_schema_source_commit(
        BACKEND_0029, BACKEND_0030, "f3bbfd64d38f57825da2c8666d4cbdccd96387bb"
    )
    with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
        require_schema_source_commit(BACKEND_0029, BACKEND_0030, "32f2187ab2eae21c3abc5e911d3eaaa0fdd99456")
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        schema_pair(BACKEND_0030, BACKEND_0029)


def _digest_probe(tmp_path, source_head):
    probe = object.__new__(NativeSchemaTransition)
    probe.source_head = source_head
    probe.directory = tmp_path
    queries = []

    def sql(query):
        queries.append(query)
        if "information_schema.COLUMNS" in query:
            if source_head == BACKEND_0024:
                return b"workspace_instances\tid\n"
            return b"workspace_instances\tid\nworkspace_instances\tregistration_source_marker\n"
        return b""

    def run(_args, *, timeout=120, stdout=None):
        del timeout
        assert stdout is not None
        stdout.write(b"synthetic-row\n")
        return b""

    probe.sql = sql
    probe.mysql_argv = lambda query: [query]
    probe.run = run
    return probe, queries


@pytest.mark.parametrize(
    ("source_head", "expected_columns"),
    (
        (BACKEND_0024, ["id"]),
        (BACKEND_0025, ["id", "registration_source_marker"]),
    ),
)
def test_native_digest_preserves_legacy_marker_boundary(
    tmp_path, source_head, expected_columns
):
    probe, queries = _digest_probe(tmp_path, source_head)
    digest = probe.data_digest()
    assert digest["workspace_instances"]["columns"] == expected_columns
    assert len(digest["workspace_instances"]["sha256"]) == 64
    assert len(queries) == 1
    if source_head == BACKEND_0024:
        assert "registration_source_marker" in queries[0]
        assert "NOT (TABLE_NAME='workspace_instances'" in queries[0]
    else:
        assert "TABLE_NAME NOT IN" in queries[0]


def test_native_schema_does_not_read_026_tables_before_head26():
    for head, marker, should_validate_onboarding in (
        (BACKEND_0024, b"", False),
        (BACKEND_0025, b"varchar(36)\tYES\t<NULL>\n", False),
        (BACKEND_0026, b"varchar(36)\tYES\t<NULL>\n", True),
    ):
        probe = object.__new__(NativeSchemaTransition)
        calls = []
        probe.sql = lambda _query, head=head, marker=marker: (
            head.encode() + b"\n" + marker
        )
        probe._validate_onboarding_schema = lambda revision: calls.append(True)
        result = probe.schema()
        assert result["head"] == head
        assert bool(calls) is should_validate_onboarding


class _FakeNative:
    def __init__(self, plan, _directory, docker="docker"):
        del docker
        self.plan = plan
        self.spec = plan.metadata["schema_transition"]
        self.values = {"COMPOSE_PROJECT_NAME": plan.project}

    @staticmethod
    def identity(row):
        return {
            "id": row["Id"],
            "image_id": row["Image"],
            "mounts": [],
            "networks": {},
        }

    def service(self, role):
        if role == "api":
            return {
                "Id": "a" * 64,
                "Image": "sha256:" + "1" * 64,
                "Mounts": [],
                "NetworkSettings": {"Networks": {}},
                "Config": {
                    "Labels": {
                        "org.opencontainers.image.revision": self.spec["source"][
                            "source_commit"
                        ]
                    }
                },
            }
        return {
            "Id": "b" * 64,
            "Image": "sha256:" + "2" * 64,
            "Mounts": [],
            "NetworkSettings": {"Networks": {}},
            "Config": {"Labels": {}},
        }

    def schema(self):
        return {"head": self.spec["source"]["head"]}

    def run(self, args):
        assert args[:2] == ["image", "inspect"]
        return json.dumps(
            [
                {
                    "Id": "sha256:" + "3" * 64,
                    "Config": {
                        "Labels": {
                            "org.opencontainers.image.revision": self.plan.source_commit
                        }
                    },
                }
            ]
        ).encode()


def _optional_plan_case(tmp_path, source_head, target_head, source_commit):
    import runtime_release.schema_transition as transition
    import runtime_release.source_material as source_material

    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    for root in (source_root, target_root):
        (root / "scripts").mkdir(parents=True)
        (root / "offline-images").mkdir()
        (root / ".env").write_text(
            "COMPOSE_PROJECT_NAME=synthetic\nAPI_IMAGE=synthetic-api:local\n"
            "APP_REGISTRATION_ENABLED=false\n"
        )
        (root / ".env").chmod(0o600)
        (root / "docker-compose.yml").write_text("services: {}\n")
        (root / "docker-compose.yml").chmod(0o600)
        (root / "scripts/fe012-21-contract-preflight.sh").write_text("synthetic\n")
        (root / "offline-images/MANIFEST.json").write_text(
            json.dumps(
                [{"image": "synthetic-api:local", "image_id": "sha256:" + "3" * 64}]
            )
        )
    source_revision = SimpleNamespace(
        source=SimpleNamespace(
            version_root=str(source_root), source_commit=source_commit
        )
    )
    target_commit = "b" * 40
    graph = {target_head: source_head, source_head: None}
    plan = OperationPlan(
        operation_id=str(uuid4()),
        kind="deploy",
        environment="synthetic",
        project="synthetic",
        target_revision="target",
        version_root=str(target_root),
        source_commit=target_commit,
        services=(
            "api",
            "sync-worker",
            "revoke-worker",
            "proxmox-refresh-worker",
            "frontend",
            "gateway",
            "gateway-worker",
            "guacamole",
        ),
        metadata={"profile": "ordinary"},
    )

    class Release:
        def __init__(self, head):
            self.version_record = {
                "required_db_schemas": [
                    {"service": "backend", "heads": [head]},
                    {"service": "gateway", "heads": ["0003"]},
                ]
            }

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        source_material, "verify_bound_source", lambda *_: Release(source_head)
    )
    monkeypatch.setattr(
        transition,
        "material_schema",
        lambda *_: (
            Release(target_head),
            {
                "backend": {"heads": [target_head], "revisions": graph},
                "gateway": {"heads": ["0003"]},
            },
        ),
    )
    monkeypatch.setattr(transition, "NativeSchemaTransition", _FakeNative)
    return monkeypatch, plan, source_revision, source_root, target_root


def test_schema_transition_25_to_26_requires_source_717(tmp_path):
    monkeypatch, plan, source_revision, _source, _target = _optional_plan_case(
        tmp_path, BACKEND_0025, BACKEND_0026, "a" * 40
    )
    try:
        import runtime_release.schema_transition as transition

        with pytest.raises(ReleaseError, match="SCHEMA_SOURCE_IMAGE_MISMATCH"):
            transition.optional_plan(plan, source_revision)
    finally:
        monkeypatch.undo()

    monkeypatch, plan, source_revision, _source, _target = _optional_plan_case(
        tmp_path / "valid", BACKEND_0025, BACKEND_0026, SOURCE_0025_COMMIT
    )
    try:
        import runtime_release.schema_transition as transition

        upgraded = transition.optional_plan(plan, source_revision)
        spec = upgraded.metadata["schema_transition"]
        assert (spec["source"]["head"], spec["target"]["head"]) == (
            BACKEND_0025,
            BACKEND_0026,
        )
        assert spec["source"]["source_commit"] == SOURCE_0025_COMMIT
        assert spec["target"]["source_commit"] == plan.source_commit
    finally:
        monkeypatch.undo()


def test_schema_transition_24_to_25_remains_an_approved_pair(tmp_path):
    monkeypatch, plan, source_revision, _source, _target = _optional_plan_case(
        tmp_path, BACKEND_0024, BACKEND_0025, "a" * 40
    )
    try:
        import runtime_release.schema_transition as transition

        upgraded = transition.optional_plan(plan, source_revision)
        spec = upgraded.metadata["schema_transition"]
        assert (spec["source"]["head"], spec["target"]["head"]) == (
            BACKEND_0024,
            BACKEND_0025,
        )
    finally:
        monkeypatch.undo()
