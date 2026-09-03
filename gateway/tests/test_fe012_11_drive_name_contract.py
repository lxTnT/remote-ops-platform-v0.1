from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas import (
    AuthorizeResponse,
    ExtensionRedeemResponse,
    Operation,
    TransferPolicyResponse,
)
from app.service import ExtensionRedeem


def test_gateway_production_contract_uses_the_approved_ascii_drive_name() -> None:
    now = datetime.now(timezone.utc) + timedelta(minutes=5)
    authorize = AuthorizeResponse(
        authorization_id=uuid4(),
        lease_id=uuid4(),
        launch_reference="launch-redacted",
        operation=Operation.INITIAL_REDEEM,
        lease_status="LEASED",
        expires_at=now,
        connected_expires_at=now,
        claim_expires_at=now,
    )
    redeem = ExtensionRedeemResponse(
        connection_id="connection-redacted",
        lease_id=uuid4(),
        launch_reference="launch-redacted",
        operation=Operation.INITIAL_REDEEM,
        expires_at=now,
    )
    service_result = ExtensionRedeem(
        connection_id="connection-redacted",
        lease_id=uuid4(),
        launch_reference="launch-redacted",
        operation=Operation.INITIAL_REDEEM,
        expires_at=now,
    )

    assert authorize.file_transfer_drive_name == "RemoteOps-Files"
    assert redeem.file_transfer_drive_name == "RemoteOps-Files"
    assert service_result.file_transfer_drive_name == "RemoteOps-Files"


@pytest.mark.parametrize(
    "drive_name",
    ["RemoteOps 文件中转", "", "RemoteOps-Files\n", "Other-Drive"],
)
def test_gateway_production_contract_rejects_unapproved_drive_names(drive_name: str) -> None:
    with pytest.raises(ValidationError):
        TransferPolicyResponse(
            file_upload_enabled=True,
            file_download_enabled=True,
            file_transfer_label="BOTH",
            file_transfer_drive_name=drive_name,
            file_transfer_drive_path="/transfer/0123456789abcdef0123456789abcdef",
            file_transfer_create_drive_path=True,
            file_transfer_kill_switch_enabled=False,
        )
