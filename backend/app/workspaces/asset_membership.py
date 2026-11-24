"""Resolve the environment's effective asset membership independently of storage ownership."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    RemoteEnvironment,
    RemoteEnvironmentAsset,
    WorkspaceInstance,
    WorkspacePolicy,
)


def asset_is_member(
    session: Session,
    environment: RemoteEnvironment,
    instance: WorkspaceInstance,
    *,
    for_update: bool = False,
) -> bool:
    if environment.asset_list_enabled:
        query = select(RemoteEnvironmentAsset.workspace_instance_id).where(
            RemoteEnvironmentAsset.remote_environment_id == environment.id,
            RemoteEnvironmentAsset.workspace_instance_id == instance.id,
        )
        if for_update:
            query = query.with_for_update(read=True)
        return session.scalar(query) is not None

    if environment.workspace_policy == WorkspacePolicy.DEDICATED:
        return instance.dedicated_environment_id == environment.id and instance.pool_id is None
    return bool(
        environment.workspace_pool_id is not None
        and instance.pool_id == environment.workspace_pool_id
        and instance.dedicated_environment_id is None
    )


def modern_environment_ids(
    session: Session, instance_id: UUID, *, for_update: bool = False
) -> tuple[UUID, ...]:
    query = (
        select(RemoteEnvironmentAsset.remote_environment_id)
        .where(RemoteEnvironmentAsset.workspace_instance_id == instance_id)
        .order_by(RemoteEnvironmentAsset.remote_environment_id)
    )
    if for_update:
        query = query.with_for_update(read=True)
    return tuple(session.scalars(query))
