"""Disk-only, platform-owned PVE snapshots, using the private worker's transport."""

import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal
from urllib.parse import quote, urlencode
from uuid import UUID

from app.db.models import ProxmoxStatus
from app.proxmox.power import PowerError, PowerProvider, PowerRejected, Target, check_task_upid

SnapshotAction = Literal["CREATE", "RESTORE"]
_TASKS = {"CREATE": "qmsnapshot", "RESTORE": "qmrollback"}
_DRIVE = re.compile(r"(?:ide|sata|scsi|virtio|nvme|efidisk|tpmstate)[0-9]+")
_STORE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")
_ADMISSION_SOCKET = "/run/remote-ops/snapshot-admission.sock"


@contextmanager
def registration_grant(digest: str) -> Iterator[None]:
    """Pin the live API's enrollment authority across a single snapshot submission."""
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except (OSError, AttributeError):
        raise PowerRejected("SNAPSHOT_ADMISSION_UNAVAILABLE") from None
    with client:
        try:
            client.settimeout(6)
            client.connect(_ADMISSION_SOCKET)
            client.sendall(digest.encode("ascii") + b"\n")
            answer = client.recv(1)
        except OSError:
            raise PowerRejected("SNAPSHOT_ADMISSION_UNAVAILABLE") from None
        if answer != b"1":
            code = (
                "SNAPSHOT_ASSET_UNREGISTERED"
                if answer == b"0"
                else "SNAPSHOT_ADMISSION_UNAVAILABLE"
            )
            raise PowerRejected(code)
        yield


def _layout(config: dict[str, Any], target: Target) -> tuple[dict[str, str], set[str]]:
    match = re.search(r"(?:^|,)uuid=([a-fA-F0-9-]{36})(?:,|$)", str(config.get("smbios1", "")))
    if not match or match[1].lower() != str(target.vm_uuid):
        raise PowerRejected("SNAPSHOT_VM_IDENTITY_CHANGED")
    disks = {}
    stores = set()
    guest_disk = False
    for key, value in config.items():
        if re.fullmatch(r"(?:hostpci|virtiofs|usb|unused)[0-9]+", key) or key == "args":
            raise PowerRejected("SNAPSHOT_UNMANAGED_DEVICE")
        if _DRIVE.fullmatch(key):
            if not isinstance(value, str):
                raise PowerRejected("SNAPSHOT_DISK_UNVERIFIED")
            parts = value.split(",")
            if "media=cdrom" in parts:
                continue
            volume = parts[0].removeprefix("file=")
            storage, sep, volume_name = volume.partition(":")
            if not sep or not volume_name or not _STORE.fullmatch(storage):
                raise PowerRejected("SNAPSHOT_DISK_UNVERIFIED")
            if "snapshot=0" in parts:
                raise PowerRejected("SNAPSHOT_DISK_UNVERIFIED")
            disks[key] = value
            stores.add(storage)
            if not key.startswith(("efidisk", "tpmstate")):
                guest_disk = True
    if not guest_disk:
        raise PowerRejected("SNAPSHOT_DISK_UNVERIFIED")
    # Rollback restores PVE configuration too. Do not apply an older network
    # binding or a different set of disks to the live RemoteOps asset.
    disks.update({k: v for k, v in config.items() if re.fullmatch(r"(?:net|ipconfig)[0-9]+", k)})
    return disks, stores


class SnapshotProvider:
    def __init__(self, power: PowerProvider):
        self.power = power

    def _scope(self, target: Target) -> None:
        if (
            target.vm_id not in self.power.config.snapshot_vm_ids
            or target not in self.power.config.targets
        ):
            raise PowerRejected("SNAPSHOT_TARGET_NOT_ALLOWED")

    def check_admission(self, target: Target) -> None:
        self._scope(target)
        with registration_grant(self.power.config.target_digest(target)):
            pass

    def _binding(self, target: Target, name: str, description: str) -> None:
        self._scope(target)
        if not re.fullmatch(r"ro-[a-f0-9]{32}", name):
            raise PowerRejected("SNAPSHOT_IDENTITY_INVALID")
        expected = (
            f"RemoteOps snapshot {UUID(hex=name[3:])} {self.power.config.target_digest(target)}"
        )
        if description != expected:
            raise PowerRejected("SNAPSHOT_IDENTITY_INVALID")

    def _config(self, target: Target, suffix: str = "config") -> dict[str, Any]:
        conf = self.power._call(target, f"qemu/{target.vm_id}/{suffix}")
        if (
            not isinstance(conf, dict)
            or conf.get("lock")
            or conf.get("template") not in (None, 0, "0")
        ):
            raise PowerRejected("SNAPSHOT_VM_CONFIG_UNAVAILABLE")
        return conf

    def preflight(self, target: Target) -> None:
        self._scope(target)
        self.power.check_capability(target)
        path = f"/vms/{target.vm_id}"
        permissions = self.power._request("/access/permissions?" + urlencode({"path": path}))
        rights = permissions.get(path) if isinstance(permissions, dict) else None
        if (
            not isinstance(rights, dict)
            or not {"VM.Snapshot", "VM.Snapshot.Rollback"} <= rights.keys()
        ):
            raise PowerRejected("SNAPSHOT_PERMISSION_REQUIRED")
        feature = self.power._call(target, f"qemu/{target.vm_id}/feature?feature=snapshot")
        if not isinstance(feature, dict) or feature.get("hasFeature") not in (True, 1):
            raise PowerRejected("SNAPSHOT_DISK_UNSUPPORTED")
        _, stores = self._live_layout(target)
        for storage in sorted(stores):
            try:
                info = self.power._call(target, "storage/" + quote(storage, safe="") + "/status")
            except PowerRejected:
                raise PowerRejected("SNAPSHOT_STORAGE_UNREADABLE") from None
            if (
                not isinstance(info, dict)
                or info.get("active") != 1
                or info.get("enabled") == 0
                or type(info.get("avail")) is not int
                or type(info.get("total")) is not int
                or not 0 <= info["avail"] <= info["total"]
            ):
                raise PowerRejected("SNAPSHOT_STORAGE_UNREADABLE")
            if info["avail"] < self.power.config.snapshot_min_free_mib * 1024**2:
                raise PowerRejected("SNAPSHOT_STORAGE_LOW")

    def _live_layout(self, target: Target) -> tuple[dict[str, str], set[str]]:
        live = _layout(self._config(target, "config?current=1"), target)
        if live != _layout(self._config(target), target):
            raise PowerRejected("SNAPSHOT_VM_BINDING_CHANGED")
        return live

    def _list(self, target: Target) -> dict[str, dict[str, Any]]:
        result = self.power._call(target, f"qemu/{target.vm_id}/snapshot")
        if not isinstance(result, list):
            raise PowerError("SNAPSHOT_LIST_UNVERIFIED")
        entries = {}
        for item in result:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or item["name"] in entries
            ):
                raise PowerError("SNAPSHOT_LIST_UNVERIFIED")
            entries[item["name"]] = item
        if "current" not in entries:
            raise PowerError("SNAPSHOT_LIST_UNVERIFIED")
        return entries

    def _verify(
        self,
        target: Target,
        name: str,
        description: str,
        expected_time: int | None,
        *,
        restored: bool,
    ) -> int:
        self._binding(target, name, description)
        entries = self._list(target)
        snap = entries.get(name)
        if (
            not snap
            or snap.get("description") != description
            or snap.get("snapstate")
            or snap.get("vmstate") not in (0, False)
            or type(snap.get("snaptime")) is not int
            or snap["snaptime"] <= 0
            or (expected_time is not None and snap["snaptime"] != expected_time)
        ):
            raise PowerError("SNAPSHOT_OWNERSHIP_UNVERIFIED")
        if restored and entries["current"].get("parent") != name:
            raise PowerError("SNAPSHOT_RESTORE_UNVERIFIED")
        saved = self._config(target, "snapshot/" + name + "/config")
        if _layout(saved, target) != self._live_layout(target):
            raise PowerError("SNAPSHOT_VM_BINDING_CHANGED")
        return int(snap["snaptime"])

    def verify(
        self, target: Target, name: str, description: str, expected_time: int | None = None
    ) -> int:
        return self._verify(target, name, description, expected_time, restored=False)

    def verify_restored(
        self, target: Target, name: str, description: str, expected_time: int
    ) -> int:
        if type(expected_time) is not int or expected_time <= 0:
            raise PowerError("SNAPSHOT_OWNERSHIP_UNVERIFIED")
        return self._verify(target, name, description, expected_time, restored=True)

    def submit(
        self,
        target: Target,
        action: SnapshotAction,
        name: str,
        description: str,
        original_running: bool,
        expected_time: int | None = None,
    ) -> str:
        self._binding(target, name, description)
        if action not in _TASKS or type(original_running) is not bool:
            raise PowerRejected("SNAPSHOT_ACTION_INVALID")
        route = f"qemu/{target.vm_id}/snapshot"
        try:
            state = self.power.state(target)
            if (state.status == ProxmoxStatus.RUNNING) != original_running:
                raise PowerRejected("SNAPSHOT_VM_STATE_CHANGED")
            if action == "CREATE":
                self._live_layout(target)
                if name in self._list(target):
                    raise PowerRejected("SNAPSHOT_NAME_OCCUPIED")
                params = {"snapname": name, "description": description, "vmstate": "0"}
            else:
                if type(expected_time) is not int or expected_time <= 0:
                    raise PowerRejected("SNAPSHOT_OWNERSHIP_UNVERIFIED")
                self.verify(target, name, description, expected_time)
                route += f"/{name}/rollback"
                params = {"start": "1" if original_running else "0"}
            self.power.verify_task_history(target, None)
        except PowerError as exc:
            # Everything above was read-only; there is no submitted task to recover.
            raise PowerRejected(str(exc)) from None
        with registration_grant(self.power.config.target_digest(target)):
            upid = self.power._call(target, route, urlencode(params).encode())
        if not isinstance(upid, str) or not check_task_upid(
            upid, target, _TASKS[action], self.power.identity
        ):
            raise PowerError("SNAPSHOT_TASK_UNCONFIRMED")
        return upid

    def task_state(
        self, target: Target, action: SnapshotAction, upid: str
    ) -> Literal["running", "ok", "failed"]:
        self._scope(target)
        if action not in _TASKS or not check_task_upid(
            upid, target, _TASKS[action], self.power.identity
        ):
            raise PowerError("SNAPSHOT_TASK_UNCONFIRMED")
        return self.power.read_task_status(target, upid)
