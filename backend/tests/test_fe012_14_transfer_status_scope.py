from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

from fastapi import Response
from pytest import MonkeyPatch
from sqlalchemy.orm import Session

from app.api import workspaces
from app.db.models import FileTransferSetting, WorkspaceLeaseStatus
from app.workspaces.file_transfer import GLOBAL_SETTING_ID


class _SettingsSession:
    def __init__(self, setting: FileTransferSetting | None) -> None:
        self._setting = setting

    def get(self, model: type[object], object_id: Any) -> FileTransferSetting | None:
        assert model is FileTransferSetting
        assert object_id == GLOBAL_SETTING_ID
        return self._setting


def _status_context(*, upload: bool, download: bool) -> SimpleNamespace:
    return SimpleNamespace(
        lease=SimpleNamespace(
            file_upload_enabled=upload,
            file_download_enabled=download,
            status=WorkspaceLeaseStatus.IN_USE,
        )
    )


def _call_status(
    monkeypatch: MonkeyPatch,
    context: SimpleNamespace,
    setting: FileTransferSetting,
) -> workspaces.GuacamoleTransferStatusResponse:
    def resolved_context(*args: object, **kwargs: object) -> SimpleNamespace:
        del args, kwargs
        return context

    monkeypatch.setattr(
        workspaces, "resolve_transfer_launch_context", resolved_context
    )
    payload = workspaces.GuacamoleTransferPolicyRequest(
        lease_id=uuid.uuid4(), launch_reference="remote-launch:test"
    )
    return workspaces.guacamole_transfer_status(
        payload, Response(), cast(Session, _SettingsSession(setting))
    )


def test_healthy_enabled_lease_status_is_global_recovery_proof(
    monkeypatch: MonkeyPatch,
) -> None:
    result = _call_status(
        monkeypatch,
        _status_context(upload=True, download=False),
        FileTransferSetting(id="global", kill_switch_enabled=False, state_version=7),
    )

    assert result.scope == "GLOBAL"
    assert result.kill_switch_enabled is False
    assert result.lease_transfer_allowed is True
    assert result.state_version == 7


def test_lease_only_disabled_status_remains_lease_scoped(monkeypatch: MonkeyPatch) -> None:
    result = _call_status(
        monkeypatch,
        _status_context(upload=False, download=False),
        FileTransferSetting(id="global", kill_switch_enabled=False, state_version=7),
    )

    assert result.scope == "LEASE"
    assert result.lease_transfer_allowed is False
    assert result.reason_code == "FILE_TRANSFER_NOT_ENABLED"


def test_global_kill_switch_status_remains_global_and_denied(
    monkeypatch: MonkeyPatch,
) -> None:
    result = _call_status(
        monkeypatch,
        _status_context(upload=True, download=True),
        FileTransferSetting(id="global", kill_switch_enabled=True, state_version=8),
    )

    assert result.scope == "GLOBAL"
    assert result.kill_switch_enabled is True
    assert result.lease_transfer_allowed is False
    assert result.reason_code == "GLOBAL_TRANSFER_DISABLED"
