from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.poc.fe012_04_file_transfer import (
    Direction,
    EventKind,
    LeaseDirectoryAllocator,
    LeaseDrivePolicy,
    LeaseRedeem,
    TransferController,
    TransferRejected,
    apply_lease_drive_policy,
)

LEASE_PATH = "/transfer/0123456789abcdef0123456789abcdef"


class Audit:
    def __init__(self, accepted: bool = True) -> None:
        self.accepted = accepted
        self.events = []

    def record(self, event):  # type: ignore[no-untyped-def]
        self.events.append(event)
        return self.accepted


class ExactEvents:
    is_exact = True

    def __init__(self) -> None:
        self.events = []

    def emit(self, event):  # type: ignore[no-untyped-def]
        self.events.append(event)


class WatcherApproximation:
    is_exact = False

    def emit(self, event):  # type: ignore[no-untyped-def]
        raise AssertionError("watcher must never be called")


def policy(*, upload: bool = True, download: bool = False) -> LeaseDrivePolicy:
    return LeaseDrivePolicy(
        upload_enabled=upload,
        download_enabled=download,
        drive_name="RemoteOps 文件中转",
        drive_path=LEASE_PATH,
    )


def controller(
    *,
    upload: bool = True,
    download: bool = False,
    audit: Audit | None = None,
    events: object | None = None,
    global_enabled: bool = True,
) -> tuple[TransferController, Audit, ExactEvents]:
    audit_sink = audit or Audit()
    event_sink = events or ExactEvents()
    return (
        TransferController(
            lease_id="lease-redacted",
            operator_id="operator-redacted",
            policy=policy(upload=upload, download=download),
            audit=audit_sink,
            event_source=event_sink,  # type: ignore[arg-type]
            global_enabled=global_enabled,
        ),
        audit_sink,
        event_sink,  # type: ignore[return-value]
    )


def test_redeem_applies_all_lease_drive_parameters_without_browser_target_data() -> None:
    base = {"protocol": "rdp", "hostname": "target.invalid", "username": "server-only"}
    result = apply_lease_drive_policy(base, policy(upload=True, download=False))

    assert result["enable-drive"] == "true"
    assert result["disable-upload"] == "false"
    assert result["disable-download"] == "true"
    assert result["drive-name"] == "RemoteOps 文件中转"
    assert result["drive-path"] == LEASE_PATH
    assert result["create-drive-path"] == "true"

    redeem = LeaseRedeem(
        connection_id="connection-redacted",
        lease_id="lease-redacted",
        launch_reference="launch-redacted",
        operation="INITIAL_REDEEM",
        expires_at="2030-01-01T00:00:00Z",
        policy=policy(),
    )
    browser = redeem.browser_handoff_payload()
    assert browser == {"location": "/v1/browser/handoff"}
    assert "hostname" not in browser
    assert "drive-path" not in browser
    assert "catalog_digest" not in browser


def test_disabled_direction_and_one_per_direction_are_fail_closed() -> None:
    transfer, _audit, _events = controller(upload=True, download=False)
    transfer.start(
        transfer_id="upload-1", direction=Direction.UPLOAD, extension="txt", file_name="a.txt"
    )
    with pytest.raises(TransferRejected, match="DIRECTION_CONCURRENCY_LIMIT"):
        transfer.start(
            transfer_id="upload-2", direction=Direction.UPLOAD, extension="txt", file_name="b.txt"
        )
    with pytest.raises(TransferRejected, match="DOWNLOAD_DISABLED"):
        transfer.start(
            transfer_id="download-1",
            direction=Direction.DOWNLOAD,
            extension="txt",
            file_name="c.txt",
        )


def test_global_cancel_emits_exact_cancel_and_does_not_close_rdp() -> None:
    transfer, audit, events = controller(upload=True, download=True)
    transfer.start(
        transfer_id="upload-1", direction=Direction.UPLOAD, extension="txt", file_name="a.txt"
    )
    transfer.start(
        transfer_id="download-1",
        direction=Direction.DOWNLOAD,
        extension="txt",
        file_name="b.txt",
    )

    assert transfer.cancel_all(extension="txt", file_name="cancel-marker.txt") == 2
    assert transfer.active == {}
    assert [event.kind for event in events.events] == [
        EventKind.START,
        EventKind.START,
        EventKind.CANCEL,
        EventKind.CANCEL,
    ]
    assert all(event.kind in {EventKind.START, EventKind.CANCEL} for event in audit.events)


def test_start_audit_failure_rejects_before_active_state() -> None:
    transfer, audit, events = controller(audit=Audit(accepted=False))

    with pytest.raises(TransferRejected, match="AUDIT_START_PERSISTENCE_FAILED"):
        transfer.start(
            transfer_id="upload-1", direction=Direction.UPLOAD, extension="txt", file_name="a.txt"
        )

    assert transfer.active == {}
    assert events.events == []
    assert len(audit.events) == 1


def test_watcher_approximation_and_missing_source_fail_closed() -> None:
    transfer, _audit, _events = controller(events=WatcherApproximation())
    with pytest.raises(TransferRejected, match="EXACT_EVENT_SOURCE_UNAVAILABLE"):
        transfer.start(
            transfer_id="upload-1", direction=Direction.UPLOAD, extension="txt", file_name="a.txt"
        )

    transfer = TransferController(
        lease_id="lease-redacted",
        operator_id="operator-redacted",
        policy=policy(),
        audit=Audit(),
        event_source=None,
    )
    with pytest.raises(TransferRejected, match="EXACT_EVENT_SOURCE_UNAVAILABLE"):
        transfer.start(
            transfer_id="upload-2", direction=Direction.UPLOAD, extension="txt", file_name="b.txt"
        )


def test_start_and_complete_emit_exact_events_and_digest_original_name() -> None:
    transfer, _audit, events = controller()
    transfer.start(
        transfer_id="upload-1", direction=Direction.UPLOAD, extension="txt", file_name="secret.txt"
    )
    transfer.complete(
        direction=Direction.UPLOAD,
        transfer_id="upload-1",
        byte_count=7,
        extension="txt",
        file_name="secret.txt",
    )

    assert [event.kind for event in events.events] == [EventKind.START, EventKind.COMPLETE]
    assert all(event.file_name_digest != "secret.txt" for event in events.events)
    assert events.events[-1].byte_count == 7


@pytest.mark.parametrize(
    "usage,free,reason",
    [(0.80, 100, "TRANSFER_VOLUME_THRESHOLD"), (0.1, 19, "HOST_DISK_THRESHOLD")],
)
def test_disk_thresholds_refuse_new_transfer(usage: float, free: int, reason: str) -> None:
    event_sink = ExactEvents()
    transfer = TransferController(
        lease_id="lease-redacted",
        operator_id="operator-redacted",
        policy=policy(),
        audit=Audit(),
        event_source=event_sink,
        volume_usage_ratio=usage,
        host_free_bytes=free,
    )
    with pytest.raises(TransferRejected, match=reason):
        transfer.start(
            transfer_id="upload-1", direction=Direction.UPLOAD, extension="txt", file_name="a.txt"
        )


def test_lease_directory_is_random_isolated_and_exact_cleanup(tmp_path: Path) -> None:
    root = tmp_path / "transfer"
    root.mkdir()
    allocator = LeaseDirectoryAllocator(root)
    first = allocator.allocate()
    second = allocator.allocate()

    assert first.parent == root
    assert second.parent == root
    assert first != second
    assert "lease-redacted" not in first.name
    assert "operator-redacted" not in first.name
    if os.name == "posix":
        assert first.stat().st_mode & 0o777 == 0o750

    allocator.cleanup(first)
    assert not first.exists()
    assert second.is_dir()


def test_lease_allocator_rejects_transfer_root_replacement(tmp_path: Path) -> None:
    root = tmp_path / "transfer"
    root.mkdir()
    allocator = LeaseDirectoryAllocator(root)
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "0123456789abcdef0123456789abcdef").mkdir()
    root.rename(tmp_path / "old-transfer")
    replacement.rename(root)

    with pytest.raises(TransferRejected, match="LEASE_DIRECTORY_ROOT_REPLACED"):
        allocator.allocate()
