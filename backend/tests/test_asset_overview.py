from datetime import timedelta
from uuid import uuid4

from sqlalchemy import event, null
from test_remote_environments import (
    _client,
    _pool_environment,
    _pool_lease,
    _pool_member,
    _seed_inventory_asset,
)
from test_remote_environments import remote_context as _context

from app.db.models import (
    AuditLog,
    ProxmoxStatus,
    ResourceOnboardingOperation,
    WorkspaceInstanceStatus,
    WorkspaceLeaseStatus,
    WorkspacePool,
    utcnow,
)
from app.workspaces.asset_overview import asset_issue_counts
from app.workspaces.vm_power import VmPowerControl

remote_context = _context
PATH = "/api/v1/admin/windows-assets"


def test_asset_operations_merge_by_time_without_relabeling_or_leaking_inputs(remote_context):
    factory, _, operator, admin = remote_context
    first = _seed_inventory_asset(factory, 901)
    other = _seed_inventory_asset(factory, 902)
    now = utcnow()
    with factory() as session:
        for index, state in enumerate(["FAILED", "NEEDS_ATTENTION", "COMPLETED", "FAILED"]):
            session.add(ResourceOnboardingOperation(
                id=uuid4(), actor_user_id=admin.id, operation_key=str(uuid4()),
                mode="CREATE" if state == "COMPLETED" else "CREDENTIAL_UPDATE",
                proxmox_node="private-source", proxmox_vm_id=800 + index,
                status=state, metadata_fingerprint="a" * 64, pve_selection_marker="b" * 64,
                instance_id=first if state != "COMPLETED" else None,
                result_instance_id=first if state == "COMPLETED" else None,
                reason_code="CONFIG_FAILED" if state == "FAILED" else "private-error",
                created_at=now - timedelta(minutes=index + 1 if index < 3 else 2880),
                updated_at=now if index < 3 else now - timedelta(days=2),
                active_reservation=null(),
            ))
        for target in (first, other):
            session.add(AuditLog(
                actor_user_id=admin.id, object_id=target, object_type="WORKSPACE_INSTANCE",
                action="WORKSPACE_INSTANCE_CREATED", result="SUCCESS",
                occurred_at=now - timedelta(days=1),
            ))
        session.add(AuditLog(
            actor_user_id=admin.id, object_id=first, object_type="WORKSPACE_INSTANCE",
            action="WORKSPACE_INSTANCE_REBOUND", result="SUCCESS", occurred_at=now,
            change_summary={
                "actor": {"name": "原操作者"},
                "before": {"proxmox_vm_id": 802, "compatibility_key": "private-key"},
                "after": {"proxmox_vm_id": 809, "guacamole_connection_id": "private-cid"},
            },
        ))
        session.commit()
        assert asset_issue_counts(session)["operations"] == 2
    url = PATH + "/operations"
    with _client(factory, user=operator) as client:
        assert client.get(url).status_code == 403
    with _client(factory, user=admin, admin=admin) as client:
        response = client.get(url, params={"limit": 2})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "private-" not in response.text
        assert response.json()["total"] == 6
        first_record, failed = response.json()["items"]
        assert first_record["actor_name"] == "原操作者"
        assert (first_record["previous_vm_id"], first_record["vm_id"]) == (802, 809)
        assert failed["vm_id"] == 800 and failed["actor_name"] == admin.name
        issues = client.get(url, params={"status": "ISSUES"})
        assert "private-" not in issues.text
        assert [row["status"] for row in issues.json()["items"]] == ["FAILED", "NEEDS_ATTENTION"]
        assert client.get(url, params={"status": "FAILED"}).json()["total"] == 2
        history = client.get(url, params={"status": "COMPLETED", "instance_id": str(first)})
        assert [row["kind"] for row in history.json()["items"]] == ["REBIND", "CREATE"]
        imported = client.get(url, params={"offset": 4}).json()["items"][0]
        assert imported["kind"] == "IMPORT" and imported["vm_id"] is None


def test_inventory_uses_bulk_evaluation_and_dashboard_counts(remote_context):
    factory, hospital, operator, admin = remote_context
    now = utcnow()
    pool = WorkspacePool(id=uuid4(), name="测试", enabled=True, compatibility_key="test")
    environment = _pool_environment(hospital, pool, "示例环境")
    busy = _pool_member(pool, 801, status=WorkspaceInstanceStatus.IN_USE)
    broken = _pool_member(pool, 802, status=WorkspaceInstanceStatus.MAINTENANCE)
    parked = _pool_member(pool, 803, proxmox_status=ProxmoxStatus.STOPPED)
    idle = _pool_member(pool, 804)
    with factory() as session:
        session.add_all([environment, busy, broken, parked, idle])
        session.flush()
        _pool_lease(session, busy, environment, operator)
        previous = _pool_lease(session, idle, environment, operator, with_slot=False)
        previous.status = WorkspaceLeaseStatus.RELEASED
        idle.status = WorkspaceInstanceStatus.AVAILABLE
        previous.allocated_proxmox_vm_id = idle.proxmox_vm_id
        previous.started_at = now - timedelta(hours=1)
        previous.released_at = now - timedelta(minutes=8)
        for member, phase in [(broken, "REVIEW"), (parked, "PARKED"), (idle, "IDLE")]:
            session.add(VmPowerControl(
                instance_id=member.id, enabled=True, node=member.proxmox_node,
                vm_id=member.proxmox_vm_id, connection_id=member.guacamole_connection_id,
                target_digest="c" * 64, scope_environment_id=environment.id, phase=phase,
                capability_observed_at=now, idle_due_at=now + timedelta(minutes=22),
            ))
        session.commit()
        assert asset_issue_counts(session) == {"operations": 0, "power": 1, "unavailable": 1}
        engine = session.get_bind()
    with _client(factory, user=admin, admin=admin) as client:
        queries = []

        def count(*args):
            queries.append(1)

        event.listen(engine, "before_cursor_execute", count)
        try:
            response = client.get(PATH)
            items = {item["proxmox_vm_id"]: item["activity"] for item in response.json()["items"]}
            assert response.headers["cache-control"] == "no-store"
            assert items[801]["occupant_name"] == operator.name
            assert items[801]["expected_release_at"] and not items[801]["unavailable"]
            assert items[802]["power_issue"] == "REVIEW" and items[802]["unavailable"]
            assert items[803]["wakeable"] and not items[803]["unavailable"]
            assert items[804]["idle_due_at"] and items[804]["idle_since"]
            assert items[804]["hospital_count"] == 1
            original_count = len(queries)
            with factory() as session:
                session.add_all([_pool_member(pool, number) for number in range(900, 920)])
                session.commit()
            queries.clear()
            assert len(client.get(PATH).json()["items"]) == 24
            assert len(queries) == original_count
        finally:
            event.remove(engine, "before_cursor_execute", count)
