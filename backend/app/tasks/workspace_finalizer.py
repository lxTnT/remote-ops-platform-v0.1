"""Resume durable workspace operations using the API's current admission and file configuration."""

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.core.config import Settings
from app.db.models import (
    VmSnapshotOperation,
    WorkspaceLease,
    WorkspaceLeaseAcquisition,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.proxmox.provider import HttpProxmoxProvider, ProxmoxProvider
from app.workspaces.network import NetworkWait
from app.workspaces.network_wait import recover_one
from app.workspaces.service import (
    fail_wake_acquisition,
    finalize_registered_release,
    finalize_wake_acquisition,
    registered_release_requires_api,
)
from app.workspaces.vm_power import VmPowerControl
from app.workspaces.vm_snapshots import change_snapshot, snapshot_asset, snapshot_operation
from app.workspaces.wake_request import STARTING

logger = logging.getLogger(__name__)


class WorkspaceFinalizer:
    """Each continuation rechecks the original operation under its own locks."""

    def __init__(
        self, factory: sessionmaker[Session], settings: Settings, provider: ProxmoxProvider
    ):
        self.factory = factory
        self.settings = settings
        self.provider = provider
        self.release_after: UUID | None = None
        self.wake_after: UUID | None = None

    def finish_wakes(self, stop: threading.Event) -> None:
        identifier = WorkspaceLeaseAcquisition.id
        query = (
            select(identifier, VmPowerControl.phase, NetworkWait.cold)
            .outerjoin(VmPowerControl, VmPowerControl.wake_request_id == identifier)
            .outerjoin(NetworkWait, NetworkWait.request_id == identifier)
            .where(
                or_(
                    VmPowerControl.phase == "READY",
                    NetworkWait.cold.is_(False),
                    WorkspaceLeaseAcquisition.created_at <= utcnow() - timedelta(minutes=1),
                ),
                WorkspaceLeaseAcquisition.result_error_code == STARTING,
                WorkspaceLeaseAcquisition.lease_id.is_(None),
            )
        )
        if self.wake_after is not None:
            query = query.where(identifier > self.wake_after)
        limit = self.settings.workspace_release_finalize_batch_size
        with self.factory() as session:
            ids = session.execute(query.order_by(identifier).limit(limit)).all()

        def resume(item: tuple[UUID, str | None, bool | None]) -> None:
            request_id, phase, cold = item
            if stop.is_set():
                return
            try:
                with self.factory() as session:
                    if phase == "READY" or cold is False:
                        finalize_wake_acquisition(session, request_id)
                    else:
                        fail_wake_acquisition(session, request_id, expired_only=True)
            except Exception:
                # Keep SQL parameters and file paths out of logs.
                logger.warning("API wake finalization deferred for %s", request_id)

        if ids:
            # IO happens outside DB locks. Bound parallelism on bursts of cold starts.
            self.wake_after = ids[-1][0]
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="wake") as workers:
                list(workers.map(resume, (tuple(row) for row in ids)))
        if len(ids) < limit:
            self.wake_after = None

    def recover_network(self, stop: threading.Event) -> None:
        if not stop.is_set():
            with self.factory() as session:
                recover_one(session)

    def finish_releases(self, stop: threading.Event) -> None:
        identifier = WorkspaceLease.id
        query = select(identifier).where(
            WorkspaceLease.status == WorkspaceLeaseStatus.RELEASING,
            registered_release_requires_api(),
        )
        if self.release_after is not None:
            query = query.where(identifier > self.release_after)
        limit = self.settings.workspace_release_finalize_batch_size
        with self.factory() as session:
            ids = session.scalars(query.order_by(identifier).limit(limit)).all()
        deadline = time.monotonic() + self.settings.proxmox_refresh_budget_seconds
        for lease_id in ids:
            if stop.is_set() or time.monotonic() >= deadline:
                return
            self.release_after = lease_id
            try:
                with self.factory() as session:
                    if finalize_registered_release(
                        session,
                        lease_id,
                        settings=self.settings,
                        proxmox_provider=self.provider,
                        proxmox_refresh_deadline=deadline,
                    ):
                        logger.info("API finalized registered workspace release %s", lease_id)
            except AppError:
                # Its disconnect, revocation or transfer witness can still be in flight.
                continue
            except Exception:
                logger.warning("API release finalization deferred for %s", lease_id)
        if len(ids) < limit:
            self.release_after = None

    def expire_snapshot_queue(self, stop: threading.Event) -> None:
        # A target can be removed altogether. Only an unissued reservation may
        # expire without receiving a positive PVE completion.
        deadline = utcnow() - timedelta(minutes=3)
        with self.factory() as session:
            rows = session.execute(
                select(VmSnapshotOperation.id, VmSnapshotOperation.instance_id)
                .where(
                    VmSnapshotOperation.active_instance_id.is_not(None),
                    VmSnapshotOperation.state == "QUEUED",
                    VmSnapshotOperation.created_at <= deadline,
                )
                .order_by(VmSnapshotOperation.created_at)
                .limit(self.settings.workspace_release_finalize_batch_size)
            ).all()
        for op_id, asset_id in rows:
            if stop.is_set():
                return
            with self.factory.begin() as session:
                snapshot_asset(session, asset_id, lock=True)
                op = snapshot_operation(session, asset_id, lock=True)
                if op and op.id == op_id and op.state == "QUEUED" and op.created_at <= deadline:
                    change_snapshot(session, op, "FAILED", "SNAPSHOT_QUEUE_EXPIRED")

    def run(self, stop: threading.Event, *, network: bool = False) -> None:
        tasks = (
            (self.finish_wakes, self.recover_network)
            if network
            else (self.finish_releases, self.expire_snapshot_queue)
        )
        while not stop.is_set():
            for finish in tasks:
                if stop.is_set():
                    return
                try:
                    finish(stop)
                except Exception:
                    logger.warning(
                        "API workspace finalization queue unavailable: %s", finish.__name__
                    )
            stop.wait(1 if network else 2)


def workspace_lifespan(
    factory: sessionmaker[Session], settings: Settings
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        stop = threading.Event()
        finalizer = WorkspaceFinalizer(factory, settings, HttpProxmoxProvider(settings))
        task = asyncio.create_task(asyncio.to_thread(finalizer.run, stop))
        network_task = asyncio.create_task(asyncio.to_thread(finalizer.run, stop, network=True))
        try:
            yield
        finally:
            stop.set()
            await asyncio.gather(task, network_task)

    return lifespan
