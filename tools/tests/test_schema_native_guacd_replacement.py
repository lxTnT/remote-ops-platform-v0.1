"""Native guard for a planned guacd replacement during paired retained deployment."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.config import STOCK_GUACD_IMAGE
from runtime_release.core import ReleaseError
from runtime_release.material import GUACD_UPSTREAM
from runtime_release.schema_native import DATA, NativeSchemaTransition


@pytest.fixture
def replacement_case():
    native = object.__new__(NativeSchemaTransition)
    rows = {
        role: {
            "Id": f"{index + 1:064x}",
            "Image": "sha256:" + f"{index + 11:064x}",
            "Mounts": [],
            "NetworkSettings": {"Networks": {"test-data": {"NetworkID": "f" * 64}}},
            "Config": {"Image": "fixture", "Entrypoint": ["/entrypoint"], "Cmd": None},
            "State": {
                "Running": True, "Status": "running", "Paused": False,
                "Restarting": False, "OOMKilled": False, "Pid": 20 + index,
                "StartedAt": "2026-01-01T00:00:00Z",
            },
            "RestartCount": 0,
        }
        for index, role in enumerate(DATA)
    }
    volume = {
        "Name": "fixture-lease-files", "Mountpoint": "/fixture/transfer", "Driver": "local",
        "CreatedAt": "2026-01-01T00:00:00Z",
    }
    rows["guacd"]["Mounts"] = [{
        "Type": "volume", "Source": volume["Mountpoint"], "Destination": "/transfer",
        "RW": True, "Name": volume["Name"],
    }]
    rows["guacd"]["Config"]["Image"] = STOCK_GUACD_IMAGE
    baseline = {
        "data_objects": {role: native.identity(row) for role, row in rows.items()},
        "data_lifetimes": {role: native._stop_state(row) for role, row in rows.items()},
    }
    replacement = {
        "source": {
            "tag": STOCK_GUACD_IMAGE, "image_id": rows["guacd"]["Image"],
            "object": baseline["data_objects"]["guacd"],
        },
        "target": {"tag": "remote-ops/guacd:fixture", "image_id": "sha256:" + "b" * 64},
        "transfer_volume": {
            "name": volume["Name"], "mountpoint": volume["Mountpoint"],
            "driver": volume["Driver"], "created_at": volume["CreatedAt"],
        },
        "guac_db": baseline["data_objects"]["guac-db"],
    }
    native.spec = {
        "version": 2, "mode": "retained_rollback", "guacd_replacement": replacement,
        "database": baseline["data_objects"]["app-mysql"],
        "gateway": {"database": baseline["data_objects"]["gateway-db"]},
    }
    native.service = lambda role: deepcopy(rows[role])

    def run(args):
        assert args == ["volume", "inspect", volume["Name"]]
        return json.dumps([volume]).encode()

    native.run = run
    target = deepcopy(rows["guacd"])
    target.update(Id="c" * 64, Image=replacement["target"]["image_id"])
    target["Config"]["Image"] = replacement["target"]["tag"]
    target["State"].update(Pid=90, StartedAt="2026-01-02T00:00:00Z")
    return native, rows, baseline, replacement, target, volume


def test_recovery_accepts_original_or_its_verified_replacement_by_phase(replacement_case):
    native, rows, baseline, replacement, target, _ = replacement_case
    native.assert_objects(baseline)
    native.assert_objects(baseline, guacd_replacement=replacement, guacd_target_required=False)
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED"):
        native.assert_objects(baseline, guacd_replacement=replacement)
    rows["guacd"] = target
    native.assert_objects(baseline, guacd_replacement=replacement, guacd_target_required=False)
    native.assert_objects(baseline, guacd_replacement=replacement)
    with pytest.raises(ReleaseError, match="SCHEMA_DATA_IDENTITY_CHANGED"):
        native.assert_objects(baseline)


@pytest.mark.parametrize("role", ("app-mysql", "gateway-db", "guac-db"))
def test_replacement_cannot_hide_any_database_restart(replacement_case, role):
    native, rows, baseline, replacement, target, _ = replacement_case
    rows["guacd"] = target
    rows[role]["RestartCount"] += 1
    with pytest.raises(ReleaseError, match="SCHEMA_DATA_RESTARTED_OR_CHANGED"):
        native.assert_objects(baseline, guacd_replacement=replacement)


@pytest.mark.parametrize("change", ("image", "tag", "old-id", "mount", "network"))
def test_replacement_requires_exact_target_and_original_mounts_and_networks(replacement_case, change):
    native, rows, baseline, replacement, target, _ = replacement_case
    if change == "image":
        target["Image"] = replacement["source"]["image_id"]
    if change == "tag":
        target["Config"]["Image"] = "remote-ops/guacd:other"
    if change == "old-id":
        target["Id"] = rows["guacd"]["Id"]
    if change == "mount":
        target["Mounts"][0]["RW"] = False
    if change == "network":
        target["NetworkSettings"]["Networks"]["test-data"]["NetworkID"] = "e" * 64
    rows["guacd"] = target
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED"):
        native.assert_objects(baseline, guacd_replacement=replacement)


def test_recreated_transfer_volume_does_not_count_as_original(replacement_case):
    native, rows, baseline, replacement, target, volume = replacement_case
    rows["guacd"] = target
    volume["CreatedAt"] = "2026-01-02T00:00:00Z"
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_TRANSFER_VOLUME_CHANGED"):
        native.assert_objects(baseline, guacd_replacement=replacement)



def test_same_binary_retag_requires_exact_target_tag_and_new_container(replacement_case):
    native, rows, baseline, replacement, target, volume = replacement_case
    original = rows["guacd"]
    replacement["source"]["tag"] = "remote-ops/guacd:previous"
    replacement["target"]["image_id"] = replacement["source"]["image_id"]
    replacement["retag_provenance"] = {
        "baseline_image_id": "sha256:" + "a" * 64,
        "baseline_reference": STOCK_GUACD_IMAGE,
        "baseline_original_revision": GUACD_UPSTREAM,
        "patch_sha256": "b" * 64,
    }
    labels = {
        "org.opencontainers.image.revision": GUACD_UPSTREAM,
        "org.remoteops.guacd.base-image-id": "sha256:" + "a" * 64,
        "org.remoteops.guacd.shared-drive.patch-sha256": "b" * 64,
    }
    original["Config"].update(Image=replacement["source"]["tag"], Labels=labels)
    target["Image"] = original["Image"]
    target["Config"]["Labels"] = dict(labels)

    native.assert_objects(baseline, guacd_replacement=replacement, guacd_target_required=False)
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED"):
        native.assert_objects(baseline, guacd_replacement=replacement)
    rows["guacd"] = target
    native.assert_objects(baseline, guacd_replacement=replacement)
    target["Id"] = original["Id"]
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED"):
        native.assert_objects(baseline, guacd_replacement=replacement)

    target["Id"] = "c" * 64
    target["Config"]["Labels"]["org.remoteops.guacd.shared-drive.patch-sha256"] = "f" * 64
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_REPLACEMENT_UNCONFIRMED"):
        native.assert_objects(baseline, guacd_replacement=replacement)
    target["Config"]["Labels"] = dict(labels)

    volume["CreatedAt"] = "2026-01-02T00:00:00Z"
    with pytest.raises(ReleaseError, match="SCHEMA_GUACD_TRANSFER_VOLUME_CHANGED"):
        native.assert_objects(baseline, guacd_replacement=replacement)
