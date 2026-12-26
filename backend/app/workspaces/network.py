"""Durable, per-asset network policy. Observed addresses are never connection defaults."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, Integer, String, select
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import AuditLog, ProxmoxStatus, WorkspaceInstance, table_args, utcnow
from app.db.types import UUIDBinary
from app.proxmox.guest_network import AddressError, GuestAddress, lookup, observe, subnet
from app.registration_source import SourceError, active_source
from app.workspaces.onboarding_rpc import OnboardingRpcClient, OnboardingRpcError


class AssetNetwork(Base):
    __tablename__ = "vm_asset_networks"
    __table_args__ = table_args()
    instance_id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), default="MANUAL")
    revision: Mapped[int] = mapped_column(Integer, default=0)
    node: Mapped[str] = mapped_column(String(128))
    vm_id: Mapped[int] = mapped_column(Integer)
    connection_id: Mapped[str] = mapped_column(String(255))
    vm_uuid: Mapped[UUID | None] = mapped_column(UUIDBinary())
    mac: Mapped[str | None] = mapped_column(String(17))
    subnet: Mapped[str | None] = mapped_column(String(18))
    ipv4: Mapped[str | None] = mapped_column(String(15))
    observed_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    agent_enabled: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(String(40))
    failures: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    cooldown_until: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    reservation: Mapped[UUID | None] = mapped_column(UUIDBinary())
    recovery_start: Mapped[UUID | None] = mapped_column(UUIDBinary())


class NetworkWait(Base):
    __tablename__ = "vm_network_waits"
    __table_args__ = table_args()
    request_id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True)
    instance_id: Mapped[UUID] = mapped_column(UUIDBinary())
    first_instance_id: Mapped[UUID] = mapped_column(UUIDBinary())
    started_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6))
    address_seen: Mapped[bool] = mapped_column(Boolean, default=False)
    budget_seconds: Mapped[int] = mapped_column(Integer, default=300)
    due_at: Mapped[datetime] = mapped_column(DATETIME(fsp=6))
    reason: Mapped[str | None] = mapped_column(String(40))
    cold: Mapped[bool] = mapped_column(Boolean)
    finished: Mapped[bool] = mapped_column(Boolean, default=False)


@dataclass(frozen=True)
class Binding:
    instance_id: UUID
    connection: str
    node: str
    vm_id: int

    @classmethod
    def of(cls, asset: WorkspaceInstance) -> Binding:
        return cls(
            asset.id, asset.guacamole_connection_id or "", asset.proxmox_node, asset.proxmox_vm_id
        )

    def matches(self, policy: AssetNetwork) -> bool:
        return self == Binding(policy.instance_id, policy.connection_id, policy.node, policy.vm_id)


@dataclass(frozen=True)
class PeerProof:
    binding: Binding
    revision: int
    observed_at: datetime | None


@dataclass(frozen=True)
class Observation:
    at: datetime
    guest: GuestAddress | None
    reason: str | None
    proofs: tuple[PeerProof, ...] = ()


def expected_identity(policy: AssetNetwork | None, binding: Binding) -> tuple[UUID, str] | None:
    if not policy or policy.mode == "MANUAL":
        return None
    if (
        policy.mode != "AUTO"
        or not binding.matches(policy)
        or not policy.vm_uuid
        or not policy.mac
        or not policy.subnet
    ):
        raise AddressError("IDENTITY_CHANGED")
    return policy.vm_uuid, policy.mac


def _verify_peers(
    db: Session,
    binding: Binding,
    guest: GuestAddress,
    peers: tuple[str, ...],
    settings: Any,
    source: Any,
    deadline: float,
) -> tuple[PeerProof, ...]:
    """A prior AUTO address is history only after live, identity-bound disproof."""
    rows = db.execute(
        select(AssetNetwork, WorkspaceInstance)
        .join(WorkspaceInstance, WorkspaceInstance.id == AssetNetwork.instance_id)
        .where(
            AssetNetwork.instance_id != binding.instance_id,
            AssetNetwork.mode == "AUTO",
            (AssetNetwork.ipv4 == guest.ipv4) | AssetNetwork.connection_id.in_(peers),
        )
    ).all()
    checks = []
    try:
        for row, asset in rows:
            other = Binding.of(asset)
            identity = expected_identity(row, other)
            if (
                row.reservation
                or not identity
                or not source.permits(other.node, other.vm_id, other.connection)
                or guest.uuid == row.vm_uuid
                or guest.mac == row.mac
            ):
                raise AddressError("ADDRESS_CONFLICT")
            checks.append((PeerProof(other, row.revision, row.observed_at), identity))
    finally:
        db.rollback()
    if set(peers) - {p.binding.connection for p, _ in checks}:
        # A manual address or a declaration without a current AUTO binding cannot be superseded.
        raise AddressError("ADDRESS_CONFLICT")
    for proof, expected in checks:
        try:
            current = lookup(settings, proof.binding.node, proof.binding.vm_id, expected, deadline)
        except AddressError as exc:
            if exc.reason != "VM_OFFLINE":
                raise AddressError("ADDRESS_CONFLICT") from None
        else:
            if current.ipv4 == guest.ipv4:
                raise AddressError("ADDRESS_CONFLICT")
    return tuple(proof for proof, _ in checks)


def inspect_address(
    binding: Binding, policy: AssetNetwork | None, settings: Any, db: Session
) -> Observation:
    start = utcnow()
    deadline = time.monotonic() + 6.5
    try:
        source = active_source(settings.registration_source_json, settings.registration_enabled)
        if not source.permits(binding.node, binding.vm_id, binding.connection):
            raise AddressError("IDENTITY_CHANGED")
        identity = expected_identity(policy, binding)
        guest = lookup(settings, binding.node, binding.vm_id, identity, deadline)
        if identity and policy and subnet(guest.ipv4) != policy.subnet:
            raise AddressError("ADDRESS_INVALID")
        rpc = OnboardingRpcClient(settings)
        target = (binding.instance_id, binding.connection, binding.node, binding.vm_id, guest.ipv4)
        result, peers = rpc.network(*target, deadline=deadline)
        if result == "ADDRESS_INVALID":
            raise AddressError(result)
        proofs = _verify_peers(db, binding, guest, peers, settings, source, deadline)
        if peers:
            result, _ = rpc.network(*target, peers, deadline=deadline)
        if time.monotonic() >= deadline:
            raise AddressError("PVE_UNAVAILABLE")
        if result != "READY":
            raise AddressError(result)
        return Observation(start, guest, None, proofs)
    except (OnboardingRpcError, SourceError):
        return Observation(start, None, "PVE_UNAVAILABLE")
    except AddressError as exc:
        return Observation(start, None, exc.reason)


def network_state(reason: str | None) -> str:
    return {
        None: "READY",
        "VM_OFFLINE": "OFFLINE",
        "AGENT_UNAVAILABLE": "WAIT_AGENT",
        "DHCP_PENDING": "WAIT_DHCP",
        "RDP_NOT_READY": "WAIT_RDP",
        "ADDRESS_CONFLICT": "CONFLICT",
        "IDENTITY_CHANGED": "CONFLICT",
        "RETRY_PAUSED": "PAUSED",
    }.get(reason, "UNAVAILABLE")


def state_for(row: AssetNetwork, asset: WorkspaceInstance) -> str:
    if row.mode == "MANUAL":
        return "MANUAL"
    if not Binding.of(asset).matches(row):
        return "CONFLICT"
    if row.failures >= 3:
        return "PAUSED"
    if asset.proxmox_status == ProxmoxStatus.STOPPED:
        return "OFFLINE"
    if not row.reason and (
        not row.observed_at or row.observed_at < utcnow() - timedelta(minutes=5)
    ):
        return "STALE"
    return network_state(row.reason)


def audit(db: Session, key: UUID, action: str, actor: UUID | None = None, **fields: Any) -> None:
    db.add(
        AuditLog(
            actor_user_id=actor,
            action=action,
            object_type="WORKSPACE_INSTANCE",
            object_id=key,
            result="FAILURE" if fields.get("reason") else "SUCCESS",
            change_summary=fields,
        )
    )


def conflict(
    db: Session, instance_id: UUID, guest: GuestAddress, proofs: tuple[PeerProof, ...] = ()
) -> bool:
    from app.workspaces.onboarding import _activity_reason

    verified = {p.binding.instance_id: p for p in proofs}
    others = db.scalars(
        select(AssetNetwork)
        .where(
            AssetNetwork.instance_id != instance_id,
            AssetNetwork.mode == "AUTO",
            (AssetNetwork.ipv4 == guest.ipv4)
            | (AssetNetwork.vm_uuid == guest.uuid)
            | (AssetNetwork.mac == guest.mac)
            | AssetNetwork.instance_id.in_(list(verified)),
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).all()
    if len(others) != len(verified):
        return True
    for row in others:
        proof = verified.get(row.instance_id)
        asset = db.get(
            WorkspaceInstance, row.instance_id, with_for_update=True, populate_existing=True
        )
        if (
            not proof
            or not asset
            or Binding.of(asset) != proof.binding
            or not proof.binding.matches(row)
            or row.vm_uuid == guest.uuid
            or row.mac == guest.mac
            or row.reservation
            or row.revision != proof.revision
            or row.observed_at != proof.observed_at
            or _activity_reason(db, row.instance_id)
        ):
            return True
    return False


def record(
    db: Session, policy: AssetNetwork, obs: Observation, *, actor: UUID | None = None
) -> str | None:
    if policy.observed_at and policy.observed_at > obs.at:
        return "IDENTITY_CHANGED"
    guest, problem = obs.guest, obs.reason
    if guest and conflict(db, policy.instance_id, guest, obs.proofs):
        guest, problem = None, "ADDRESS_CONFLICT"
    previous = policy.reason
    policy.reason, policy.observed_at = problem, obs.at
    policy.agent_enabled = (
        None if problem in {"PVE_UNAVAILABLE", "IDENTITY_CHANGED"} else problem != "AGENT_DISABLED"
    )
    if guest:
        if policy.ipv4 != guest.ipv4:
            audit(
                db,
                policy.instance_id,
                "VM_NETWORK_ADDRESS_CHANGED",
                actor,
                previous=policy.ipv4,
                current=guest.ipv4,
            )
        policy.ipv4 = guest.ipv4
        policy.retry_at = policy.cooldown_until = None
        policy.failures = 0
    if previous != problem:
        audit(db, policy.instance_id, "VM_NETWORK_STATUS_CHANGED", actor, reason=problem)
    return problem


def blocked(
    row: AssetNetwork | None, asset: WorkspaceInstance, request: UUID | None, now: datetime
) -> bool:
    if not row or row.mode == "MANUAL":
        return False
    return bool(
        row.mode != "AUTO"
        or not Binding.of(asset).matches(row)
        or (row.reservation and row.reservation != request)
        or row.failures >= 3
        or (row.cooldown_until and row.cooldown_until > now)
        or row.reason
        in ("IDENTITY_CHANGED", "ADDRESS_CONFLICT", "ADDRESS_INVALID", "AGENT_DISABLED")
    )


def resolve_for_open(session: Session, instance_id: UUID) -> str | None:
    from app.workspaces.onboarding import assert_new_activity_allowed

    asset = session.get(WorkspaceInstance, instance_id)
    policy = session.get(AssetNetwork, instance_id)
    if not asset:
        raise AppError("RDP_ENDPOINT_UNAVAILABLE", "Asset unavailable", 409)
    if not policy or policy.mode == "MANUAL":
        return None
    binding, revision = Binding.of(asset), policy.revision
    session.expunge(policy)
    session.rollback()
    obs = inspect_address(binding, policy, get_settings(), session)
    assert_new_activity_allowed(session, target_instance_id=instance_id)
    asset = session.get(
        WorkspaceInstance, instance_id, with_for_update=True, populate_existing=True
    )
    row = session.get(AssetNetwork, instance_id, with_for_update=True, populate_existing=True)
    if (
        not row
        or not asset
        or Binding.of(asset) != binding
        or row.revision != revision
        or row.mode != "AUTO"
        or row.failures >= 3
        or not binding.matches(row)
    ):
        raise AppError("RDP_ENDPOINT_UNAVAILABLE", "Address binding changed", 409)
    problem = record(session, row, obs)
    if problem or not obs.guest:
        session.commit()
        raise AppError("RDP_ENDPOINT_UNAVAILABLE", "Verified address unavailable", 409)
    return obs.guest.ipv4


def observe_power_address(factory: Any, provider: Any, target: Any) -> str | None:
    from app.proxmox.power import PowerError

    with factory() as db:
        policy = db.get(AssetNetwork, target.instance_id)
        if not policy or policy.mode == "MANUAL":
            return None
        db.expunge(policy)
    binding = Binding(target.instance_id, target.connection_id, target.node, target.vm_id)
    try:
        expected = expected_identity(policy, binding)
        if not expected or str(expected[0]) != str(target.vm_uuid):
            raise AddressError("IDENTITY_CHANGED")
        guest = observe(
            lambda path: provider._call(target, f"qemu/{target.vm_id}/{path}"),
            target.vm_id,
            expected,
        )
        with factory() as db:
            if subnet(guest.ipv4) != policy.subnet or conflict(db, target.instance_id, guest):
                raise AddressError("ADDRESS_CONFLICT")
        return guest.ipv4
    except AddressError as exc:
        raise PowerError("POWER_" + exc.reason) from None
