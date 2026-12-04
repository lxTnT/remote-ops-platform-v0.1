from uuid import UUID, uuid4

from sqlalchemy import func, select
from test_admin_access import _enable_hospitals, _group, _hospital, _login, _member, _operator

from app.api import grant_rules
from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import AuditLog, Hospital, HospitalAccessGrant, HospitalGrantRule

BASE = "/api/v1/admin/grant-rules"


def request(subject, hospitals, *, name="Synthetic service rule", original=None, end=None):
    body = dict(name=name, subject=subject, hospital_ids=hospitals, starts_at=None, expires_at=end)
    if original is not None:
        body.update(rule_id=original["id"], expected_revision=original["revision_token"])
    return body


def preview(client, data):
    result = client.post(BASE + "/preview", json=data)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def apply(client, data, plan, status=200):
    result = client.post(BASE + "/apply", json={**data, "preview_token": plan["preview_token"]})
    assert result.status_code == status, result.text
    return result.json()


def detail(client, rule_id):
    result = client.get(BASE + "/" + rule_id)
    assert result.status_code == 200, result.text
    return result.json()


def projections(db):
    db.expire_all()
    return {
        str(row.hospital_id): (str(row.id), row.starts_at, row.expires_at)
        for row in db.scalars(select(HospitalAccessGrant))
    }


def test_single_policy_lists_and_edits_stable_identity_and_projection(local_context):
    client, db, _ = local_context
    _login(client)
    group = _group(client, "Team 一")
    hospitals = [_hospital(db, name) for name in ("A", "B", "C")]
    a, b, c = hospitals
    subject = {"group_id": group}
    create = request(subject, [a, b], end="2040-01-01T07:08:09.123456Z")
    shown = preview(client, create)
    assert {r["id"] for r in shown["added"]} == {a, b}
    assert db.scalar(select(func.count()).select_from(HospitalGrantRule)) == 0
    created = apply(client, create, shown)
    rule_id = created["rule_id"]
    original = detail(client, rule_id)
    assert created["changed"] and original["id"] == rule_id and original["hospital_count"] == 2
    old = projections(db)
    for q in ("Synthetic service", "Team 一"):
        listed = client.get(BASE, params={"q": q, "offset": 0, "limit": 1}).json()
        assert listed["total"] == 1 and listed["items"][0]["hospital_count"] == 2
        assert "hospitals" not in listed["items"][0]
    edit = request(subject, [b, c], original=original, name="Renamed", end=original["expires_at"])
    modified = preview(client, edit)
    for key, hid in (("added", c), ("removed", a), ("retained", b)):
        assert [item["id"] for item in modified[key]] == [hid]
    assert apply(client, edit, modified) == {"rule_id": rule_id, "changed": True}
    current = projections(db)
    assert set(current) == {b, c} and current[b] == old[b]
    updated = detail(client, rule_id)
    assert updated["revision_token"] != original["revision_token"] and updated["name"] == "Renamed"
    assert (
        client.post(BASE + "/preview", json=edit).json()["error"]["code"]
        == "GRANT_RULE_PREVIEW_STALE"
    )
    assert apply(client, edit, modified, 409)["error"]["code"] == "GRANT_RULE_PREVIEW_STALE"
    noop = request(
        subject, [c, b], original=updated, name=updated["name"], end=updated["expires_at"]
    )
    assert apply(client, noop, preview(client, noop))["changed"] is False
    # Clearing an explicit rule is reversible and never loses the administrator's rule identity.
    clear = request(subject, [], original=updated, name=updated["name"], end=updated["expires_at"])
    assert apply(client, clear, preview(client, clear))["rule_id"] == rule_id
    assert detail(client, rule_id)["hospital_count"] == 0 and projections(db) == {}
    edits = db.scalars(
        select(AuditLog)
        .where(AuditLog.action == "HOSPITAL_GRANT_RULE_UPDATED")
        .order_by(AuditLog.occurred_at)
    ).all()
    assert len(edits) == 2
    change = edits[0].change_summary
    assert change["before"]["name"] == create["name"] and change["after"]["name"] == edit["name"]
    assert change["added_hospital_ids"] == [c] and change["removed_hospital_ids"] == [a]
    linked = [
        row.action
        for row in db.scalars(select(AuditLog))
        if row.object_type == "HOSPITAL_ACCESS_GRANT"
        and row.change_summary.get("operation_id") == change["operation_id"]
    ]
    assert sorted(linked) == ["HOSPITAL_ACCESS_GRANT_CREATED", "HOSPITAL_ACCESS_GRANT_REVOKED"]


def test_combined_subject_window_and_scope_change_requires_current_inputs(
    local_context, monkeypatch
):
    client, db, _ = local_context
    _login(client)
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    team, dest = _group(client, "Old team"), _group(client, "New team")
    only_old, shared, only_new = (_operator(db) for _ in range(3))
    for gid, person in ((team, only_old), (team, shared), (dest, shared), (dest, only_new)):
        client.put(_member(gid, person)).raise_for_status()
    a, b, c = (_hospital(db, n) for n in ("Alpha", "Beta", "Gamma"))
    _enable_hospitals(db, a, b, c)
    create = request({"group_id": team}, [a, b])
    rule_id = apply(client, create, preview(client, create))["rule_id"]
    source = detail(client, rule_id)
    old = projections(db)
    edit = request(
        {"group_id": dest},
        [b, c],
        name="Edited policy",
        end="2042-01-01T00:00:00Z",
        original=source,
    )
    shown = preview(client, edit)
    effects = {row["hospital_id"]: row for row in shown["impact"]}
    for key, expected in (("lost", {only_old}), ("retained", {shared}), ("gained", {only_new})):
        assert {p["user_id"] for p in effects[b][key]} == expected
    client.put(_member(dest, only_old)).raise_for_status()
    assert apply(client, edit, shown, 409)["error"]["code"] == "GRANT_RULE_PREVIEW_STALE"
    assert projections(db) == old and detail(client, rule_id)["group_id"] == team
    assert apply(client, edit, preview(client, edit))["rule_id"] == rule_id
    new = projections(db)
    assert set(new) == {b, c} and new[b][0] != old[b][0]
    assert all(row[2].year == 2042 for row in new.values())
    assert detail(client, rule_id)["group_id"] == dest
    # The old per-hospital link cannot modify a new recipient's grant.
    assert (
        client.post(
            f"/api/v1/admin/hospital-grants/{old[b][0]}/change-preview", json={"action": "REVOKE"}
        ).status_code
        == 404
    )


def test_conflicting_policy_and_invalid_hospitals_never_modify_either_owner(
    local_context, monkeypatch
):
    client, db, _ = local_context
    _login(client)
    target = {"user_id": _operator(db)}
    a, b = (_hospital(db, n) for n in ("A", "B"))
    create = request(target, [a])
    rule_id = apply(client, create, preview(client, create))["rule_id"]
    collision = client.post(BASE + "/preview", json=request(target, [a, b], name="Other")).json()[
        "error"
    ]
    assert collision["code"] == "GRANT_RULE_HOSPITAL_CONFLICT"
    assert collision["details"] == [
        {"hospital_id": a, "hospital_name": "A", "rule_id": rule_id, "rule_name": create["name"]}
    ]
    edit = request(target, [b], original=detail(client, rule_id), name="changed")
    shown = preview(client, edit)
    old = projections(db)
    bad = request(target, [b, str(uuid4())], original=detail(client, rule_id))
    assert client.post(BASE + "/preview", json=bad).status_code == 404
    real = grant_rules._record_change

    def fail_at_parent(*args):
        if args[2] == "HOSPITAL_GRANT_RULE_UPDATED":
            raise AppError("SYNTHETIC_WRITE_FAILURE", "fixture", 503)
        return real(*args)

    monkeypatch.setattr(grant_rules, "_record_change", fail_at_parent)
    assert apply(client, edit, shown, 503)["error"]["code"] == "SYNTHETIC_WRITE_FAILURE"
    assert projections(db) == old and detail(client, rule_id)["name"] == create["name"]


def test_large_existing_rule_and_stale_full_selection(local_context):
    client, db, _ = local_context
    _login(client)
    owner = _operator(db)
    parent = HospitalGrantRule(
        id=uuid4(), name="Legacy scope", user_id=UUID(owner), is_default=True
    )
    db.add(parent)
    db.flush()
    scope = []
    for number in range(103):
        hospital_id = uuid4()
        scope.append(str(hospital_id))
        db.add(
            Hospital(
                id=hospital_id,
                name=f"Fixture {number}",
                external_hospital_id=f"ref-{number}",
                feishu_record_id=f"synced-{number}",
            )
        )
    db.flush()
    db.add_all(
        HospitalAccessGrant(rule_id=parent.id, user_id=UUID(owner), hospital_id=UUID(site))
        for site in scope[:-1]
    )
    db.commit()
    subject = {"user_id": owner}
    rule_id = str(parent.id)
    opened = detail(client, rule_id)
    assert len(opened["hospitals"]) == opened["hospital_count"] == 102
    # Another writer adds a hospital after this editor opened. The stale full
    # selection would drop that new hospital even if the user just renamed.
    initial_scope = scope[:-1]
    append = request(subject, scope, name=opened["name"], original=opened)
    apply(client, append, preview(client, append))
    stale = request(subject, initial_scope, name="My renamed team", original=opened)
    assert (
        client.post(BASE + "/preview", json=stale).json()["error"]["code"]
        == "GRANT_RULE_PREVIEW_STALE"
    )
    assert detail(client, rule_id)["hospital_count"] == 103
    now = detail(client, rule_id)
    fresh = request(subject, scope, name="My renamed team", original=now)
    assert apply(client, fresh, preview(client, fresh)) == {"rule_id": rule_id, "changed": True}
    over_limit = request(
        subject, scope, end="2040-04-01T00:00:00Z", original=detail(client, rule_id)
    )
    assert (
        client.post(BASE + "/preview", json=over_limit).json()["error"]["code"]
        == "GRANT_RULE_CHANGE_TOO_LARGE"
    )


def test_lookup_by_login_identifies_subject_in_list_and_detail(local_context):
    client, db, _ = local_context
    _login(client)
    user = _operator(db, with_login=True)
    other = _operator(db)
    hospital_id = _hospital(db, "Area")
    for subject, label in ((user, "One"), (other, "Two")):
        payload = request({"user_id": subject}, [hospital_id], name=label)
        apply(client, payload, preview(client, payload))
    found = client.get(BASE, params={"q": "operator"}).json()
    assert found["total"] == 1
    (row,) = found["items"]
    assert row["user_id"] == user
    assert "operator · 本地账号" in row["subject_name"]
    assert detail(client, row["id"])["subject_name"] == row["subject_name"]


def test_rule_limits_and_administrator_boundary(local_context):
    client, db, _ = local_context
    person = _operator(db, with_login=True)
    item = request({"user_id": person}, [str(uuid4())])
    for signed_in, status in ((False, 401), (True, 403)):
        if signed_in:
            _login(client, "operator")
        for method, path, data in (
            ("GET", BASE, None),
            ("GET", BASE + "/" + str(uuid4()), None),
            ("POST", BASE + "/preview", item),
            ("POST", BASE + "/apply", {**item, "preview_token": "0" * 64}),
        ):
            response = (
                client.request(method, path, json=data) if method == "POST" else client.get(path)
            )
            assert (
                response.status_code == status and response.headers["cache-control"] == "no-store"
            )
    _login(client)
    for invalid in ([], [str(uuid4()) for _ in range(101)], [item["hospital_ids"][0]] * 2):
        assert (
            client.post(BASE + "/preview", json={**item, "hospital_ids": invalid}).status_code
            == 422
        )
