"""Synthetic-only capacity and pressure gates, no host or credential access."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.proxmox.capacity import GIB, MIB, evaluate, sample_node, target_pools
from app.proxmox.power import PowerError
from app.workspaces.capacity import NodePolicy

POLICY = NodePolicy().model_dump()
DESKTOP = 8 * GIB + 512 * MIB
ALL = set(range(1, 41))


def sample(count=10):
    return {
        "total_bytes": 220 * GIB,
        "available_bytes": 84 * GIB,
        "cpu_percent": 10.0,
        "qemu": {
            str(i): {"status": "running" if i <= count else "stopped", "maxmem": 8 * GIB}
            for i in ALL
        },
        "lxc": {},
        "storage": {"fast": 78.0, "bulk": 42.0},
    }


def test_external_guests_and_lxc_consume_memory_but_not_desktop_slots():
    data = sample(16)
    data["lxc"] = {"99": {"maxmem": 2 * GIB, "status": "running"}}
    result = evaluate(data, POLICY, set(range(1, 11)), {}, 100.0)
    assert (result["running"], result["external_running"]) == (10, 7)
    assert result["committed_bytes"] == 16 * DESKTOP + 2 * GIB
    assert result["slots"] == 4
    assert not result["reasons"]
    data["qemu"]["16"]["maxmem"] = 55 * GIB
    assert evaluate(data, POLICY, set(range(1, 11)), {}, 100)["reasons"] == ["MEMORY"]


def test_reservations_limit_ten_simultaneous_requests_in_40_vm_inventory():
    data = sample()
    reservations = {}
    waiting = []
    for vm in range(11, 21):
        result = evaluate(
            data, POLICY, ALL, {}, 100, vm_id=vm, pools=["fast"], reservations=reservations
        )
        if result["reason"] is None:
            reservations[vm] = 8 * GIB
        else:
            assert result["reasons"] == ["COUNT"]
            waiting.append(vm)
    assert list(reservations) == [11, 12, 13, 14]
    assert waiting == [15, 16, 17, 18, 19, 20]
    data["qemu"]["11"].update(status="running", maxmem=4 * GIB)
    data["qemu"]["12"].update(status="paused", maxmem=12 * GIB)
    result = evaluate(data, POLICY, ALL, {}, 101, reservations=reservations)
    assert result["running"] == 12
    assert result["committed_bytes"] == 14 * DESKTOP + 4 * GIB
    assert result["reason"] == "COUNT"


def test_rounded_reserve_and_worker_minimum_and_real_available_budget():
    data = sample()
    data["total_bytes"] += 1
    data["available_bytes"] = 34 * GIB + DESKTOP
    metrics = evaluate(data, POLICY, ALL, {}, 10)
    assert metrics["reserve_bytes"] == 34 * GIB
    assert metrics["slots"] == 1
    assert evaluate(data, POLICY, ALL, {}, 10, reservations={11: 8 * GIB})["slots"] == 0
    data["available_bytes"] -= 1
    assert evaluate(data, POLICY, ALL, {}, 11)["reasons"] == ["MEMORY"]
    data["min_free_memory_mib"] = 48 * 1024
    assert evaluate(data, POLICY, ALL, {}, 12)["reserve_bytes"] == 48 * GIB


def test_cpu_requires_continuous_pressure_and_continuous_recovery():
    data = sample()
    last = {}
    for at, cpu, blocked in (
        (0, 85, False), (20, 90, False), (60, 85, False),  # stale gap resets timer
        (90, 85, False), (120, 85, True), (130, 70, True), (140, 71, True),
        (150, 68, True), (180, 65, True), (209, 70, True), (210, 70, False),
    ):
        data["cpu_percent"] = cpu
        last = evaluate(data, POLICY, ALL, last, at)
        assert last["cpu_paused"] is blocked
        assert last["slots"] == (0 if blocked else 4)
        assert last["reason"] == ("CPU" if blocked else None)


def test_storage_pauses_only_the_affected_pools_with_hysteresis():
    data = sample()
    data["storage"]["fast"] = 90
    last = evaluate(data, POLICY, ALL, {}, 0)
    assert last["storage_percent"] == 90
    assert last["slots"] == 4
    for at, pools, level, reason in (
        (1, ["bulk"], 95, None), (2, ["bulk", "fast"], 87, "STORAGE"),
        (3, ["fast"], None, "STORAGE"), (4, ["fast"], 85, "STORAGE"),
        (5, ["fast"], 84.99, None), (6, ["missing"], 60, "STORAGE"),
        (7, [], 60, "UNKNOWN"),
    ):
        data["storage"]["fast"] = level
        last = evaluate(data, POLICY, ALL, last, at, vm_id=11, pools=pools)
        assert last["reason"] == reason


def test_multiple_pressure_reasons_cannot_be_mistaken_for_memory_only():
    data = sample(14)
    data.update(cpu_percent=98, available_bytes=2 * GIB)
    data["storage"]["bulk"] = 98
    result = evaluate(
        data, POLICY, ALL, {"cpu_paused": True}, 100, vm_id=15, pools=["bulk"]
    )
    assert set(result["reasons"]) == {"CPU", "STORAGE", "COUNT", "MEMORY"}


@pytest.mark.parametrize("change", [
    {"available_bytes": None}, {"available_bytes": True}, {"available_bytes": 230 * GIB},
    {"sampled_at": 69}, {"sampled_at": 101}, {"cpu_percent": float("nan")},
    {"cpu_percent": True}, {"qemu": {}}, {"lxc": {"1": {"status": "running", "maxmem": GIB}}},
])
def test_rejects_incomplete_invalid_or_expired_observations(change):
    with pytest.raises(PowerError, match="UNKNOWN"):
        evaluate(sample() | change, POLICY, ALL, {}, 100)


@pytest.mark.parametrize("vm", [1, 11, 25, 90])
def test_unregistered_running_and_reserved_targets_cannot_start(vm):
    with pytest.raises(PowerError, match="UNKNOWN"):
        evaluate(
            sample(), POLICY, set(range(1, 21)), {}, 100, vm_id=vm,
            pools=["fast"], reservations={11: 8 * GIB},
        )


class Reads:
    def __init__(self):
        self.target = SimpleNamespace(vm_id=1, vm_uuid=uuid4())
        self.config = SimpleNamespace(min_free_memory_mib=2048)
        self.calls = []
        self.access = {"/vms": {"VM.Audit": 1}}
        self.data = {
            "status": {"memory": {"total": 220 * GIB, "available": 84 * GIB, "free": 99 * GIB},
                       "cpu": 0.1},
            "qemu": [
                {"vmid": int(key), "name": "redacted", **item}
                for key, item in sample()["qemu"].items()
            ],
            "lxc": [],
            "storage": [
                {"storage": "fast", "active": 1, "used": 10, "total": 100},
                {"storage": "bulk", "active": 1, "avail": 25, "total": 50},
                {"storage": "cold", "active": 0},
                {"storage": "ro", "active": 1, "used": 10, "total": 100, "readonly": 1},
            ],
            "qemu/1/config": {
                "smbios1": f"uuid={self.target.vm_uuid}",
                "scsi0": "fast:guest-disk,size=100G",
                "ide2": "cd:tools.iso,media=cdrom",
                "efidisk0": "file=bulk:firmware",
                "tpmstate0": "bulk:tpm",
            },
        }

    def _call(self, target, path):
        assert target == self.target
        self.calls.append(path)
        return self.data[path]

    def _request(self, path):
        assert path == "/access/permissions?path=%2Fvms"
        self.calls.append(path)
        return self.access


def test_40_guests_use_constant_read_count_and_no_guest_names():
    provider = Reads()
    result = sample_node(provider, provider.target)
    assert len(provider.calls) == 5
    assert result["available_bytes"] == 84 * GIB
    assert result["qemu"] == sample()["qemu"]
    assert result["storage"] == {"fast": 10.0, "bulk": 50.0, "cold": None, "ro": None}
    assert target_pools(provider, provider.target) == ["bulk", "fast"]


@pytest.mark.parametrize("kind", [
    "duplicate", "partial", "nonpropagated", "missing_available", "no_lxc", "unknown",
    "missing_target", "invalid_cpu", "missing_maxmem", "invalid_lxc", "no_storage",
])
def test_incomplete_pve_data_cannot_be_used_for_admission(kind):
    p = Reads()
    if kind == "duplicate":
        p.data["qemu"].append(p.data["qemu"][0])
    elif kind == "partial":
        p.access = {"/vms/1": {"VM.Audit": 1}}
    elif kind == "nonpropagated":
        p.access["/vms"]["VM.Audit"] = 0
    elif kind == "missing_available":
        del p.data["status"]["memory"]["available"]
    elif kind == "no_lxc":
        p.data["lxc"] = None
    elif kind == "unknown":
        p.data["qemu"][1]["status"] = "unknown"
    elif kind == "missing_target":
        p.data["qemu"].pop(0)
    elif kind == "invalid_cpu":
        p.data["status"]["cpu"] = True
    elif kind == "missing_maxmem":
        del p.data["qemu"][1]["maxmem"]
    elif kind == "invalid_lxc":
        p.data["lxc"] = [{"vmid": 99, "status": "running"}]
    else:
        p.data["storage"] = []
    with pytest.raises(PowerError, match="UNKNOWN"):
        sample_node(p, p.target)


@pytest.mark.parametrize("drift", [
    {"scsi0": "not-managed"}, {"scsi0": "none,media=cdrom"}, {"template": 1},
    {"lock": "backup"}, {"smbios1": "uuid=" + str(uuid4())},
])
def test_target_pool_resolution_excludes_unsupported_or_changed_targets(drift):
    p = Reads()
    p.data["qemu/1/config"].update(drift)
    with pytest.raises(PowerError):
        target_pools(p, p.target)
