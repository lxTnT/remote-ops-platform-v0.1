"""Resume durable workspace operations using the API's current admission and file configuration."""

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.core.config import Settings
from app.db.models import WorkspaceLease, WorkspaceLeaseAcquisition, WorkspaceLeaseStatus
from app.proxmox.provider import HttpProxmoxProvider, ProxmoxProvider
from app.workspaces.service import (
    finalize_registered_release,
    finalize_wake_acquisition,
    registered_release_requires_api,
)
from app.workspaces.vm_power import VmPowerControl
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
            select(identifier)
            .join(VmPowerControl, VmPowerControl.wake_request_id == identifier)
            .where(
                VmPowerControl.phase == "READY",
                WorkspaceLeaseAcquisition.result_error_code == STARTING,
                WorkspaceLeaseAcquisition.lease_id.is_(None),
            )
        )
        if self.wake_after is not None:
            query = query.where(identifier > self.wake_after)
        limit = self.settings.workspace_release_finalize_batch_size
        with self.factory() as session:
            ids = session.scalars(query.order_by(identifier).limit(limit)).all()
        for request_id in ids:
            if stop.is_set():
                return
            self.wake_after = request_id
            try:
                with self.factory() as session:
                    finalize_wake_acquisition(session, request_id)
            except Exception:
                # Keep SQL parameters and file paths out of logs.
                logger.warning("API wake finalization deferred for %s", request_id)
        if len(ids) < limit:
            self.wake_after = None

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

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            for finish in (self.finish_wakes, self.finish_releases):
                if stop.is_set():
                    return
                try:
                    finish(stop)
                except Exception:
                    logger.warning(
                        "API workspace finalization queue unavailable: %s", finish.__name__
                    )
            stop.wait(2)


def workspace_lifespan(
    factory: sessionmaker[Session], settings: Settings
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        stop = threading.Event()
        finalizer = WorkspaceFinalizer(factory, settings, HttpProxmoxProvider(settings))
        task = asyncio.create_task(asyncio.to_thread(finalizer.run, stop))
        try:
            yield
        finally:
            stop.set()
            await task

    return lifespan
