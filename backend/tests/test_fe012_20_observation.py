"""Focused shared Proxmox observation writer contract tests."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import ProxmoxStatus, WorkspaceInstance
from app.proxmox.provider import ProxmoxVmSnapshot
from app.proxmox.service import (
    ObservationTicket,
    binding_hash,
    complete_locked_observation,
    invalidate_observation_binding,
    provider_identity,
    reserve_locked_observation,
)


def _instance() -> WorkspaceInstance:
    return WorkspaceInstance(
        id=UUID("00000000-0000-0000-0000-000000000021"),
        dedicated_environment_id=UUID("00000000-0000-0000-0000-000000000022"),
        proxmox_node="redacted-node",
        proxmox_vm_id=21,
        vm_name="redacted-vm",
        guacamole_connection_id="redacted-connection",
    )


def test_binding_hash_changes_when_pve_identity_changes() -> None:
    instance = _instance()
    original = binding_hash(instance, provider_identity="provider-one")
    instance.proxmox_vm_id = 22
    assert binding_hash(instance, provider_identity="provider-one") != original


def test_binding_hash_includes_provider_identity() -> None:
    instance = _instance()
    assert binding_hash(instance, provider_identity="provider-one") != binding_hash(
        instance, provider_identity="provider-two"
    )


def test_provider_identity_hashes_source_without_token() -> None:
    first = SimpleNamespace(
        _settings=SimpleNamespace(
            proxmox_api_base_url="https://pve-one.example/api2/json",
            proxmox_api_token="secret-one",
        )
    )
    same_source = SimpleNamespace(
        _settings=SimpleNamespace(
            proxmox_api_base_url="https://pve-one.example/api2/json",
            proxmox_api_token="secret-two",
        )
    )
    other_source = SimpleNamespace(
        _settings=SimpleNamespace(
            proxmox_api_base_url="https://pve-two.example/api2/json",
            proxmox_api_token="secret-one",
        )
    )

    assert provider_identity(first) == provider_identity(same_source)
    assert provider_identity(first) != provider_identity(other_source)
    assert "secret-one" not in provider_identity(first)


def test_reserve_locked_observation_records_generation_and_deadline() -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)

    ticket = reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="fake-provider",
    )

    assert isinstance(ticket, ObservationTicket)
    assert ticket.generation == 1
    assert ticket.binding_hash == binding_hash(instance, provider_identity="fake-provider")
    assert instance.observation_binding_hash == ticket.binding_hash
    assert ticket.deadline_at == now + timedelta(seconds=8)
    assert instance.observation_generation == 1
    assert instance.observation_deadline_at == ticket.deadline_at
    assert instance.proxmox_refresh_claim_hash == ticket.claim_hash


def test_foreground_reservation_supersedes_background_without_claiming() -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)
    background = reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="provider-one",
    )
    foreground = reserve_locked_observation(
        instance,
        now=now + timedelta(seconds=1),
        timeout_seconds=8.0,
        trigger="ADMIN",
        monotonic_start=101.0,
        provider_identity="provider-one",
    )

    assert foreground.generation == background.generation + 1
    assert instance.proxmox_refresh_claim_hash == background.claim_hash


def test_binding_invalidation_fences_generation_and_clears_due_state() -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)
    reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="provider-one",
    )
    instance.proxmox_refresh_next_attempt_at = now + timedelta(minutes=5)
    invalidate_observation_binding(instance)

    assert instance.observation_generation == 2
    assert instance.observation_binding_revision == 1
    assert instance.proxmox_refresh_claim_hash is None
    assert instance.observation_deadline_at is None
    assert instance.proxmox_refresh_next_attempt_at is None
    assert instance.proxmox_status_reason == "binding_changed"


def test_completion_uses_ticket_time_and_keeps_late_background_claim() -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)
    ticket = reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="provider-one",
    )
    snapshot = ProxmoxVmSnapshot(
        node="redacted-node",
        vm_id=21,
        name="redacted-vm",
        status=ProxmoxStatus.RUNNING,
        uptime_seconds=1,
        cpu_usage=0.1,
        memory_used_bytes=1,
        memory_max_bytes=2,
        collected_at=now - timedelta(seconds=1),
    )
    session = Session()
    result = complete_locked_observation(
        session,
        instance,
        ticket,
        snapshot=snapshot,
        received_at=now + timedelta(seconds=1),
        monotonic_now=101.0,
        current_provider_identity="provider-one",
    )
    assert result.accepted is True
    assert instance.proxmox_last_synced_at == ticket.started_at
    assert instance.proxmox_refresh_claim_hash is None
    session.close()

    instance = _instance()
    ticket = reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="provider-one",
    )
    session = Session()
    late = complete_locked_observation(
        session,
        instance,
        ticket,
        failure_reason="timeout",
        received_at=now + timedelta(seconds=9),
        monotonic_now=109.0,
        current_provider_identity="provider-one",
    )
    assert late.accepted is False
    assert late.reason == "DEADLINE_EXCEEDED"
    assert instance.proxmox_refresh_claim_hash == ticket.claim_hash
    session.close()


def test_completion_rejects_direct_binding_change_and_keeps_claim() -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)
    ticket = reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="provider-one",
    )
    instance.proxmox_vm_id = 22
    session = Session()
    result = complete_locked_observation(
        session,
        instance,
        ticket,
        failure_reason="timeout",
        received_at=now + timedelta(seconds=1),
        monotonic_now=101.0,
        current_provider_identity="provider-one",
    )

    assert result.accepted is False
    assert result.reason == "SUPERSEDED"
    assert instance.proxmox_refresh_claim_hash == ticket.claim_hash
    session.close()


@pytest.mark.parametrize("current_identity", [None, "provider-two"])
def test_completion_rejects_missing_or_changed_provider_identity(
    current_identity: str | None,
) -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)
    ticket = reserve_locked_observation(
        instance,
        now=now,
        timeout_seconds=8.0,
        trigger="BACKGROUND",
        monotonic_start=100.0,
        provider_identity="provider-one",
    )
    session = Session()
    result = complete_locked_observation(
        session,
        instance,
        ticket,
        failure_reason="timeout",
        received_at=now + timedelta(seconds=1),
        monotonic_now=101.0,
        current_provider_identity=current_identity,
    )

    assert result.accepted is False
    assert result.reason == "SUPERSEDED"
    assert instance.proxmox_refresh_claim_hash == ticket.claim_hash
    session.close()


def test_modern_reservation_requires_provider_identity() -> None:
    instance = _instance()
    now = datetime(2026, 9, 12, 12, 0, 0)

    with pytest.raises(AppError) as error:
        reserve_locked_observation(
            instance,
            now=now,
            timeout_seconds=8.0,
            trigger="ADMIN",
            monotonic_start=100.0,
        )
    assert error.value.code == "PROXMOX_PROVIDER_IDENTITY_INVALID"


def test_observation_version_exhaustion_rejects_reserve_and_invalidate() -> None:
    maximum = (1 << 63) - 1
    instance = _instance()
    instance.observation_generation = maximum
    now = datetime(2026, 9, 12, 12, 0, 0)
    with pytest.raises(AppError) as reserve_error:
        reserve_locked_observation(
            instance,
            now=now,
            timeout_seconds=8.0,
            trigger="ADMIN",
            provider_identity="provider-one",
        )
    assert reserve_error.value.code == "PROXMOX_OBSERVATION_VERSION_EXHAUSTED"

    instance.observation_generation = maximum - 1
    instance.observation_binding_revision = maximum
    with pytest.raises(AppError) as invalidate_error:
        invalidate_observation_binding(instance)
    assert invalidate_error.value.code == "PROXMOX_OBSERVATION_VERSION_EXHAUSTED"
    assert instance.observation_generation == maximum - 1
    assert instance.observation_binding_revision == maximum
