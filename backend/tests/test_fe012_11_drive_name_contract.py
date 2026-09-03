from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.workspaces import GuacamoleAuthorizeResponse, GuacamoleTransferPolicyResponse
from app.workspaces.file_transfer import FileTransferService


def test_production_policy_emits_the_approved_ascii_drive_name() -> None:
    lease = SimpleNamespace(
        file_upload_enabled=True,
        file_download_enabled=True,
        transfer_directory_name="0123456789abcdef0123456789abcdef",
    )

    policy = FileTransferService.policy_for_lease(lease)

    assert policy["drive_name"] == "RemoteOps-Files"


@pytest.mark.parametrize(
    ("upload", "download", "label"),
    [
        (False, False, "NO_FILE"),
        (True, False, "UPLOAD_ONLY"),
        (False, True, "DOWNLOAD_ONLY"),
        (True, True, "BOTH"),
    ],
)
def test_production_policy_preserves_direction_and_opaque_path(
    upload: bool, download: bool, label: str
) -> None:
    directory_name = "0123456789abcdef0123456789abcdef"
    lease = SimpleNamespace(
        file_upload_enabled=upload,
        file_download_enabled=download,
        transfer_directory_name=directory_name if upload or download else None,
    )

    policy = FileTransferService.policy_for_lease(lease)

    assert policy["label"] == label
    assert policy["upload_enabled"] is upload
    assert policy["download_enabled"] is download
    assert policy["drive_name"] == "RemoteOps-Files"
    assert policy["drive_path"] == (f"/transfer/{directory_name}" if upload or download else None)
    assert policy["create_drive_path"] is True


def _authorize_response(drive_name: str) -> GuacamoleAuthorizeResponse:
    now = "2030-01-01T00:00:00Z"
    return GuacamoleAuthorizeResponse(
        authorization_id=uuid4(),
        lease_id=uuid4(),
        launch_reference="launch-redacted",
        operation="INITIAL_REDEEM",
        lease_status="LEASED",
        expires_at=now,
        connected_expires_at=now,
        claim_expires_at=now,
        file_upload_enabled=True,
        file_download_enabled=True,
        file_transfer_label="BOTH",
        file_transfer_drive_name=drive_name,
        file_transfer_drive_path="/transfer/0123456789abcdef0123456789abcdef",
        file_transfer_create_drive_path=True,
        file_transfer_kill_switch_enabled=False,
    )


def _policy_response(drive_name: str) -> GuacamoleTransferPolicyResponse:
    return GuacamoleTransferPolicyResponse(
        file_upload_enabled=True,
        file_download_enabled=True,
        file_transfer_label="BOTH",
        file_transfer_drive_name=drive_name,
        file_transfer_drive_path="/transfer/0123456789abcdef0123456789abcdef",
        file_transfer_create_drive_path=True,
        file_transfer_kill_switch_enabled=False,
    )


@pytest.mark.parametrize(
    "drive_name",
    ["RemoteOps 文件中转", "", "RemoteOps-Files\n", "Other-Drive"],
)
def test_backend_guacamole_contract_rejects_unapproved_drive_names(drive_name: str) -> None:
    with pytest.raises(ValueError):
        _authorize_response(drive_name)
    with pytest.raises(ValueError):
        _policy_response(drive_name)
