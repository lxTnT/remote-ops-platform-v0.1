"""Read-only node inventory and per-start capacity admission.

Samples use ``qemu[str(vmid)]`` and ``lxc[str(vmid)]`` with status and maxmem
(bytes). Storage maps a pool identifier to percentage used or None. Guest
names, addresses, raw volume IDs and credentials are not part of the sample.
"""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlencode

from app.proxmox.power import PowerError, PowerProvider, Target

GIB = 1024**3
MIB = 1024**2
UNKNOWN = "POWER_CAPACITY_UNKNOWN"
MAX_AGE = 30
DRIVE = re.compile(r"(?:ide|sata|scsi|virtio|nvme|efidisk|tpmstate)\d+")
POOL = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")


def _integer(value: Any, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value < 2**63:
        raise PowerError(UNKNOWN)
    return value


def _number(value: Any, maximum: float = 100) -> float:
    if type(value) not in (float, int) or not 0 <= value <= maximum:
        raise PowerError(UNKNOWN)
    return float(value)


def _guest_inventory(rows: object) -> dict[str, dict[str, Any]]:
    if not isinstance(rows, list):
        raise PowerError(UNKNOWN)
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise PowerError(UNKNOWN)
        key = str(_integer(row.get("vmid"), 1))
        state = row.get("status")
        if key in result or state not in ("running", "stopped", "paused", "suspended"):
            raise PowerError(UNKNOWN)
        result[key] = {
            "status": state,
            "maxmem": _integer(row.get("maxmem"), 1),
        }
    return result


def _storage_usage(row: dict[str, Any]) -> float | None:
    # A pool failure is local to its dependent guests. Do not infer writability
    # from capacity alone if PVE explicitly reports a disabled or read-only pool.
    if (
        row.get("active") != 1
        or row.get("enabled", 1) != 1
        or any(row.get(k, 0) not in (0, "0") for k in ("readonly", "read_only", "ro"))
    ):
        return None
    try:
        total = _integer(row.get("total"), 1)
        avail = _integer(row.get("avail", total))
        used = _integer(row.get("used", total - avail))
        if max(used, avail) > total or ("used" not in row and "avail" not in row):
            return None
        usage = max(used, total - avail) * 100 / total
        # The ordinary PVE storage list does not always expose thin metadata.
        if "metadata_percent" in row:
            usage = max(usage, _number(row["metadata_percent"]))
        return usage
    except PowerError:
        return None


def sample_node(provider: PowerProvider, target: Target) -> dict[str, Any]:
    """Bounded node-level GETs; partial VM ACLs silently filter the PVE lists."""
    started = time.monotonic()
    node = provider._call(target, "status")  # requires Sys.Audit for this node
    path = "/vms"
    permissions = provider._request("/access/permissions?" + urlencode({"path": path}))
    rights = permissions.get(path) if isinstance(permissions, dict) else None
    if not isinstance(rights, dict) or rights.get("VM.Audit") != 1:
        # Unlike a single-guest capability check, inheritance is required here.
        raise PowerError(UNKNOWN)
    memory = node.get("memory") if isinstance(node, dict) else None
    if not isinstance(node, dict) or not isinstance(memory, dict):
        raise PowerError(UNKNOWN)
    total = _integer(memory.get("total"), 1)
    available = _integer(memory.get("available"))
    if available > total:
        raise PowerError(UNKNOWN)
    cpu = _number(node.get("cpu"), 1)
    qemu = _guest_inventory(provider._call(target, "qemu"))
    lxc = _guest_inventory(provider._call(target, "lxc"))
    if str(target.vm_id) not in qemu or qemu.keys() & lxc.keys():
        raise PowerError(UNKNOWN)
    storage_rows = provider._call(target, "storage")
    if not isinstance(storage_rows, list):
        raise PowerError(UNKNOWN)
    storage: dict[str, float | None] = {}
    for item in storage_rows:
        key = item.get("storage") if isinstance(item, dict) else None
        if not isinstance(key, str) or not POOL.fullmatch(key) or key in storage:
            raise PowerError(UNKNOWN)
        storage[key] = _storage_usage(item)
    if not storage or not 0 <= time.monotonic() - started <= MAX_AGE:
        raise PowerError(UNKNOWN)
    return {
        "total_bytes": total, "available_bytes": available, "cpu_percent": cpu * 100,
        "min_free_memory_mib": provider.config.min_free_memory_mib,
        "qemu": qemu, "lxc": lxc, "storage": storage,
    }


def target_pools(provider: PowerProvider, target: Target) -> list[str]:
    """Use the configuration to be applied on boot, including EFI and TPM disks."""
    conf = provider._call(target, f"qemu/{target.vm_id}/config")
    if (
        not isinstance(conf, dict) or conf.get("lock") or conf.get("args")
        or conf.get("template", 0) not in (0, "0")
    ):
        raise PowerError(UNKNOWN)
    match = re.search(r"(?:^|,)uuid=([a-fA-F0-9-]{36})(?:,|$)", str(conf.get("smbios1", "")))
    if not match or match[1].lower() != str(target.vm_uuid):
        raise PowerError("POWER_TARGET_MISMATCH")
    pools: set[str] = set()
    has_disk = False
    for key, value in conf.items():
        if not DRIVE.fullmatch(key):
            continue
        if not isinstance(value, str):
            raise PowerError(UNKNOWN)
        fields = value.split(",")
        if "media=cdrom" in fields:
            continue
        volume = fields[0].removeprefix("file=")
        pool, _, disk = volume.partition(":")
        if not POOL.fullmatch(pool) or not disk:
            raise PowerError(UNKNOWN)
        pools.add(pool)
        if not key.startswith(("efidisk", "tpmstate")):
            has_disk = True
    if not has_disk:
        raise PowerError(UNKNOWN)
    return sorted(pools)


def _pressure(
    cpu: float, storage: dict[str, Any], policy: dict[str, Any], previous: dict[str, Any],
    at: float,
) -> dict[str, Any]:
    """Persist timers and per-pool hysteresis. A gap never proves sustained recovery."""
    cpu_pause = _number(policy.get("cpu_pause"))
    cpu_resume = _number(policy.get("cpu_resume"))
    duration = _integer(policy.get("cpu_seconds"), 1)
    storage_pause = _number(policy.get("storage_pause"))
    storage_resume = _number(policy.get("storage_resume"))
    if cpu_resume >= cpu_pause or storage_resume >= storage_pause:
        raise PowerError(UNKNOWN)
    paused = previous.get("cpu_paused", False)
    last = _number(previous.get("sampled_at", at), 2**53)
    if type(paused) is not bool or at < last:
        raise PowerError(UNKNOWN)
    since = previous.get("cpu_since") if at - last <= MAX_AGE else None
    if since is not None:
        since = _number(since, last)
    crossing = cpu <= cpu_resume if paused else cpu >= cpu_pause
    if not crossing:
        since = None
    elif since is None:
        since = at
    elif at - since >= duration:
        paused, since = not paused, None

    held = set(previous.get("storage_paused", []))
    readings = []
    for key, value in storage.items():
        if value is None:
            continue
        used = _number(value)
        readings.append(used)
        if used >= storage_pause:
            held.add(key)
        elif used < storage_resume:
            held.discard(key)
    return {
        "cpu_paused": paused, "cpu_since": since, "sampled_at": at,
        "storage_paused": sorted(held), "storage_percent": max(readings, default=None),
    }


def _validate_inventory(items: dict[str, Any]) -> None:
    for key, row in items.items():
        if (
            not isinstance(key, str) or not re.fullmatch("[1-9][0-9]{0,8}", key)
            or not isinstance(row, dict)
            or row.get("status") not in ("running", "stopped", "paused", "suspended")
        ):
            raise PowerError(UNKNOWN)
        _integer(row.get("maxmem"), 1)


def evaluate(
    sample: dict[str, Any],
    policy: dict[str, Any],
    registered: set[int],
    previous: dict[str, Any] | None,
    now: float,
    *,
    vm_id: int | None = None,
    pools: list[str] | None = None,
    reservations: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Calculate headroom *before* admitting this request; no side effects.

    `running` counts only registered QEMU guests. All other VMs and containers
    contribute to external_running and committed_bytes, never to reclamation.
    `reservations` maps in-flight VM IDs to maximum guest bytes, excluding overhead.
    A null vm_id estimates standard 8 GiB slots without selecting a storage pool.
    Persist the returned hysteresis fields in `previous` between observations.
    """
    if not isinstance(sample, dict) or not isinstance(policy, dict):
        raise PowerError(UNKNOWN)
    at = _number(sample.get("sampled_at", now), 2**53)
    if not 0 <= _number(now, 2**53) - at <= MAX_AGE:
        raise PowerError(UNKNOWN)
    total = _integer(sample.get("total_bytes"), 1)
    available = _integer(sample.get("available_bytes"))
    cpu = _number(sample.get("cpu_percent"))
    percent = _integer(policy.get("reserve_percent"), 1)
    if available > total or percent > 100:
        raise PowerError(UNKNOWN)
    reserve = max(
        ((total * percent + 100 * GIB - 1) // (100 * GIB)) * GIB,
        _integer(policy.get("reserve_gib"), 1) * GIB,
        _integer(sample.get("min_free_memory_mib", 0)) * MIB,
    )
    overhead = _integer(policy.get("overhead_mib")) * MIB
    limit = _integer(policy.get("max_running"), 1)
    qemu, lxc, storage = sample.get("qemu"), sample.get("lxc"), sample.get("storage")
    if not isinstance(qemu, dict) or not isinstance(lxc, dict) or not isinstance(storage, dict):
        raise PowerError(UNKNOWN)
    _validate_inventory(qemu)
    _validate_inventory(lxc)
    if qemu.keys() & lxc.keys() or any(str(i) not in qemu for i in registered):
        raise PowerError(UNKNOWN)
    active = {int(k): v["maxmem"] for k, v in qemu.items() if v["status"] != "stopped"}
    containers = [row["maxmem"] for row in lxc.values() if row["status"] != "stopped"]
    running = len(registered.intersection(active))
    external = len(active) - running + len(containers)
    committed = sum(active.values()) + len(active) * overhead + sum(containers)
    pending_count = pending_bytes = 0
    for key, amount in (reservations or {}).items():
        if _integer(key, 1) not in registered:
            raise PowerError(UNKNOWN)
        maximum = max(_integer(amount, 1), qemu[str(key)]["maxmem"])
        if key in active:
            pending_bytes += maximum - active[key]
        else:
            pending_count += 1
            pending_bytes += maximum + overhead
    committed += pending_bytes
    demand = 8 * GIB + overhead
    if vm_id is not None:
        if (
            _integer(vm_id, 1) not in registered or vm_id in active
            or vm_id in (reservations or {})
        ):
            raise PowerError(UNKNOWN)
        demand = qemu[str(vm_id)]["maxmem"] + overhead
    count_slots = limit - running - pending_count
    memory_slots = (min(total - committed, available - pending_bytes) - reserve) // demand
    pressure = _pressure(cpu, storage, policy, previous or {}, at)
    reasons: list[str] = []
    if pressure["cpu_paused"]:
        reasons.append("CPU")
    if vm_id is not None:
        if not pools:
            reasons.append("UNKNOWN")
        elif any(not isinstance(k, str) or storage.get(k) is None for k in pools):
            reasons.extend(("STORAGE", "UNKNOWN"))
        elif any(k in pressure["storage_paused"] for k in pools):
            reasons.append("STORAGE")
    if count_slots < 1:
        reasons.append("COUNT")
    if memory_slots < 1:
        reasons.append("MEMORY")
    return {
        **pressure,
        "running": running, "external_running": external,
        "total_bytes": total, "available_bytes": available,
        "reserve_bytes": reserve, "committed_bytes": committed,
        "slots": 0 if reasons else min(count_slots, memory_slots),
        "cpu_percent": cpu, "reason": reasons[0] if reasons else None, "reasons": reasons,
    }
