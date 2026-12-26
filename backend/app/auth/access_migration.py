"""Snapshot and preserve the legacy operator scope before enforcement is enabled."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.access_info_schema import ACCESS_INFO_REVISION
from app.api.sync import hospital_detail_visibility
from app.auth.admin_guard import lock_admin_guard
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    Hospital,
    User,
    UserRole,
    UserStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
)
from app.db.session import SessionLocal
from app.lease_allocation_schema import LEASE_ALLOCATION_REVISION
from app.vm_capacity_schema import CAPACITY_REVISION, NETWORK_REVISION

if TYPE_CHECKING:
    from app.db.models import AccessGroup

LEGACY_HEAD = "20261124_0029"
GRANTS_HEAD = "20261125_0030"
NAMED_RULES_HEAD = "20261204_0037"
NAMED_GRANT_HEADS = frozenset(
    {NAMED_RULES_HEAD, LEASE_ALLOCATION_REVISION, ACCESS_INFO_REVISION, CAPACITY_REVISION, NETWORK_REVISION}
)
GRANT_SCHEMA_HEADS = frozenset(
    {
        GRANTS_HEAD,
        "20261126_0031",
        "20261126_0032",
        "20261127_0033",
        "20261127_0034",
        "20261127_0035",
        "20261127_0036",
        *NAMED_GRANT_HEADS,
    }
)
GROUP_NAME = "迁移前运维访问范围"
GROUP_ID = uuid5(NAMESPACE_URL, "urn:remote-ops:legacy-hospital-access:v1")
ACTION = "HOSPITAL_ACCESS_BASELINE_IMPORTED"


class AccessMigrationBlocked(RuntimeError):
    """A stable stopping reason suitable for the release receipt."""


@dataclass(frozen=True)
class LegacyAccessSnapshot:
    user_ids: tuple[UUID, ...]
    hospital_ids: tuple[UUID, ...]

    @property
    def sha256(self) -> str:
        encoded = json.dumps(
            {
                "schema": "remote-ops-legacy-hospital-access-v1",
                "user_ids": [str(user) for user in self.user_ids],
                "hospital_ids": [str(hospital) for hospital in self.hospital_ids],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        return hashlib.sha256(encoded).hexdigest()

    def receipt(self) -> dict[str, str | int]:
        return {
            "snapshot_sha256": self.sha256,
            "operator_count": len(self.user_ids),
            "hospital_count": len(self.hospital_ids),
        }


def _schema(session: Session) -> str:
    heads = session.scalars(text("SELECT version_num FROM alembic_version")).all()
    if (
        len(heads) == 1
        and isinstance(heads[0], str)
        and (heads[0] == LEGACY_HEAD or heads[0] in GRANT_SCHEMA_HEADS)
    ):
        return heads[0]
    raise AccessMigrationBlocked("ACCESS_BASELINE_SCHEMA_UNSUPPORTED")


def read_legacy_scope(session: Session) -> LegacyAccessSnapshot:
    """Calculate the former directory scope without returning business identifiers to stdout."""

    users = session.scalars(
        select(User.id)
        .where(User.role == UserRole.OPERATOR, User.status == UserStatus.ACTIVE)
        .order_by(User.id)
    )
    hospitals = session.scalars(
        select(Hospital.id)
        .where(*hospital_detail_visibility(UserRole.OPERATOR))
        .order_by(Hospital.id)
    )
    return LegacyAccessSnapshot(tuple(users), tuple(hospitals))


def _configured_group_matches(
    session: Session, group: AccessGroup, snapshot: LegacyAccessSnapshot
) -> bool:
    from app.auth.hospital_access import access_group_name_key
    from app.db.models import AccessGroupMember, HospitalAccessGrant

    if not group.enabled or group.name_key != access_group_name_key(GROUP_NAME):
        return False
    users = tuple(
        session.scalars(
            select(AccessGroupMember.user_id)
            .where(AccessGroupMember.group_id == GROUP_ID)
            .order_by(AccessGroupMember.user_id)
        )
    )
    grants = session.execute(
        select(
            HospitalAccessGrant.hospital_id,
            HospitalAccessGrant.starts_at,
            HospitalAccessGrant.expires_at,
        )
        .where(HospitalAccessGrant.group_id == GROUP_ID)
        .order_by(HospitalAccessGrant.hospital_id)
    ).all()
    return users == snapshot.user_ids and [tuple(row) for row in grants] == [
        (hospital_id, None, None) for hospital_id in snapshot.hospital_ids
    ]


def apply_legacy_scope(session: Session, *, expected_snapshot: str) -> dict[str, str | int]:
    """Import exactly the previewed scope in a drained, pre-enforcement window."""

    lock_admin_guard(session)
    head = _schema(session)
    if head not in GRANT_SCHEMA_HEADS:
        raise AccessMigrationBlocked("ACCESS_BASELINE_MIGRATION_REQUIRED")
    from app.auth.hospital_access import access_group_name_key
    from app.db.models import AccessGroup, AccessGroupMember, HospitalAccessGrant

    settings = get_settings()
    if settings.hospital_access_enforced:
        raise AccessMigrationBlocked("ACCESS_BASELINE_ENFORCEMENT_ACTIVE")
    if settings.ldap_self_service_enabled:
        raise AccessMigrationBlocked("ACCESS_BASELINE_DOMAIN_SELF_SERVICE_ACTIVE")
    active = session.scalar(
        select(WorkspaceLease.id)
        .where(
            WorkspaceLease.status.in_(
                (
                    WorkspaceLeaseStatus.LEASED,
                    WorkspaceLeaseStatus.IN_USE,
                    WorkspaceLeaseStatus.DISCONNECTED,
                    WorkspaceLeaseStatus.RELEASING,
                )
            )
        )
        .limit(1)
        .with_for_update()
    )
    if active is not None:
        raise AccessMigrationBlocked("ACCESS_BASELINE_ACTIVITY_PRESENT")
    snapshot = read_legacy_scope(session)
    if snapshot.sha256 != expected_snapshot:
        raise AccessMigrationBlocked("ACCESS_BASELINE_SNAPSHOT_CHANGED")

    group = session.get(AccessGroup, GROUP_ID)
    if group is not None:
        if _configured_group_matches(session, group, snapshot):
            return {"status": "ALREADY_IMPORTED", **snapshot.receipt()}
        raise AccessMigrationBlocked("ACCESS_BASELINE_GROUP_CHANGED")
    key = access_group_name_key(GROUP_NAME)
    if session.scalar(select(AccessGroup.id).where(AccessGroup.name_key == key)) is not None:
        raise AccessMigrationBlocked("ACCESS_BASELINE_GROUP_NAME_CONFLICT")

    session.add(AccessGroup(id=GROUP_ID, name=GROUP_NAME, name_key=key, enabled=True))
    session.flush()
    session.add_all(
        AccessGroupMember(group_id=GROUP_ID, user_id=user) for user in snapshot.user_ids
    )
    if snapshot.hospital_ids:
        from app.auth.grant_rule_storage import default_rule_id

        grants = [
            {"group_id": GROUP_ID, "hospital_id": hospital} for hospital in snapshot.hospital_ids
        ]
        if head in NAMED_GRANT_HEADS:
            owner = default_rule_id(session, None, GROUP_ID, None, None)
            for grant in grants:
                grant["rule_id"] = owner
        # The input for pre-0037 schemas uses only the columns present at that head.
        session.execute(insert(HospitalAccessGrant), grants)
    session.add(
        AuditLog(
            action=ACTION,
            object_type="ACCESS_GROUP",
            object_id=GROUP_ID,
            result="SUCCESS",
            change_summary=snapshot.receipt(),
        )
    )
    session.commit()
    return {"status": "IMPORTED", **snapshot.receipt()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", metavar="SNAPSHOT_SHA256")
    args = parser.parse_args()
    if args.apply and not re.fullmatch(r"[a-f0-9]{64}", args.apply):
        parser.error("--apply requires the exact preview snapshot SHA-256")
    with SessionLocal() as session:
        try:
            if args.preview:
                if session.get_bind().dialect.name == "mysql":
                    session.execute(text("SET TRANSACTION READ ONLY"))
                result = {
                    "status": "PREVIEW",
                    "schema": _schema(session),
                    **read_legacy_scope(session).receipt(),
                }
            else:
                result = apply_legacy_scope(session, expected_snapshot=args.apply)
        except AccessMigrationBlocked as exc:
            print(json.dumps({"status": "BLOCKED", "code": str(exc)}))
            return 1
        except SQLAlchemyError:
            print(json.dumps({"status": "BLOCKED", "code": "ACCESS_BASELINE_STORAGE_UNAVAILABLE"}))
            return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
