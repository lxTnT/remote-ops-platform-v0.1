"""Exercise the unified journal with independent MySQL role interfaces."""

from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release import schema_transition
from runtime_release.config import STOCK_GUACD_IMAGE
from runtime_release.core import ReleaseError
from runtime_release.material import GUACD_UPSTREAM
from runtime_release.schema_native import DATA, WRITERS
from runtime_release.schema_transition import (
    SchemaTransition, _gateway_migration_graph, _migration_graph, _target_up_intent, fe010_schema_mode,
    optional_plan,
)
from runtime_release.schema_versions import (
    ASSET_LIST_SOURCE_COMMIT,
    BACKEND_0027,
    BACKEND_0028,
    BACKEND_0029,
    BACKEND_0030,
    GATEWAY_0003,
    GATEWAY_0004,
    HOSPITAL_ACCESS_SOURCE_COMMIT,
    spec_schema_pair,
)


class Database:
    def __init__(self, role, binding, events):
        self.role = role
        self.binding = binding
        self.events = events
        self.head = binding["source"]["head"]
        self.container = None
        self.backup_record = None
        self.reply_lost = False
        self.partial_ddl = False
        self.calls = 0

    def schema(self):
        return {"head": self.head}

    def backup(self):
        self.events.append(("backup", self.role))
        self.backup_record = {"sha256": self.role + "-backup", "head": self.head}
        return deepcopy(self.backup_record)

    def read_backup(self):
        return deepcopy(self.backup_record)

    def migration_object(self):
        return self.container

    def issue_migration(self):
        self.calls += 1
        self.events.append(("migrate", self.role))
        self.container = self.binding["migration_container"]
        if self.partial_ddl:
            raise ReleaseError("SCHEMA_MIGRATION_PROOF_UNAVAILABLE")
        self.head = self.binding["target"]["head"]
        if self.reply_lost:
            raise ReleaseError("SCHEMA_NATIVE_COMMAND_UNKNOWN")
        return self.confirm_migration()

    def confirm_migration(self):
        if self.container is None or self.head != self.binding["target"]["head"]:
            raise ReleaseError("SCHEMA_MIGRATION_PROOF_UNAVAILABLE")
        return {"container_id": self.container, "schema": self.schema()}


class NativePair(Database):
    def __init__(self, spec, events):
        super().__init__("backend", spec, events)
        self._gateway = Database("gateway", spec["gateway"], events)
        self.stopped = True

    def gateway(self):
        return self._gateway

    def confirm_stopped(self, baseline):
        if not self.stopped:
            raise ReleaseError("SCHEMA_WRITER_ACTIVITY_PRESENT")
        return {"writers_stopped": True}

    def assert_data(self, baseline):
        return None


def pair(*, retained=False, app_upgrade=False):
    spec = {
        "version": 2,
        "source": {"head": BACKEND_0028 if retained or app_upgrade else BACKEND_0027},
        "target": {"head": BACKEND_0029 if app_upgrade else BACKEND_0028, "image_id": "backend-target"},
        "database": {"id": "application-database"},
        "migration_container": "app-migrate",
        "gateway": {
            "source": {"head": GATEWAY_0004 if retained or app_upgrade else GATEWAY_0003},
            "target": {"head": GATEWAY_0004, "image_id": "gateway-target"},
            "database": {"id": "gateway-database"},
            "migration_container": "gateway-migrate",
        },
    }
    if retained:
        spec["mode"] = "retained_rollback"
    elif app_upgrade:
        spec["mode"] = "app_upgrade"
    metadata = {"schema_transition": spec}
    plan = SimpleNamespace(metadata=metadata, as_dict=lambda: {"metadata": metadata})
    events = []
    journal = []
    transition = SchemaTransition(SimpleNamespace(_write_journal=lambda value: journal.append(deepcopy(value))))
    native = NativePair(spec, events)
    lock = SimpleNamespace(assert_valid=lambda: None)
    context = {"schema_source_baseline": {}, "schema_data_baseline": {}}
    if app_upgrade:
        context["schema_data_baseline"] = {
            "gateway_schema": {"head": GATEWAY_0004},
            "gateway_data": "same-gateway-rows",
            "data_objects": {"gateway-db": spec["gateway"]["database"]},
        }
    return SimpleNamespace(
        spec=spec, plan=plan, events=events, journal=journal, native=native,
        lock=lock, context=context,
        backup=lambda: transition.backup_databases(context, lock, native, plan),
        migrate=lambda value=None: transition.migrate_databases(
            context if value is None else value, lock, native, plan
        ),
    )


def test_lost_application_reply_recovers_exactly_once_before_gateway():
    run = pair()
    run.backup()
    run.native.reply_lost = True
    with pytest.raises(ReleaseError, match="SCHEMA_NATIVE_COMMAND_UNKNOWN"):
        run.migrate()
    assert run.events == [("backup", "backend"), ("backup", "gateway"), ("migrate", "backend")]
    resumed = deepcopy(run.journal[-1])
    run.migrate(resumed)
    assert run.native.calls == run.native.gateway().calls == 1
    assert resumed["schema_migration_receipt"]["schema"]["head"] == BACKEND_0028
    assert resumed["schema_gateway_migration_receipt"]["schema"]["head"] == GATEWAY_0004


def test_partial_gateway_ddl_holds_without_replaying_either_role():
    run = pair()
    run.backup()
    run.native.gateway().partial_ddl = True
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_PROOF_UNAVAILABLE"):
        run.migrate()
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_PROOF_UNAVAILABLE"):
        run.migrate(deepcopy(run.journal[-1]))
    assert run.native.calls == run.native.gateway().calls == 1


def test_missing_or_changed_gateway_backup_blocks_application_ddl():
    run = pair()
    run.backup()
    run.native.gateway().backup_record["sha256"] = "changed"
    with pytest.raises(ReleaseError, match="SCHEMA_PAIRED_BACKUP_UNCONFIRMED"):
        run.migrate()
    assert run.native.calls == run.native.gateway().calls == 0


@pytest.mark.parametrize("source_head,target_head", [
    (BACKEND_0028, BACKEND_0029), (BACKEND_0029, BACKEND_0030),
])
def test_application_only_schema_upgrade_recovers_without_gateway_migration(source_head, target_head):
    run = pair(app_upgrade=True)
    run.spec["source"]["head"] = run.native.head = source_head
    run.spec["target"]["head"] = target_head
    assert spec_schema_pair(run.spec) == (source_head, target_head)
    previous = {"backend": {"heads": [source_head]}, "gateway": {"heads": [GATEWAY_0004]}}
    updated = {**previous, "backend": {"heads": [target_head]}}
    assert fe010_schema_mode(previous, updated, ("api",)) == "app_upgrade"
    run.backup()
    run.native.reply_lost = True
    with pytest.raises(ReleaseError, match="SCHEMA_NATIVE_COMMAND_UNKNOWN"):
        run.migrate()
    resumed = deepcopy(run.journal[-1])
    run.migrate(resumed)
    assert run.native.calls == 1
    assert run.native.gateway().calls == 0
    assert resumed["schema_migration_receipt"]["schema"]["head"] == target_head
    assert resumed["schema_gateway_retained"]["gateway_head"] == GATEWAY_0004
    assert "gateway-migration" not in resumed["schema_effects"]


def test_pair_and_retained_rollback_only_accept_the_reviewed_heads():
    forward = pair().spec
    assert spec_schema_pair(forward) == (BACKEND_0027, BACKEND_0028)
    old_gateway = deepcopy(forward)
    old_gateway["gateway"]["target"]["head"] = GATEWAY_0003
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        spec_schema_pair(old_gateway)
    retained = pair(retained=True).spec
    assert spec_schema_pair(retained) == (BACKEND_0028, BACKEND_0028)
    retained["source"]["head"] = BACKEND_0027
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        spec_schema_pair(retained)


def test_migration_graph_rejects_cycle_and_missing_direct_parent():
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_GRAPH_INVALID"):
        _migration_graph({"revisions": {"new": "old", "old": "new"}}, "old", "new")
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_GRAPH_INVALID"):
        _migration_graph({"revisions": {"new": None, "old": None}}, "old", "new")


def test_ordinary_same_head_writer_switch_requires_retained_rollback_guard():
    old = {"backend": {"heads": [BACKEND_0027]}, "gateway": {"heads": [GATEWAY_0003]}}
    new = {"backend": {"heads": [BACKEND_0028]}, "gateway": {"heads": [GATEWAY_0004]}}
    assert fe010_schema_mode(old, new, ("api", "gateway")) == "dual_upgrade"
    assert fe010_schema_mode(new, new, ("gateway",)) == "retained_rollback"
    assert fe010_schema_mode(new, new, ("guacamole",)) == "retained_rollback"
    assert fe010_schema_mode(new, new, ("app-mysql",)) == "retained_rollback"
    assert fe010_schema_mode(new, new, ("frontend",)) is None
    with pytest.raises(ReleaseError, match="SCHEMA_TRANSITION_UNSUPPORTED"):
        fe010_schema_mode(new, old, ("api",))



@dataclass
class RetainedPlan:
    version_root: str
    source_commit: str
    metadata: dict
    services: tuple
    project: str = "test-project"
    operation_id: str = "01234567-89ab-cdef-0123-456789abcdef"


@pytest.fixture
def guacd_plan(tmp_path, monkeypatch):
    def build(*, returning_to_stock=False, active_collaboration=False, extra_service=None,
              replace_guacd=True, retag=False, retag_drift=None, app_upgrade=False,
              access_upgrade=False):
        source_root, target_root = tmp_path / "source", tmp_path / "target"
        source_sha = (HOSPITAL_ACCESS_SOURCE_COMMIT if access_upgrade else
                      ASSET_LIST_SOURCE_COMMIT if app_upgrade else "1" * 40)
        source_head = BACKEND_0029 if access_upgrade else BACKEND_0028
        target_sha = "2" * 40
        stock_id, patched_id = "sha256:" + "3" * 64, "sha256:" + "4" * 64
        manifest_by_root = {}
        record_by_root = {}
        env_by_root = {}
        schemas = {
            "backend": {"service": "backend", "heads": [source_head]},
            "gateway": {"service": "gateway", "heads": [GATEWAY_0004]},
        }
        volumes = {"name": "retained-transfer", "mountpoint": "/var/lib/docker/transfer",
                   "created_at": "2026-11-20T01:02:03Z", "driver": "local"}
        for root, sha, patched in ((source_root, source_sha, retag or returning_to_stock),
                                   (target_root, target_sha, retag or not returning_to_stock)):
            image_tag = "v0.18.2-rc.1" if retag and root == target_root else "v0.18.1-rc.1"
            patched_tag = f"remote-ops/guacd:{image_tag}"
            (root / "scripts").mkdir(parents=True)
            (root / "offline-images").mkdir()
            (root / "scripts/fe012-21-contract-preflight.sh").write_bytes(b"preflight")
            (root / "docker-compose.yml").write_bytes(b"compose")
            guacd = {"image": patched_tag if patched else STOCK_GUACD_IMAGE,
                     "image_id": patched_id if patched else stock_id}
            if patched:
                guacd.update(
                    build_mode="guacd-patched", baseline_image_id=stock_id,
                    baseline_reference=STOCK_GUACD_IMAGE, baseline_original_revision=GUACD_UPSTREAM,
                    patch_sha256="a" * 64,
                )
                if retag_drift is not None and root == target_root:
                    key, value = retag_drift
                    guacd[key] = value
            apps = [{"image": f"remote-ops/{role}:{root.name}", "image_id": "sha256:" + sha[0] * 64}
                    for role in ("api", "gateway")]
            manifest_by_root[root] = [guacd, *apps]
            (root / "offline-images/MANIFEST.json").write_text(json.dumps(manifest_by_root[root]))
            values = {
                "COMPOSE_PROJECT_NAME": "test-project", "APP_REGISTRATION_ENABLED": "false",
                "REMOTE_OPS_COLLABORATION_ENABLED": (
                    "true" if active_collaboration and root == source_root else "false"
                ),
                "GUAC_TRANSFER_VOLUME_NAME": volumes["name"],
                "APP_MYSQL_DATABASE": "app", "APP_MYSQL_USER": "app",
                "GATEWAY_MYSQL_DATABASE": "gateway", "GATEWAY_MYSQL_USER": "gateway",
                "API_IMAGE": apps[0]["image"], "GATEWAY_IMAGE": apps[1]["image"],
            }
            if patched:
                values["REMOTE_OPS_GUACD_IMAGE"] = patched_tag
            env_by_root[root] = values
            (root / ".env").write_text("\n".join(f"{key}={value}" for key, value in values.items()))
            root_schemas = schemas
            if (app_upgrade or access_upgrade) and root == target_root:
                target_head = BACKEND_0030 if access_upgrade else BACKEND_0029
                root_schemas = {**schemas, "backend": {
                    "service": "backend", "heads": [target_head],
                    "revisions": {source_head: None, target_head: source_head},
                }}
            version = {"required_db_schemas": list(root_schemas.values())}
            if patched:
                version.update({"image_tag": image_tag, "guacd_image": patched_tag})
            record_by_root[root] = SimpleNamespace(version_record=version)

        monkeypatch.setattr(schema_transition, "read_ordinary", lambda path, **_: path.read_bytes())
        monkeypatch.setattr("runtime_release.source_material.verify_bound_source",
                            lambda root, identity: record_by_root[root])
        monkeypatch.setattr(schema_transition, "material_schema",
                            lambda root: (record_by_root[root], {
                                x["service"]: x for x in record_by_root[root].version_record["required_db_schemas"]
                            }))

        source_image = manifest_by_root[source_root][0]
        target_image = manifest_by_root[target_root][0]
        mount = {"Type": "volume", "Source": volumes["mountpoint"], "Destination": "/transfer",
                 "RW": True, "Name": volumes["name"]}

        class Native:
            values = env_by_root[source_root]

            @staticmethod
            def identity(row):
                return row["identity"]

            @staticmethod
            def service(role):
                if role == "guacd":
                    return {
                        "identity": {"id": "a" * 64, "image_id": source_image["image_id"],
                                     "mounts": [mount], "networks": {}},
                        "Config": {"Image": source_image["image"]}, "State": {"Running": True},
                    }
                return {
                    "identity": {"id": role},
                    "Image": "sha256:" + source_sha[0] * 64,
                    "Config": {"Labels": {"org.opencontainers.image.revision": source_sha}},
                }

            @staticmethod
            def run(args):
                if args[:2] == ["volume", "inspect"]:
                    assert args[2] == volumes["name"]
                    return json.dumps([{"Name": volumes["name"], "Mountpoint": volumes["mountpoint"],
                                        "CreatedAt": volumes["created_at"], "Driver": volumes["driver"]}])
                assert args[:2] == ["image", "inspect"]
                tag = args[2]
                for root, manifest in manifest_by_root.items():
                    for image in manifest:
                        if image["image"] == tag:
                            revision = source_sha if root == source_root else target_sha
                            labels = {"org.opencontainers.image.revision": revision}
                            if image.get("build_mode") == "guacd-patched":
                                labels = {
                                    "org.opencontainers.image.revision": image["baseline_original_revision"],
                                    "org.remoteops.guacd.base-image-id": image["baseline_image_id"],
                                    "org.remoteops.guacd.shared-drive.patch-sha256": image["patch_sha256"],
                                }
                            return json.dumps([{"Id": image["image_id"], "Os": "linux",
                                                "Architecture": "amd64", "RepoTags": [tag],
                                                "Config": {"Labels": labels}}])
                raise AssertionError(tag)

            @staticmethod
            def schema():
                return {"head": source_head}

            @staticmethod
            def gateway():
                return SimpleNamespace(schema=lambda: {"head": GATEWAY_0004})

        monkeypatch.setattr(schema_transition, "NativeSchemaTransition", lambda *_, **__: Native())
        roles = list(dict.fromkeys((*WRITERS, "frontend", "gateway", "gateway-worker", "guacamole")))
        if replace_guacd:
            roles.append("guacd")
        if extra_service is not None:
            roles.append(extra_service)
        plan = RetainedPlan(str(target_root), target_sha, {"profile": "ordinary"}, tuple(roles))
        source_revision = SimpleNamespace(source=SimpleNamespace(
            version_root=str(source_root), source_commit=source_sha
        ))
        return plan, source_revision, source_image, target_image, volumes

    return build


@pytest.mark.parametrize("access_upgrade", [False, True])
def test_app_upgrade_plan_retains_gateway_and_only_retags_same_guacd(guacd_plan, access_upgrade):
    plan, revision, old, new, _ = guacd_plan(
        retag=True, app_upgrade=not access_upgrade, access_upgrade=access_upgrade,
    )
    planned = optional_plan(plan, revision)
    spec = planned.metadata["schema_transition"]
    assert planned.metadata["profile"] == "ordinary"
    assert spec["mode"] == "app_upgrade"
    assert spec_schema_pair(spec) == (
        (BACKEND_0029, BACKEND_0030) if access_upgrade else (BACKEND_0028, BACKEND_0029)
    )
    assert "hospital_access_activation" not in spec
    assert spec["target"]["graph_sha256"] and spec["gateway"]["target"]["graph_sha256"] is None
    retag = spec["guacd_replacement"]
    assert retag["source"]["image_id"] == retag["target"]["image_id"] == old["image_id"] == new["image_id"]
    assert set(planned.services) & set(DATA) == {"guacd"}


def test_apply_gateway_graph_matches_the_retained_head_planned_value():
    current = {"revisions": {GATEWAY_0003: None, GATEWAY_0004: GATEWAY_0003}}
    assert _gateway_migration_graph(current, GATEWAY_0004, GATEWAY_0004) is None
    assert _gateway_migration_graph(current, GATEWAY_0003, GATEWAY_0004) == _migration_graph(
        current, GATEWAY_0003, GATEWAY_0004,
    )
    with pytest.raises(ReleaseError, match="SCHEMA_MIGRATION_GRAPH_INVALID"):
        _gateway_migration_graph(current, GATEWAY_0004, GATEWAY_0003)


@pytest.mark.parametrize("returning_to_stock", [False, True])
def test_retained_plan_binds_only_exact_guacd_replacement(guacd_plan, returning_to_stock):
    plan, revision, old, new, volume = guacd_plan(returning_to_stock=returning_to_stock)
    planned = optional_plan(plan, revision)
    assert planned.metadata["profile"] == "retained-rollback"
    spec = planned.metadata["schema_transition"]
    assert spec["mode"] == "retained_rollback"
    assert spec["target"]["head"] == BACKEND_0028 and spec["target"]["graph_sha256"] is None
    assert spec["gateway"]["target"]["head"] == GATEWAY_0004
    replacement = spec["guacd_replacement"]
    assert replacement["source"]["image_id"] == old["image_id"]
    assert replacement["target"] == {"tag": new["image"], "image_id": new["image_id"]}
    assert replacement["transfer_volume"] == volume
    assert replacement["guac_db"] == {"id": "guac-db"}
    assert set(planned.services) & set(DATA) == {"guacd"}
    assert _target_up_intent(planned, spec)["guacd_replacement"] == replacement


@pytest.mark.parametrize("change, expected_error", [
    ({"active_collaboration": True}, "SCHEMA_FE010_MUST_BE_DISABLED"),
    ({"extra_service": "guac-db"}, "SCHEMA_DATA_RECREATE_FORBIDDEN"),
    ({"extra_service": "guac-db-init"}, "SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED"),
    ({"replace_guacd": False}, "SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED"),
])
def test_retained_guacd_replacement_preserves_other_gates(guacd_plan, change, expected_error):
    plan, revision, *_ = guacd_plan(**change)
    with pytest.raises(ReleaseError, match=expected_error):
        optional_plan(plan, revision)



def test_retained_guacd_issued_recovery_needs_exact_intent_and_confirmation():
    run = pair(retained=True)
    run.plan.services = ("guacd",)
    objects = {
        role: {"id": str(index) * 64, "image_id": "sha256:" + str(index + 4) * 64,
               "mounts": [], "networks": {}}
        for index, role in enumerate(DATA, 1)
    }
    run.spec["database"] = objects["app-mysql"]
    run.spec["gateway"]["database"] = objects["gateway-db"]
    replacement = {
        "source": {"tag": STOCK_GUACD_IMAGE, "image_id": objects["guacd"]["image_id"],
                   "object": objects["guacd"]},
        "target": {"tag": "remote-ops/guacd:candidate", "image_id": "sha256:" + "a" * 64},
        "guac_db": objects["guac-db"],
        "transfer_volume": {"name": "test", "mountpoint": "/transfer",
                            "created_at": "2026-11-20T01:02:03Z", "driver": "local"},
    }
    run.spec["guacd_replacement"] = replacement
    data = {
        "data_objects": objects,
        "data_lifetimes": {
            role: {"identity": identity, "running": True, "pid": 100, "restart_count": 0,
                   "started_at": "2026-11-20T01:02:03Z", "entrypoint": None, "cmd": None,
                   "stop_signal": None, "stop_timeout": None}
            for role, identity in objects.items()
        },
    }
    run.context.update(
        schema_data_baseline=data,
        schema_source_baseline={"data_objects": objects, "writers": {}},
        schema_effects={"stop-writers": {"intent": {}, "state": "CONFIRMED",
                                         "receipt": {"writers_stopped": True}}},
        schema_phase="DATABASES_CONFIRMED",
    )
    checked = []
    run.native.assert_objects = lambda _, **kwargs: checked.append(kwargs)
    transition = SchemaTransition(None)
    receipt = transition.confirm_retained_databases(run.context, run.native, run.plan)
    run.context["schema_retained_receipt"] = receipt
    up = run.context["schema_effects"]["target-up"] = {
        "state": "ISSUED", "intent": deepcopy(_target_up_intent(run.plan, run.spec))
    }

    assert transition.confirm_retained_databases(
        run.context, run.native, run.plan, target_issued=True
    ) == receipt
    assert checked[-1] == {"guacd_replacement": replacement, "guacd_target_required": False}

    up["state"] = "CONFIRMED"
    with pytest.raises(ReleaseError, match="SCHEMA_RETAINED_ROLLBACK_PRIOR_PROOF_INVALID"):
        transition.confirm_retained_databases(run.context, run.native, run.plan, target_issued=True)
    up["receipt"] = {"guacd_replacement_sha256": receipt["guacd_replacement_sha256"]}
    transition.confirm_retained_databases(run.context, run.native, run.plan, target_issued=True)
    assert checked[-1] == {"guacd_replacement": replacement, "guacd_target_required": True}

    up["intent"]["guacd_replacement"]["target"]["image_id"] = "sha256:" + "b" * 64
    with pytest.raises(ReleaseError, match="SCHEMA_RETAINED_ROLLBACK_PRIOR_PROOF_INVALID"):
        transition.confirm_retained_databases(run.context, run.native, run.plan, target_issued=True)


def test_hospital_access_activation_rechecks_before_up_and_keeps_original_receipt_on_resume():
    run = pair(retained=True)
    run.spec["source"]["head"] = run.spec["target"]["head"] = run.native.head = BACKEND_0030
    run.plan.services = (*WRITERS, "gateway", "gateway-worker", "guacamole", "frontend")
    objects = {
        role: {"id": str(index) * 64, "image_id": "sha256:" + str(index + 4) * 64,
               "mounts": [], "networks": {}}
        for index, role in enumerate(DATA, 1)
    }
    run.spec["database"] = objects["app-mysql"]
    run.spec["gateway"]["database"] = objects["gateway-db"]
    proof = {"snapshot_sha256": "a" * 64, "operator_count": 2, "hospital_count": 3}
    run.spec["hospital_access_activation"] = proof
    data = {
        "data_objects": objects,
        "data_lifetimes": {
            role: {"identity": identity, "running": True, "pid": 100, "restart_count": 0,
                   "started_at": "2026-11-25T01:02:03Z", "entrypoint": None, "cmd": None,
                   "stop_signal": None, "stop_timeout": None}
            for role, identity in objects.items()
        },
    }
    run.context.update(
        schema_data_baseline=data,
        schema_source_baseline={"data_objects": objects, "writers": {}},
        schema_effects={"stop-writers": {"intent": {}, "state": "CONFIRMED",
                                         "receipt": {"writers_stopped": True}}},
        schema_phase="DATABASES_CONFIRMED",
    )
    run.native.assert_objects = lambda baseline: None
    run.native.hospital_access_baseline = lambda: proof
    transition = SchemaTransition(None)
    receipt = transition.confirm_retained_databases(run.context, run.native, run.plan)
    assert receipt["hospital_access_activation"] == proof

    # A changed member or hospital after planning is a blocker until target-up.
    run.native.hospital_access_baseline = lambda: {**proof, "snapshot_sha256": "b" * 64}
    with pytest.raises(ReleaseError, match="SCHEMA_HOSPITAL_ACCESS_BASELINE_CHANGED"):
        transition.confirm_retained_databases(run.context, run.native, run.plan)

    run.context["schema_retained_receipt"] = deepcopy(receipt)
    run.context["schema_effects"]["target-up"] = {
        "state": "ISSUED", "intent": _target_up_intent(run.plan, run.spec),
    }
    assert transition.confirm_retained_databases(
        run.context, run.native, run.plan, target_issued=True,
    ) == receipt
    run.context["schema_retained_receipt"]["hospital_access_activation"]["operator_count"] = 1
    with pytest.raises(ReleaseError, match="SCHEMA_RETAINED_ROLLBACK_PRIOR_PROOF_INVALID"):
        transition.confirm_retained_databases(run.context, run.native, run.plan, target_issued=True)



def test_patched_retag_plan_binds_same_binary_and_provenance(guacd_plan):
    plan, revision, old, new, volume = guacd_plan(retag=True)
    planned = optional_plan(plan, revision)
    spec = planned.metadata["schema_transition"]
    retag = spec["guacd_replacement"]
    assert retag["source"]["tag"] != retag["target"]["tag"]
    assert retag["source"]["image_id"] == retag["target"]["image_id"]
    assert retag["transfer_volume"] == volume
    assert retag["retag_provenance"] == {
        "baseline_reference": STOCK_GUACD_IMAGE,
        "baseline_original_revision": GUACD_UPSTREAM,
        "baseline_image_id": old["baseline_image_id"],
        "patch_sha256": new["patch_sha256"],
    }
    assert _target_up_intent(planned, spec)["guacd_replacement"] == retag


@pytest.mark.parametrize("field, value", [
    ("image_id", "sha256:" + "9" * 64),
    ("patch_sha256", "b" * 64),
    ("baseline_image_id", "sha256:" + "6" * 64),
    ("baseline_original_revision", "0" * 40),
])
def test_patched_retag_refuses_changed_binary_or_provenance(guacd_plan, field, value):
    plan, revision, *_ = guacd_plan(retag=True, retag_drift=(field, value))
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_REPLACEMENT_UNSUPPORTED"):
        optional_plan(plan, revision)
