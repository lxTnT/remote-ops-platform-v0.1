"""Exercise the unified journal with independent MySQL role interfaces."""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import ReleaseError
from runtime_release.schema_transition import SchemaTransition, _migration_graph, fe010_schema_mode
from runtime_release.schema_versions import (
    BACKEND_0027,
    BACKEND_0028,
    GATEWAY_0003,
    GATEWAY_0004,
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


def pair(*, retained=False):
    spec = {
        "version": 2,
        "source": {"head": BACKEND_0028 if retained else BACKEND_0027},
        "target": {"head": BACKEND_0028, "image_id": "backend-target"},
        "database": {"id": "application-database"},
        "migration_container": "app-migrate",
        "gateway": {
            "source": {"head": GATEWAY_0004 if retained else GATEWAY_0003},
            "target": {"head": GATEWAY_0004, "image_id": "gateway-target"},
            "database": {"id": "gateway-database"},
            "migration_container": "gateway-migrate",
        },
    }
    if retained:
        spec["mode"] = "retained_rollback"
    metadata = {"schema_transition": spec}
    plan = SimpleNamespace(metadata=metadata, as_dict=lambda: {"metadata": metadata})
    events = []
    journal = []
    transition = SchemaTransition(SimpleNamespace(_write_journal=lambda value: journal.append(deepcopy(value))))
    native = NativePair(spec, events)
    lock = SimpleNamespace(assert_valid=lambda: None)
    context = {"schema_source_baseline": {}, "schema_data_baseline": {}}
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
