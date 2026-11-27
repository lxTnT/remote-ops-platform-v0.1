from contextlib import nullcontext
from urllib.parse import parse_qs
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_vm_power_provider import transport  # noqa: F401

from app.proxmox.power import PowerError, PowerRejected
from app.proxmox.snapshots import SnapshotProvider


@pytest.fixture
def snapshot(transport, monkeypatch):  # noqa: F811
    power, target, requests, replies = transport
    monkeypatch.setattr("app.proxmox.snapshots.registration_grant", lambda digest: nullcontext())
    power.config = power.config.model_copy(update={"snapshot_vm_ids": [target.vm_id]})
    create_id = uuid4()
    name = "ro-" + create_id.hex
    mark = f"RemoteOps snapshot {create_id} {power.config.target_digest(target)}"
    replies["permissions:/vms/200"] = {
        "/vms/200": dict.fromkeys(
            ("VM.Audit", "VM.PowerMgmt", "VM.Snapshot", "VM.Snapshot.Rollback"), 0
        )
    }
    replies["permissions:/nodes/qa-node"] = {"/nodes/qa-node": {"Sys.Audit": 0}}
    live = replies["qemu/200/config"]
    live.update(
        sata0="disk:guest-os,size=100G", efidisk0="efi:firmware,size=4M", ide2="none,media=cdrom"
    )
    replies["qemu/200/feature"] = {"hasFeature": 1}
    for store in ("disk", "efi"):
        replies[f"storage/{store}/status"] = {
            "active": 1,
            "enabled": 1,
            "avail": 5 * 1024**3,
            "total": 10 * 1024**3,
        }
    tree = [{"name": "current"}]
    replies["qemu/200/snapshot"] = tree
    replies[f"qemu/200/snapshot/{name}/config"] = live.copy()
    upid = replies["qemu/200/status/shutdown"]
    post = {}

    original = power._call

    def check_active(target, parked):
        if replies.get("active_console"):
            raise PowerError("POWER_EXTERNAL_TASK_ACTIVE")
        assert parked is None

    monkeypatch.setattr(power, "verify_task_history", check_active)

    def call(target, path, body=None, *, envelope=False):
        if path.endswith("?current=1"):
            return replies.get("current_config", live)
        if body is not None:
            post[path] = parse_qs(body.decode())
            return upid.replace(
                "qmshutdown", "qmsnapshot" if path.endswith("/snapshot") else "qmrollback"
            )
        return original(target, path, body, envelope=envelope)

    monkeypatch.setattr(power, "_call", call)
    return SnapshotProvider(power), target, name, mark, replies, tree, post


def test_disk_only_create_restore_and_verified_original_task(snapshot):
    provider, target, name, mark, replies, tree, post = snapshot
    provider.preflight(target)
    upid = provider.submit(target, "CREATE", name, mark, True)
    assert post["qemu/200/snapshot"] == {
        "snapname": [name],
        "vmstate": ["0"],
        "description": [mark],
    }
    with pytest.raises(PowerError, match="TASK_UNCONFIRMED"):
        provider.task_state(target, "RESTORE", upid)
    tree.append({"name": name, "description": mark, "vmstate": 0, "snaptime": 1234})
    provider.verify(target, name, mark)
    with pytest.raises(PowerError, match="RESTORE_UNVERIFIED"):
        provider.verify_restored(target, name, mark, 1234)
    for running in (True, False):
        replies["qemu/200/status/current"]["status"] = "running" if running else "stopped"
        restore = provider.submit(target, "RESTORE", name, mark, running, 1234)
        assert ":qmrollback:" in restore
        assert post[f"qemu/200/snapshot/{name}/rollback"] == {"start": ["1" if running else "0"]}
    tree[0]["parent"] = name
    provider.verify_restored(target, name, mark, 1234)


@pytest.mark.parametrize(
    "drift",
    ["permission", "efi_space", "storage_missing", "rawdisk", "passthrough", "feature", "disabled"],
)
def test_preflight_requires_scope_permission_and_all_writable_volumes(snapshot, drift):
    provider, target, _, _, replies, _, post = snapshot
    if drift == "permission":
        del replies["permissions:/vms/200"]["/vms/200"]["VM.Snapshot.Rollback"]
    elif drift == "efi_space":
        replies["storage/efi/status"]["avail"] = 100
    elif drift == "storage_missing":
        del replies["storage/disk/status"]["avail"]
    elif drift == "rawdisk":
        replies["qemu/200/config"]["scsi1"] = "/dev/example"
    elif drift == "passthrough":
        replies["qemu/200/config"]["virtiofs0"] = "dirid=example"
    elif drift == "feature":
        replies["qemu/200/feature"]["hasFeature"] = 0
    else:
        provider.power.config.snapshot_vm_ids.clear()
    with pytest.raises(PowerRejected):
        provider.preflight(target)
    assert not post


@pytest.mark.parametrize(
    "drift", ["memory", "owner", "network", "volume", "uuid", "power", "absent", "recreated"]
)
def test_restore_rejects_changed_storage_identity_or_foreign_snapshot_before_post(snapshot, drift):
    provider, target, name, mark, replies, tree, post = snapshot
    row = {"name": name, "description": mark, "vmstate": 0, "snaptime": 123}
    tree.append(row)
    saved = replies[f"qemu/200/snapshot/{name}/config"]
    if drift == "memory":
        row["vmstate"] = 1
    elif drift == "owner":
        row["description"] = "other"
    elif drift == "network":
        saved["net0"] = "different-interface"
    elif drift == "volume":
        saved["sata0"] = "disk:another-vm"
    elif drift == "uuid":
        saved["smbios1"] = "uuid=" + str(uuid4())
    elif drift == "recreated":
        row["snaptime"] = 125
    elif drift == "power":
        replies["qemu/200/status/current"]["status"] = "stopped"
    else:
        tree.pop()
    with pytest.raises(PowerRejected):
        provider.submit(target, "RESTORE", name, mark, True, 123)
    assert not post


def test_old_config_keeps_power_digest_and_no_snapshot_capability(snapshot):
    provider, target, *_ = snapshot
    config = provider.power.config
    old_input = config.model_dump(exclude={"snapshot_vm_ids", "snapshot_min_free_mib"})
    previous = type(config).model_validate(old_input)
    assert previous.snapshot_vm_ids == [] and previous.target_digest(
        target
    ) == config.target_digest(target)
    for invalid in ([999], [target.vm_id, target.vm_id], [True]):
        with pytest.raises(ValidationError):
            type(config).model_validate({**old_input, "snapshot_vm_ids": invalid})


def test_late_source_withdrawal_cannot_send_a_post(snapshot, monkeypatch):
    provider, target, name, mark, _, tree, post = snapshot
    tree.append({"name": name, "description": mark, "vmstate": 0, "snaptime": 123})
    provider.check_admission(target)

    def withdrawn(_digest):
        raise PowerRejected("SNAPSHOT_ASSET_UNREGISTERED")

    monkeypatch.setattr("app.proxmox.snapshots.registration_grant", withdrawn)
    with pytest.raises(PowerRejected, match="SNAPSHOT_ASSET_UNREGISTERED"):
        provider.submit(target, "RESTORE", name, mark, True, 123)
    assert not post


@pytest.mark.parametrize("changed", ["current_disk", "late_console"])
def test_last_read_rejects_pending_hardware_or_new_console_before_restore(snapshot, changed):
    provider, target, name, mark, replies, tree, post = snapshot
    tree.append({"name": name, "description": mark, "vmstate": 0, "snaptime": 123})
    provider.preflight(target)
    if changed == "current_disk":
        replies["current_config"] = {
            **replies["qemu/200/config"],
            "sata0": "disk:different-live-volume",
        }
    else:
        replies["active_console"] = True
    with pytest.raises(PowerRejected):
        provider.submit(target, "RESTORE", name, mark, True, 123)
    assert not post


@pytest.mark.parametrize("drift", ["none", "foreign", "time", "extra"])
def test_parked_vm_accepts_only_recorded_offline_snapshots(transport, monkeypatch, drift):  # noqa: F811
    power, target, _, replies = transport
    anchor = replies["qemu/200/status/shutdown"]
    snap = anchor.replace("00000003:qmshutdown", "0000000A:qmsnapshot")
    if drift == "foreign":
        snap = snap.replace(power.identity, "other@pve!service")
    tasks = {
        anchor: {"type": "qmshutdown", "id": "200", "starttime": 3, "endtime": 6, "status": "OK"},
        snap: {"type": "qmsnapshot", "id": "200", "starttime": 10, "endtime": 12, "status": "OK"},
    }
    if drift == "time":
        tasks[snap]["endtime"] = 8
    if drift == "extra":
        tasks[anchor.replace("qmshutdown", "qmstart")] = dict(tasks[anchor], type="qmstart")
    monkeypatch.setattr(
        power, "_task_window", lambda t, q, d: {} if q["source"] == "active" else tasks
    )
    if drift == "none":
        power.verify_task_history(target, anchor, verified_snapshot_tasks=frozenset({snap}))
    else:
        with pytest.raises(PowerError, match="PROVENANCE_LOST"):
            power.verify_task_history(target, anchor, verified_snapshot_tasks=frozenset({snap}))
