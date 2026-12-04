from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from test_admin_access import (
    GRANTS,
    PASSWORD,
    _enable_hospitals,
    _grant,
    _group,
    _hospital,
    _login,
    _member,
    _operator,
)

from app.api import grant_scope
from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import AuditLog, HospitalAccessGrant

PREVIEW = GRANTS + "/scope-preview"
APPLY = GRANTS + "/scope-apply"


def scope(subject, *, add=(), remove=(), expires_at=None):
    return dict(
        kind="SCOPE",
        subject=subject,
        add_hospital_ids=list(add),
        remove_grant_ids=list(remove),
        starts_at=None,
        expires_at=expires_at,
    )


def transfer(rule, target, policy=None):
    return dict(kind="TRANSFER", source_grant_id=rule["id"], target=target, conflict_policy=policy)


def preview(client, request):
    result = client.post(PREVIEW, json=request)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def apply(client, request, observed, expected=200):
    result = client.post(APPLY, json={**request, "preview_token": observed["preview_token"]})
    assert result.status_code == expected, result.text
    return result.json()


def rules(session):
    session.expire_all()
    return {
        str(r.id): (str(r.hospital_id), r.starts_at, r.expires_at)
        for r in session.scalars(select(HospitalAccessGrant))
    }


def test_scope_diff_is_atomic_keeps_existing_windows_and_audits_changes(local_context, monkeypatch):
    client, db, _admin = local_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    _login(client)
    team, user = _group(client, "Synthetic Scope"), _operator(db)
    client.put(_member(team, user)).raise_for_status()
    a, b, c = (_hospital(db, s) for s in ("Alpha", "Beta", "Gamma"))
    _enable_hospitals(db, a, b, c)
    grant_a = _grant(client, a, group_id=team)
    grant_b = _grant(client, b, group_id=team, expires_at="2042-11-28T12:00:00Z")
    alternate = _grant(client, a, user_id=user)
    original = rules(db)
    request = scope(
        {"group_id": team}, add=[c], remove=[grant_a["id"]], expires_at="2040-01-01T00:00:00Z"
    )
    result = preview(client, request)
    assert not result["requires_choice"] and result["conflict"] is None
    assert {r["hospital_id"]: r["disposition"] for r in result["rows"]} == {
        a: "REMOVE",
        b: "KEEP",
        c: "ADD",
    }
    effects = {v["hospital_id"]: v for v in result["impact"]}
    assert effects[a]["lost"] == [] and {p["user_id"] for p in effects[a]["retained"]} == {user}
    assert {p["user_id"] for p in effects[c]["gained"]} == {user}
    assert rules(db) == original

    outcome = apply(client, request, result)
    assert outcome["changed"] and outcome["operation_id"]
    updated = rules(db)
    assert grant_a["id"] not in updated
    assert original[grant_b["id"]] == updated[grant_b["id"]]
    assert original[alternate["id"]] == updated[alternate["id"]]
    assert len(updated) == len(original)
    created = set(updated) - original.keys()
    assert len(created) == 1
    assert updated[created.pop()][0] == c
    audited = [
        log
        for log in db.scalars(select(AuditLog))
        if (log.change_summary or {}).get("operation_id") == outcome["operation_id"]
    ]
    assert sorted(row.action for row in audited) == [
        "HOSPITAL_ACCESS_GRANT_CREATED",
        "HOSPITAL_ACCESS_GRANT_REVOKED",
    ]
    assert (
        apply(client, request, result, 409)["error"]["code"]
        == "HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE"
    )
    unchanged = scope({"group_id": team}, add=[c])
    assert apply(client, unchanged, preview(client, unchanged)) == {
        "changed": False,
        "operation_id": None,
    }


@pytest.mark.parametrize("policy", ["KEEP_TARGET", "USE_SOURCE"])
def test_handoff_with_existing_target_requires_explicit_window_and_net_impact(
    local_context, monkeypatch, policy
):
    client, db, _admin = local_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    _login(client)
    old, new = _group(client, "Source team"), _group(client, "Destination team")
    shared, leaves, joins = (_operator(db) for _ in range(3))
    for group, member in ((old, shared), (old, leaves), (new, shared), (new, joins)):
        client.put(_member(group, member)).raise_for_status()
    hospital = _hospital(db, "Transfer demo")
    _enable_hospitals(db, hospital)
    source = _grant(client, hospital, group_id=old, expires_at="2042-01-01T00:00:00Z")
    target = _grant(client, hospital, group_id=new, expires_at="2003-01-01T00:00:00Z")
    unresolved = transfer(source, {"group_id": new})
    first = preview(client, unresolved)
    assert first["requires_choice"] and first["impact"] == []
    assert first["conflict"]["source_window"]["expires_at"] == source["expires_at"]
    assert first["conflict"]["target_window"]["expires_at"] == target["expires_at"]
    assert (
        apply(client, unresolved, first, 409)["error"]["code"]
        == "HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE"
    )
    proposal = transfer(source, {"group_id": new}, policy)
    choice = preview(client, proposal)
    assert not choice["requires_choice"]
    (impact,) = choice["impact"]
    assert {p["user_id"] for p in impact["lost"]} == (
        {leaves, shared} if policy == "KEEP_TARGET" else {leaves}
    )
    assert {p["user_id"] for p in impact["retained"]} == (
        set() if policy == "KEEP_TARGET" else {shared}
    )
    assert {p["user_id"] for p in impact["gained"]} == (
        set() if policy == "KEEP_TARGET" else {joins}
    )
    result = apply(client, proposal, choice)
    remaining = rules(db)
    assert set(remaining) == {target["id"]}
    assert remaining[target["id"]][2].year == (2003 if policy == "KEEP_TARGET" else 2042)
    audit = db.scalars(
        select(AuditLog).where(AuditLog.action == "HOSPITAL_ACCESS_GRANT_TRANSFERRED")
    ).one()
    assert audit.object_id == UUID(source["id"])
    assert audit.change_summary == {
        "hospital_id": hospital,
        "source_grant_id": source["id"],
        "target_grant_id": target["id"],
        "operation_id": result["operation_id"],
        "from_group_id": old,
        "from_user_id": None,
        "to_group_id": new,
        "to_user_id": None,
    }


def test_transfer_to_new_principal_preserves_term_and_requires_fresh_preview(
    local_context, monkeypatch
):
    client, db, _admin = local_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    _login(client)
    old, new_member = _operator(db), _operator(db)
    target = _group(client, "Transferred team")
    site = _hospital(db, "Roster hospital")
    _enable_hospitals(db, site)
    grant = _grant(client, site, user_id=old, starts_at="2020-01-01T04:03:02.123456Z")
    request = transfer(grant, {"group_id": target})
    initial = preview(client, request)
    client.put(_member(target, new_member)).raise_for_status()
    before = rules(db)
    assert (
        apply(client, request, initial, 409)["error"]["code"]
        == "HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE"
    )
    assert rules(db) == before
    current = preview(client, request)
    (impact,) = current["impact"]
    assert {r["user_id"] for r in impact["lost"]} == {old}
    assert {r["user_id"] for r in impact["gained"]} == {new_member}
    assert apply(client, request, current)["changed"]
    remaining = rules(db)
    ((source_id, window),) = before.items()
    ((dest_id, transferred),) = remaining.items()
    assert window == transferred and dest_id != source_id


def test_scope_rejects_wrong_subject_missing_sites_and_rolls_back_audit_error(
    local_context, monkeypatch
):
    client, db, _admin = local_context
    _login(client)
    group = _group(client, "Target")
    user = _operator(db)
    a, b = _hospital(db, "Existing"), _hospital(db, "Additional")
    outsider = _grant(client, a, user_id=user)
    source = _grant(client, a, group_id=group)
    old = rules(db)
    subject = {"group_id": group}
    assert (
        client.post(PREVIEW, json=scope(subject, add=[b], remove=[outsider["id"]])).status_code
        == 409
    )
    for missing in [str(uuid4()), _hospital(db, "Unsynced", synced=False)]:
        assert (
            client.post(
                PREVIEW, json=scope(subject, add=[missing], remove=[source["id"]])
            ).status_code
            == 404
        )
    assert (
        client.post(PREVIEW, json=scope(subject, add=[a], remove=[source["id"]])).status_code == 422
    )
    assert client.post(PREVIEW, json=scope(subject, add=[b, b])).status_code == 422
    assert client.post(PREVIEW, json=transfer(source, subject)).status_code == 422
    assert rules(db) == old
    proposal = scope(subject, add=[b], remove=[source["id"]])
    seen = preview(client, proposal)
    audit_count = db.scalar(select(func.count()).select_from(AuditLog))

    def fail(*_args, **_kwargs):
        raise AppError("TEST_WRITE_FAILURE", "Synthetic audit failure", 503)

    monkeypatch.setattr(grant_scope, "_record_change", fail)
    apply(client, proposal, seen, 503)
    assert rules(db) == old
    assert db.scalar(select(func.count()).select_from(AuditLog)) == audit_count


def test_scope_apis_require_admin_and_suppress_cache(local_context):
    client, db, _admin = local_context
    person = _operator(db, with_login=True)
    request = scope({"user_id": person})
    for status in (401, 403):
        if status == 403:
            _login(client, username="operator", password=PASSWORD)
        for path, body in [(PREVIEW, request), (APPLY, {**request, "preview_token": "0" * 64})]:
            response = client.post(path, json=body)
            assert (
                response.status_code == status and response.headers["cache-control"] == "no-store"
            )
