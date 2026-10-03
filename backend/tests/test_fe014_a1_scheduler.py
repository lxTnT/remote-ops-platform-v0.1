import json
from dataclasses import replace

import pytest
from sqlalchemy import select
from test_fe012_20_scheduler import FakeClock, _scheduler_seed
from test_proxmox_adapter import _snapshot
from test_proxmox_adapter import proxmox_db as _proxmox_db

from app.core.config import ProxmoxRefreshSettings
from app.db.models import AuditLog, ProxmoxRefreshControl
from app.proxmox.runtime_status import RuntimeObservation, utc
from app.tasks.proxmox_refresh_scheduler import run_refresh_tick

proxmox_db = _proxmox_db


@pytest.mark.parametrize("duration,kind", [(0.1, "success"), (8, "failure"), (9, "failure")])
def test_tick_records_exact_committed_audit_scalars_without_payload_change(
    proxmox_db, duration, kind
):
    _scheduler_seed(proxmox_db)
    clock = FakeClock()
    first = clock.db
    observation = RuntimeObservation()
    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=True
    )
    with proxmox_db() as session:

        class Provider:
            def get_vm_status(self, **_kwargs):
                assert not session.in_transaction()
                clock.advance(duration)
                return replace(_snapshot(), collected_at=clock.db)

        result = run_refresh_tick(
            session,
            Provider(),
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            sleep=clock.advance,
            observation=observation,
        )
        audit = session.scalars(
            select(AuditLog).where(
                AuditLog.result == kind.upper(), AuditLog.action.like("PROXMOX_STATUS%")
            )
        ).one()
        assert getattr(observation, "committed_" + kind + "_at") == utc(audit.occurred_at)
        assert observation.sample_at == utc(first)
        assert observation.outcome_known
        assert set(vars(result)) == {
            "mode",
            "scanned",
            "attempted",
            "succeeded",
            "failed",
            "discarded",
            "reclaimed",
            "duplicate_call",
            "budget_exhausted",
            "skipped",
        }
        assert "sample_at" not in json.dumps(vars(result))


@pytest.mark.parametrize("settle_only", [True, False])
def test_disabled_early_return_freezes_clock_without_event_or_report(proxmox_db, settle_only):
    _scheduler_seed(proxmox_db)
    clock = FakeClock()
    observation = RuntimeObservation()
    config = ProxmoxRefreshSettings(
        database_url="sqlite://", proxmox_background_refresh_enabled=False
    )
    with proxmox_db() as session:
        session.get(ProxmoxRefreshControl, 1).enabled = False
        session.commit()
        result = run_refresh_tick(
            session,
            object(),
            settings=config,
            clock=lambda _: clock.db,
            monotonic=lambda: clock.elapsed,
            observation=observation,
            settle_only=settle_only,
        )
        assert result.mode == ("SETTLED_ONLY" if settle_only else "DISABLED")
        assert observation.sample_at == utc(clock.db)
        assert observation.committed_success_at is None and observation.committed_failure_at is None
        assert session.get(ProxmoxRefreshControl, 1).runtime_report is None
