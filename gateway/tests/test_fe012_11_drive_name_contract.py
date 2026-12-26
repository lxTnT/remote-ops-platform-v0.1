from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from http.client import HTTPResponse
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from pydantic import AnyHttpUrl, SecretStr, ValidationError

from app.client import ControlClient
from app.config import Settings
from app.errors import GatewayError
from app.schemas import (
    AuthorizeResponse,
    ExtensionRedeemResponse,
    Operation,
    TransferPolicyResponse,
)
from app.service import ExtensionRedeem

APPROVED_DRIVE_NAME = "RemoteOps-Files"


def _test_settings() -> Settings:
    return Settings(
        database_url=SecretStr("mysql+pymysql://gateway:secret@mysql:3306/gateway"),
        api_base_url=AnyHttpUrl("https://api.test"),
        gateway_key=SecretStr("gateway-secret-test-01"),
        control_key=SecretStr("control-secret-test-02"),
        event_key=SecretStr("event-secret-test-03"),
    )


class _JsonResponse:
    def __init__(self, body: dict[str, object]) -> None:
        self._body = json.dumps(body, ensure_ascii=False).encode("utf-8")

    def __enter__(self) -> _JsonResponse:
        return self

    def __exit__(self, *args: object) -> None:
        del args

    def read(self, _limit: int) -> bytes:
        return self._body


def _client_for_body(body: dict[str, object]) -> ControlClient:
    def opener(*args: object, **kwargs: object) -> _JsonResponse:
        del args, kwargs
        return _JsonResponse(body)

    return ControlClient(_test_settings(), opener=cast(Callable[..., HTTPResponse], opener))


def _authorize_body() -> dict[str, object]:
    return {
        "authorization_id": "11111111-1111-4111-8111-111111111111",
        "lease_id": "22222222-2222-4222-8222-222222222222",
        "launch_reference": "remote-launch:redacted",
        "operation": "INITIAL_REDEEM",
        "lease_status": "LEASED",
        "expires_at": "2030-01-01T00:00:00Z",
        "connected_expires_at": "2030-01-01T01:00:00Z",
        "claim_expires_at": "2030-01-01T00:00:30Z",
        "file_upload_enabled": False,
        "file_download_enabled": False,
        "file_transfer_label": "NO_FILE",
        "file_transfer_drive_name": APPROVED_DRIVE_NAME,
        "file_transfer_drive_path": None,
        "file_transfer_create_drive_path": True,
        "file_transfer_kill_switch_enabled": True,
    }


def _transfer_policy_body() -> dict[str, object]:
    return {
        "file_upload_enabled": False,
        "file_download_enabled": False,
        "file_transfer_label": "NO_FILE",
        "file_transfer_drive_name": APPROVED_DRIVE_NAME,
        "file_transfer_drive_path": None,
        "file_transfer_create_drive_path": True,
        "file_transfer_kill_switch_enabled": True,
    }


def _break_drive_name(body: dict[str, object], variant: str) -> None:
    if variant == "missing":
        body.pop("file_transfer_drive_name")
    elif variant == "legacy":
        body["file_transfer_drive_name"] = "RemoteOps 文件中转"
    else:
        body["file_transfer_drive_name"] = variant


@pytest.mark.parametrize("variant", ["missing", "legacy", "Other-Drive", "RemoteOps-Files\n"])
def test_control_client_authorize_rejects_missing_or_unapproved_drive_name(
    variant: str,
) -> None:
    body = _authorize_body()
    _break_drive_name(body, variant)

    with pytest.raises(GatewayError) as error:
        _client_for_body(body).authorize(
            lease_id=uuid4(),
            launch_reference="remote-launch:redacted",
            redeem_attempt_id=uuid4(),
            operation=Operation.INITIAL_REDEEM,
        )

    assert error.value.code == "CONTROL_API_VERSION_MISMATCH"
    assert error.value.status_code == 503


@pytest.mark.parametrize("variant", ["missing", "legacy", "Other-Drive", "RemoteOps-Files\n"])
def test_control_client_transfer_policy_rejects_missing_or_unapproved_drive_name(
    variant: str,
) -> None:
    body = _transfer_policy_body()
    _break_drive_name(body, variant)

    with pytest.raises(GatewayError) as error:
        _client_for_body(body).transfer_policy(
            lease_id=uuid4(), launch_reference="remote-launch:redacted"
        )

    assert error.value.code == "CONTROL_API_VERSION_MISMATCH"
    assert error.value.status_code == 503


def _python_string_assignment(path: Path, name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if (
            isinstance(target, ast.Name)
            and target.id == name
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            return node.value.value
    raise AssertionError(f"{name} literal assignment not found in {path}")


def _java_string_assignment(path: Path, name: str) -> str:
    match = re.search(
        rf"static\s+final\s+String\s+{name}\s*=\s*\"([^\"]*)\"\s*;",
        path.read_text(encoding="utf-8"),
    )
    if match is None:
        raise AssertionError(f"{name} literal assignment not found in {path}")
    return match.group(1)


def test_backend_gateway_java_share_one_exact_ascii_drive_name_contract() -> None:
    repository = Path(__file__).resolve().parents[2]
    java_policy = (
        repository / "gateway/guacamole-extension/production/src/main/java/"
        "org/apache/guacamole/remoteops/LeaseDrivePolicy.java"
    )
    actual_values = (
        _python_string_assignment(
            repository / "backend/app/workspaces/file_transfer.py", "DRIVE_NAME"
        ),
        _python_string_assignment(
            repository / "gateway/app/schemas.py", "FILE_TRANSFER_DRIVE_NAME"
        ),
        _java_string_assignment(java_policy, "DEFAULT_DRIVE_NAME"),
    )

    assert actual_values == (APPROVED_DRIVE_NAME,) * 3
    assert APPROVED_DRIVE_NAME.isascii()
    assert all(
        candidate != APPROVED_DRIVE_NAME
        for candidate in ("RemoteOps 文件中转", "", "RemoteOps-Files\n", "Other-Drive")
    )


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
        endpoint_contract="live-v1",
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

    assert authorize.file_transfer_drive_name == APPROVED_DRIVE_NAME
    assert redeem.file_transfer_drive_name == APPROVED_DRIVE_NAME
    assert service_result.file_transfer_drive_name == APPROVED_DRIVE_NAME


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
