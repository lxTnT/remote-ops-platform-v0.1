"""Lease-scoped admin search. Never substitute today's VM for a released lease."""

import re
from types import SimpleNamespace
from typing import Literal

from sqlalchemy import and_, case, or_, select, tuple_
from sqlalchemy.orm import Session

from app.db.models import (
    Hospital,
    LdapIdentityState,
    LocalCredential,
    RemoteEnvironment,
    User,
    WorkspaceInstance,
    WorkspaceLease,
)
from app.workspaces.bindings import lease_binding_snapshots

FieldName = Literal["user", "hospital", "environment", "asset"]


def hospital_match(text):
    return or_(
        Hospital.name.icontains(text, autoescape=True),
        Hospital.external_hospital_id.icontains(text, autoescape=True),
    )


def user_match(text):
    return or_(
        User.name.icontains(text, autoescape=True),
        User.id.in_(
            select(LocalCredential.user_id).where(
                LocalCredential.username.icontains(text, autoescape=True)
            )
        ),
        User.id.in_(
            select(LdapIdentityState.user_id).where(
                LdapIdentityState.login_name.icontains(text, autoescape=True)
            )
        ),
    )


def source():
    return (
        select()
        .select_from(WorkspaceLease)
        .join(WorkspaceInstance, WorkspaceInstance.id == WorkspaceLease.workspace_instance_id)
        .join(RemoteEnvironment, RemoteEnvironment.id == WorkspaceLease.remote_environment_id)
        .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
        .join(User, User.id == WorkspaceLease.user_id)
    )


def asset_columns(active):
    # Match the listing's current-occupancy fallback for pre-snapshot active leases only.
    live = WorkspaceLease.status.in_(active)
    return (
        case(
            (
                WorkspaceLease.allocated_proxmox_vm_id.is_not(None),
                WorkspaceLease.allocated_proxmox_vm_id,
            ),
            (live, WorkspaceInstance.proxmox_vm_id),
        ),
        case(
            (WorkspaceLease.allocated_proxmox_vm_id.is_not(None), WorkspaceLease.allocated_vm_name),
            (live, WorkspaceInstance.vm_name),
        ),
    )


def legacy_vms(session, conditions, active):
    """Use only the same validated, unambiguous rebind evidence as lease details."""
    cols = (
        WorkspaceLease.workspace_instance_id,
        WorkspaceLease.remote_environment_id,
        WorkspaceLease.release_binding_fingerprint,
    )
    query = (
        source()
        .with_only_columns(*cols)
        .where(
            *conditions,
            WorkspaceLease.allocated_proxmox_vm_id.is_(None),
            WorkspaceLease.status.not_in(active),
            WorkspaceLease.release_binding_fingerprint.is_not(None),
        )
        .distinct()
        .order_by(*cols)
    )
    result = {}
    offset = 0
    while rows := session.execute(query.limit(80).offset(offset)).all():
        batch = [
            SimpleNamespace(
                id=i,
                workspace_instance_id=instance,
                remote_environment_id=env,
                release_binding_fingerprint=fp,
            )
            for i, (instance, env, fp) in enumerate(rows)
        ]
        for index, binding in lease_binding_snapshots(session, batch).items():
            result[tuple(rows[index])] = binding["proxmox_vm_id"]
        offset += len(rows)
    return result


def vm_number(text):
    match = re.fullmatch(r"(?:vm\s*)?([0-9]{1,9})", text, re.I)
    return int(match[1]) if match else None


def add_search(session, conditions, active, *, hospital_name, environment_name, user_name, asset):
    if text := (hospital_name or "").strip():
        conditions.append(hospital_match(text))
    if text := (environment_name or "").strip():
        conditions.append(RemoteEnvironment.name.icontains(text, autoescape=True))
    if text := (user_name or "").strip():
        conditions.append(user_match(text))
    if text := (asset or "").strip():
        number = vm_number(text)
        vm, name = asset_columns(active)
        if number is None:
            conditions.append(name.icontains(text, autoescape=True))
            return
        matches = [
            key for key, value in legacy_vms(session, conditions, active).items() if value == number
        ]
        predicate = vm == number
        if matches:
            predicate = or_(
                predicate,
                and_(
                    vm.is_(None),
                    tuple_(
                        WorkspaceLease.workspace_instance_id,
                        WorkspaceLease.remote_environment_id,
                        WorkspaceLease.release_binding_fingerprint,
                    ).in_(matches),
                ),
            )
        conditions.append(predicate)


def options(session: Session, conditions, active, kind: FieldName, q: str, offset: int, limit: int):
    query = source().where(*conditions)
    if kind == "asset":
        vm, name = asset_columns(active)
        number = vm_number(q)
        query = query.with_only_columns(vm, name).where(vm.is_not(None))
        if q:
            query = query.where(
                vm == number if number is not None else name.icontains(q, autoescape=True)
            )
        assets = {}
        for key, label in session.execute(query.distinct().order_by(vm, name)):
            assets.setdefault(key, [])
            if label and label not in assets[key]:
                assets[key].append(label)
        if not q or number is not None:
            for key in legacy_vms(session, conditions, active).values():
                if number is None or number == key:
                    assets.setdefault(key, [])
        items = [
            dict(value=str(key), label=f"VM {key}", detail=" / ".join(assets[key][:3]))
            for key in sorted(assets)[offset : offset + limit + 1]
        ]
    else:
        if kind == "hospital":
            cols = (Hospital.id, Hospital.name, Hospital.external_hospital_id, Hospital.enabled)
            predicate = hospital_match(q)
        elif kind == "environment":
            cols = (
                RemoteEnvironment.id,
                RemoteEnvironment.name,
                Hospital.name,
                RemoteEnvironment.status,
            )
            predicate = RemoteEnvironment.name.icontains(q, autoescape=True)
        else:
            query = query.outerjoin(LocalCredential, LocalCredential.user_id == User.id).outerjoin(
                LdapIdentityState, LdapIdentityState.user_id == User.id
            )
            cols = (
                User.id,
                User.name,
                LocalCredential.username,
                LdapIdentityState.login_name,
                User.status,
            )
            predicate = user_match(q)
        if q:
            query = query.where(predicate)
        rows = session.execute(
            query.with_only_columns(*cols)
            .distinct()
            .order_by(cols[1], cols[0])
            .offset(offset)
            .limit(limit + 1)
        )
        items = []
        for key, label, *details, status in rows:
            if status is False or getattr(status, "value", None) == "DISABLED":
                details.append("已停用")
            items.append(
                dict(value=str(key), label=label, detail=" · ".join(x for x in details if x))
            )
    return {"items": items[:limit], "has_more": len(items) > limit}
