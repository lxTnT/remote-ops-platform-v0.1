"""Focused FE-013D host transport, durable input, and confirm-only checks."""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.onboarding import (  # noqa: E402
    AdapterResult,
    FixedDomainCli,
    JobStore,
    OnboardingHostService,
    OnboardingStage,
    OnboardingSocketClient,
    OnboardingStatus,
    ProductionOnboardingAdapter,
    ProcPeerIdentityVerifier,
    _proc_identity,
    encode_json_frame,
    parse_json_frame,
    validate_credentials,
)
from runtime_release.core import sha256  # noqa: E402


def create_credentials() -> dict[str, object]:
    return {
        "hostname": "synthetic.invalid",
        "port": 3389,
        "username": "synthetic-user",
        "password": "synthetic-secret-with-leading-space ",
        "domain": None,
    }


def test_credential_shapes_are_strict_and_preserve_password_whitespace():
    value = validate_credentials(create_credentials())
    assert value["password"] == "synthetic-secret-with-leading-space "
    assert value["domain"] is None
    assert validate_credentials(
        {"password": "p", "username_action": "KEEP", "domain_action": "CLEAR"}
    ) == {
        "password": "p",
        "username_action": "KEEP",
        "domain_action": "CLEAR",
        "domain": None,
    }
    for invalid in (
        {**create_credentials(), "role": "ADMIN"},
        {**create_credentials(), "port": True},
        {**create_credentials(), "password": "bad\nvalue"},
        {"password": "p", "username_action": "KEEP", "domain_action": "SET"},
        {"password": "p", "username_action": "SET", "domain_action": "KEEP"},
    ):
        with pytest.raises(Exception):
            validate_credentials(invalid)


def test_frames_reject_duplicates_and_bound_size():
    with pytest.raises(Exception):
        parse_json_frame(b'{"version":1,"version":1}\n')
    with pytest.raises(Exception):
        parse_json_frame(b"{" + b'"x":"' + b"a" * 40000 + b'"}\n')
    assert parse_json_frame(encode_json_frame({"version": 1, "action": "status", "operation_id": None}))[
        "version"
    ] == 1


def test_job_store_hmac_replay_and_secret_exclusion(tmp_path: Path):
    store = JobStore(tmp_path / "jobs", require_root=False)
    operation_id = str(uuid4())
    job, replay = store.create_or_replay(operation_id, create_credentials())
    assert replay is False
    assert job["credentials_received"] is True
    same, replay = store.create_or_replay(operation_id, create_credentials())
    assert replay is True and same["sequence"] == job["sequence"]
    changed = dict(create_credentials(), password="different")
    with pytest.raises(Exception):
        store.create_or_replay(operation_id, changed)
    store.append_journal(operation_id, {"event": "TEST", "password": "must-not-write"})
    raw = (tmp_path / "jobs" / operation_id / "journal.jsonl").read_text()
    assert "must-not-write" not in raw
    assert "synthetic-secret" not in raw
    if os.name == "posix":
        assert (tmp_path / "jobs" / operation_id / "credentials.json").stat().st_mode & 0o777 == 0o600


def test_job_store_journal_roundtrip_has_one_frame_per_event(tmp_path: Path):
    store = JobStore(tmp_path / "jobs", require_root=False)
    operation_id = str(uuid4())
    store.create_or_replay(operation_id, create_credentials())
    store.append_journal(operation_id, {"event": "FIRST"})
    store.append_journal(operation_id, {"event": "SECOND"})

    raw = (tmp_path / "jobs" / operation_id / "journal.jsonl").read_bytes()
    frames = raw.splitlines(keepends=True)
    assert len(frames) == 3
    assert all(frame.endswith(b"\n") and frame != b"\n" for frame in frames)
    assert b"\n\n" not in raw
    events = [item["event"] for item in store.journal(operation_id)]
    assert events == ["ACCEPTED", "FIRST", "SECOND"]


def test_execution_context_same_stage_keeps_independent_raw_receipts(tmp_path: Path):
    store = JobStore(tmp_path / "jobs", require_root=False)
    operation_id = str(uuid4())
    formal_id = str(uuid4())
    store.create_or_replay(operation_id, create_credentials())
    store.update_job(operation_id, formal_operation_id=formal_id)
    from runtime_release.onboarding import ExecutionContext

    context = ExecutionContext(store, operation_id)
    context.intent(stage=OnboardingStage.ACTIVATING.value, argv=["bounded", "child"], effect="child")
    context.result(stage=OnboardingStage.ACTIVATING.value, result={"status": "FIRST", "formal_operation_id": formal_id}, stdout=b"first")
    context.intent(stage=OnboardingStage.ACTIVATING.value, argv=["bounded", "child"], effect="child")
    complete_second = b"second" + b"x" * (2 * 1024 * 1024)
    context.result(stage=OnboardingStage.ACTIVATING.value, result={"status": "SECOND", "formal_operation_id": formal_id}, stdout=complete_second)

    raw_files = sorted((tmp_path / "jobs" / operation_id / "raw").glob("*/out.bin"))
    assert sorted(path.read_bytes() for path in raw_files) == [b"first", complete_second]
    with pytest.raises(FileExistsError):
        context.result(stage=OnboardingStage.ACTIVATING.value, result={"status": "REPLACEMENT"}, stdout=b"replacement")
    assert sorted(path.read_bytes() for path in raw_files) == [b"first", complete_second]
    assert len([item for item in store.journal(operation_id) if item.get("event") == "RESULT"]) == 2
    owner = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    owner.config_workflow = object()
    ended = owner._caller_ended(store.load_job(operation_id), "active")
    assert ended is (os.name == "posix")


def test_production_adapter_binds_each_new_job_to_current_catalog(tmp_path: Path):
    from types import SimpleNamespace

    first = tmp_path / "first.catalog"
    second = tmp_path / "second.catalog"
    first.write_bytes(b"first\n")
    second.write_bytes(b"second\n")
    old = [{"connection_id": "old"}]
    current = {"revision": "r1", "declarations": old}
    revisions = {
        "r1": SimpleNamespace(values={"GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": str(first)}, source=SimpleNamespace(version_root=str(tmp_path))),
        "r2": SimpleNamespace(values={"GUACAMOLE_CONNECTION_CATALOG_HOST_PATH": str(second)}, source=SimpleNamespace(version_root=str(tmp_path))),
    }

    class Store:
        def current(self):
            return SimpleNamespace(revision=current["revision"])

        def read_revision(self, revision):
            return revisions[revision]

    class Workflow:
        application = SimpleNamespace(store=Store())

        def current_declarations(self):
            return current.get("declarations", [])

    store = JobStore(tmp_path / "jobs", require_root=False)
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.config_workflow = Workflow()
    adapter.catalog_path = tmp_path / "startup.catalog"
    first_id = str(uuid4())
    store.create_or_replay(first_id, create_credentials())
    context = __import__("runtime_release.onboarding", fromlist=["ExecutionContext"]).ExecutionContext(store, first_id)
    path, _digest = adapter._bind_job_catalog(
        store.load_job(first_id),
        {"old_declarations": old, "new_declarations": [{"connection_id": "first"}]},
        context,
    )
    assert path == first
    current["revision"] = "r2"
    current["declarations"] = [*old, {"connection_id": "first"}]
    second_id = str(uuid4())
    store.create_or_replay(second_id, create_credentials())
    context = __import__("runtime_release.onboarding", fromlist=["ExecutionContext"]).ExecutionContext(store, second_id)
    path, _digest = adapter._bind_job_catalog(
        store.load_job(second_id),
        {"old_declarations": current["declarations"], "new_declarations": [{"connection_id": "second"}]},
        context,
    )
    assert path == second


class PassAdapter:
    def __init__(self):
        self.execute_calls = 0
        self.confirm_calls = 0

    def authorize_submission(self, operation_id, credentials):
        del operation_id, credentials

    def execute(self, job, credentials, context):
        self.execute_calls += 1
        context.transition(
            status=OnboardingStatus.APPLYING.value,
            stage=OnboardingStage.PREPARING.value,
            reason_code="NONE",
        )
        return AdapterResult(
            "PASS", OnboardingStage.COMPLETED.value, fields={"result_instance_id": "instance-1"}, clear_credentials=True
        )

    def confirm(self, job, credentials, context):
        self.confirm_calls += 1
        return AdapterResult("PASS", OnboardingStage.COMPLETED.value)


class NeedsConfirmationAdapter(PassAdapter):
    def execute(self, job, credentials, context):
        self.execute_calls += 1
        return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIG_EFFECT_UNKNOWN")

    def confirm(self, job, credentials, context):
        self.confirm_calls += 1
        return AdapterResult("PASS", OnboardingStage.COMPLETED.value, clear_credentials=True)


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() != 0,
    reason="Linux root-owned Unix socket and SO_PEERCRED evidence",
)
def test_real_unix_socket_peer_and_single_worker(tmp_path: Path):
    identity = _proc_identity(os.getpid())
    adapter = PassAdapter()
    service = OnboardingHostService(
        socket_path=tmp_path / "socket" / "onboarding.sock",
        job_root=tmp_path / "jobs",
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: identity),
        require_root=False,
        poll_interval=0.05,
    )
    service.start()
    try:
        client = OnboardingSocketClient(tmp_path / "socket" / "onboarding.sock")
        operation_id = str(uuid4())
        response = client.request(
            {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
        )
        assert response["accepted"] is True
        deadline = time.time() + 2
        status = {}
        while time.time() < deadline:
            status = client.request({"version": 1, "action": "status", "operation_id": operation_id})
            if status.get("status") == "COMPLETED":
                break
            time.sleep(0.02)
        assert status["status"] == "COMPLETED"
        assert adapter.execute_calls == 1
        assert not (tmp_path / "jobs" / operation_id / "credentials.json").exists()
    finally:
        service.stop()


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() != 0,
    reason="Linux root-owned Unix socket and SO_PEERCRED evidence",
)
def test_confirm_only_does_not_reexecute_original_adapter(tmp_path: Path):
    identity = _proc_identity(os.getpid())
    adapter = NeedsConfirmationAdapter()
    service = OnboardingHostService(
        socket_path=tmp_path / "socket" / "onboarding.sock",
        job_root=tmp_path / "jobs",
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: identity),
        require_root=False,
        poll_interval=0.05,
    )
    service.start()
    try:
        client = OnboardingSocketClient(tmp_path / "socket" / "onboarding.sock")
        operation_id = str(uuid4())
        client.request(
            {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
        )
        deadline = time.time() + 2
        while time.time() < deadline:
            status = client.request({"version": 1, "action": "status", "operation_id": operation_id})
            if status.get("status") == "NEEDS_ATTENTION":
                break
            time.sleep(0.02)
        assert status["status"] == "NEEDS_ATTENTION"
        client.request({"version": 1, "action": "confirm", "operation_id": operation_id})
        deadline = time.time() + 2
        while time.time() < deadline:
            status = client.request({"version": 1, "action": "status", "operation_id": operation_id})
            if status.get("status") == "COMPLETED":
                break
            time.sleep(0.02)
        assert status["status"] == "COMPLETED"
        assert adapter.execute_calls == 1
        assert adapter.confirm_calls == 1
    finally:
        service.stop()


def test_fixed_cli_has_only_domain_actions():
    cli = FixedDomainCli(container_id="a" * 64)
    operation_id = str(uuid4())
    assert cli.argv("complete", operation_id)[-2:] == ["--operation-id", operation_id]
    assert cli.argv("complete", operation_id)[3:9] == [
        "a" * 64,
        "/usr/local/bin/remote-ops-runtime-env",
        "python",
        "-m",
        "app.cli",
        "resource-onboarding",
    ]
    with pytest.raises(Exception):
        cli.argv("shell", str(uuid4()))


def test_fixed_cli_preserves_only_bounded_domain_error_reason():
    operation_id = str(uuid4())

    class Completed:
        returncode = 1
        stdout = json.dumps({"result": "FAIL", "reason_code": "ACTOR_NOT_AUTHORIZED"}).encode() + b"\n"
        stderr = b"private backend trace must not cross boundary"

    cli = FixedDomainCli(container_id="a" * 64, runner=lambda *args, **kwargs: Completed())
    with pytest.raises(Exception) as error:
        cli.invoke("authorize", operation_id)
    assert getattr(error.value, "code", None) == "ACTOR_NOT_AUTHORIZED"

    class UnknownCompleted:
        returncode = 1
        stdout = b'{"result":"FAIL","reason_code":"arbitrary detail"}\n'
        stderr = b"secret"

    unknown = FixedDomainCli(container_id="a" * 64, runner=lambda *args, **kwargs: UnknownCompleted())
    with pytest.raises(Exception) as error:
        unknown.invoke("authorize", operation_id)
    assert getattr(error.value, "code", None) == "CONFIG_EFFECT_UNKNOWN"


def test_fixed_cli_reply_identity_is_exact():
    operation_id = str(uuid4())
    with pytest.raises(Exception):
        ProductionOnboardingAdapter._check_reply({"operation": {"id": operation_id}}, operation_id, 2)
    with pytest.raises(Exception):
        ProductionOnboardingAdapter._check_reply(
            {"operation": {"id": operation_id}, "generation": 2, "fence": {"generation": 3}},
            operation_id,
            2,
        )
    with pytest.raises(Exception):
        ProductionOnboardingAdapter._check_reply({"operation": {}}, operation_id)
    ProductionOnboardingAdapter._check_reply(
        {"operation": {"id": operation_id}, "generation": 2}, operation_id, 2
    )


def test_production_submission_preflight_requires_backend_facts():
    operation_id = str(uuid4())

    class Cli:
        def __init__(self, preflight):
            self.preflight = preflight

        def invoke(self, action, received_id, payload):
            assert action == "authorize" and received_id == operation_id and payload == {"preflight": True}
            return {
                "operation": {"id": operation_id, "mode": "CREATE", "status": "AWAITING_INPUT"},
                "preflight": self.preflight,
            }

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.cli = Cli(
        {
            "operation_id": operation_id,
            "actor_active": True,
            "mode": "CREATE",
            "reservation": True,
            "fresh_target": True,
        }
    )
    adapter.authorize_submission(operation_id, create_credentials())
    adapter.cli = Cli(
        {
            "operation_id": operation_id,
            "actor_active": False,
            "mode": "CREATE",
            "reservation": True,
            "fresh_target": True,
        }
    )
    with pytest.raises(Exception) as error:
        adapter.authorize_submission(operation_id, create_credentials())
    assert getattr(error.value, "code", None) == "ACTOR_NOT_AUTHORIZED"
    adapter.cli = Cli(
        {
            "operation_id": operation_id,
            "actor_active": True,
            "mode": "CREATE",
            "reservation": True,
            "fresh_target": True,
        }
    )
    with pytest.raises(Exception) as error:
        adapter.authorize_submission(
            operation_id,
            {"password": "p", "username_action": "KEEP", "domain_action": "KEEP"},
        )
    assert getattr(error.value, "code", None) == "INVALID_INPUT"


def test_submit_preflight_failure_does_not_create_durable_job(tmp_path: Path):
    class RejectAdapter(PassAdapter):
        def __init__(self):
            super().__init__()
            self.preflight_calls = 0

        def authorize_submission(self, operation_id, credentials):
            self.preflight_calls += 1
            raise __import__("runtime_release.onboarding", fromlist=["OnboardingEffectUnknown"]).OnboardingEffectUnknown("ACTOR_NOT_AUTHORIZED")

    adapter = RejectAdapter()
    service = OnboardingHostService(
        socket_path=tmp_path / "socket" / "control.sock",
        job_root=tmp_path / "jobs",
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: _proc_identity(__import__("os").getpid())),
        require_root=False,
    )
    operation_id = str(uuid4())
    with pytest.raises(Exception) as error:
        service._dispatch(
            {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
        )
    assert getattr(error.value, "code", None) == "ACTOR_NOT_AUTHORIZED"
    assert not (tmp_path / "jobs" / operation_id).exists()
    assert adapter.preflight_calls == 1


def test_terminal_replay_hmac_does_not_reauthorize_or_regress(tmp_path: Path):
    class RecordingAdapter(PassAdapter):
        def __init__(self):
            super().__init__()
            self.preflight_calls = 0

        def authorize_submission(self, operation_id, credentials):
            del operation_id, credentials
            self.preflight_calls += 1

    adapter = RecordingAdapter()
    service = OnboardingHostService(
        socket_path=tmp_path / "socket" / "control.sock",
        job_root=tmp_path / "jobs",
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: _proc_identity(__import__("os").getpid())),
        require_root=False,
    )
    operation_id = str(uuid4())
    first = service._dispatch(
        {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
    )
    assert first["accepted"] is True and adapter.preflight_calls == 1
    service.store.update_job(operation_id, status="COMPLETED", stage="COMPLETED")
    replay = service._dispatch(
        {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
    )
    assert replay["accepted"] is True and replay["replayed"] is True
    assert replay["status"] == "COMPLETED" and adapter.preflight_calls == 1


def test_ack_lost_replay_of_needs_attention_returns_original_job_without_progress(tmp_path: Path):
    class RecordingAdapter(PassAdapter):
        def __init__(self):
            super().__init__()
            self.preflight_calls = 0

        def authorize_submission(self, operation_id, credentials):
            del operation_id, credentials
            self.preflight_calls += 1

    adapter = RecordingAdapter()
    service = OnboardingHostService(
        socket_path=tmp_path / "socket" / "control.sock",
        job_root=tmp_path / "jobs",
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: _proc_identity(__import__("os").getpid())),
        require_root=False,
    )
    operation_id = str(uuid4())
    first = service._dispatch(
        {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
    )
    assert first["accepted"] is True and adapter.preflight_calls == 1
    service.store.update_job(operation_id, status="NEEDS_ATTENTION", stage="APPLYING_CATALOG", reason_code="CONFIG_EFFECT_UNKNOWN")
    queued_before = list(service._queue)
    replay = service._dispatch(
        {"version": 1, "action": "submit", "operation_id": operation_id, "credentials": create_credentials()}
    )
    assert replay["replayed"] is True
    assert replay["status"] == "NEEDS_ATTENTION"
    assert replay["sequence"] == service.store.load_job(operation_id)["sequence"]
    assert service._queue == queued_before and adapter.preflight_calls == 1 and adapter.execute_calls == 0


def test_shadow_catalog_preserves_unrelated_bytes(tmp_path: Path, monkeypatch):
    class Generator:
        class CatalogRecord:
            def __init__(self, connection_id, hostname, port, username, password, domain, ignore_certificate):
                self.connection_id = connection_id
                self.hostname = hostname
                self.port = port
                self.username = username
                self.password = password
                self.domain = domain
                self.ignore_certificate = ignore_certificate

        @staticmethod
        def _record_rows(record):
            rows = [
                f"connection.{record.connection_id}.protocol=rdp",
                f"connection.{record.connection_id}.parameter.hostname={record.hostname}",
                f"connection.{record.connection_id}.parameter.port={record.port}",
                f"connection.{record.connection_id}.parameter.username={record.username}",
                f"connection.{record.connection_id}.parameter.password={record.password}",
                f"connection.{record.connection_id}.parameter.security=nla",
            ]
            if record.domain:
                rows.append(f"connection.{record.connection_id}.parameter.domain={record.domain}")
            return rows

    catalog = tmp_path / "catalog.properties"
    catalog.write_bytes(
        b"# keep this comment\r\n"
        b"connection.old.protocol=rdp\r\n"
        b"connection.old.parameter.hostname=old.invalid\r\n"
        b"connection.old.parameter.port=3389\r\n"
        b"connection.old.parameter.username=old-user\r\n"
        b"connection.old.parameter.password=old-password\r\n"
        b"connection.old.parameter.security=nla\r\n"
        b"\r\n"
    )
    catalog.chmod(0o600)
    job_dir = tmp_path / "job"
    job_dir.mkdir(mode=0o700)
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.catalog_path = catalog
    monkeypatch.setattr(ProductionOnboardingAdapter, "_official_generator", staticmethod(lambda: Generator))
    candidate, connection_id = adapter._write_candidate(
        {"job_dir": str(job_dir)},
        {"hostname": "new.invalid", "port": 3389, "username": "new-user", "password": "new-password", "domain": None},
        {"mode": "CREATE", "target": {"connection_id": "new", "certificate_policy": "STRICT"}},
    )
    assert connection_id == "new"
    raw = candidate.read_bytes()
    assert b"# keep this comment\r\n" in raw and b"connection.old.parameter.password=old-password\r\n" in raw
    assert b"connection.new.parameter.password=new-password\r\n" in raw
    assert catalog.read_bytes().startswith(b"# keep this comment\r\n")


def test_credential_update_preserves_keep_bytes_and_only_changes_password(tmp_path: Path):
    catalog = tmp_path / "catalog.properties"
    catalog.write_bytes(
        b"# retain\r\n"
        b"connection.keep.protocol=rdp\r\n"
        b"connection.keep.parameter.hostname=old.invalid\r\n"
        b"connection.keep.parameter.port=3389\r\n"
        b"connection.keep.parameter.username=\\u0041\\ leading\\\\value\r\n"
        b"connection.keep.parameter.password=old-password\r\n"
        b"connection.keep.parameter.domain=OLD\\u0042\r\n"
        b"connection.keep.parameter.security=nla\r\n"
        b"connection.keep.parameter.ignore-cert=true\r\n"
    )
    catalog.chmod(0o600)
    job_dir = tmp_path / "job"
    job_dir.mkdir(mode=0o700)
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.catalog_path = catalog
    candidate, connection_id = adapter._write_candidate(
        {"job_dir": str(job_dir)},
        {"password": "new-password", "username_action": "KEEP", "domain_action": "KEEP"},
        {
            "mode": "CREDENTIAL_UPDATE",
            "target": {"connection_id": "keep", "certificate_policy": "STRICT"},
        },
    )
    assert connection_id == "keep"
    raw = candidate.read_bytes()
    assert b"connection.keep.parameter.password=new-password\r\n" in raw
    assert b"connection.keep.parameter.username=\\u0041\\ leading\\\\value\r\n" in raw
    assert b"connection.keep.parameter.domain=OLD\\u0042\r\n" in raw
    assert b"connection.keep.parameter.hostname=old.invalid\r\n" in raw
    assert b"connection.keep.parameter.ignore-cert=true\r\n" in raw
    (job_dir / "set").mkdir(mode=0o700)
    set_candidate, _ = adapter._write_candidate(
        {"job_dir": str(job_dir / "set")},
        {"password": "set-password", "username_action": "SET", "username": "new-user", "domain_action": "SET", "domain": "NEW"},
        {"mode": "CREDENTIAL_UPDATE", "target": {"connection_id": "keep", "certificate_policy": "STRICT"}},
    )
    set_raw = set_candidate.read_bytes()
    assert b"connection.keep.parameter.username=new-user\r\n" in set_raw
    assert b"connection.keep.parameter.domain=NEW\r\n" in set_raw
    (job_dir / "clear").mkdir(mode=0o700)
    clear_candidate, _ = adapter._write_candidate(
        {"job_dir": str(job_dir / "clear")},
        {"password": "clear-password", "username_action": "KEEP", "domain_action": "CLEAR"},
        {"mode": "CREDENTIAL_UPDATE", "target": {"connection_id": "keep", "certificate_policy": "STRICT"}},
    )
    assert b"connection.keep.parameter.domain=" not in clear_candidate.read_bytes()


def test_empty_old_declarations_are_a_valid_producer_approval(tmp_path: Path):
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    path = adapter._write_declarations(
        {"job_dir": str(tmp_path)},
        {},
        [],
    )
    assert json.loads(path.read_text(encoding="utf-8"))["declarations"] == []


def test_root_inspect_projection_is_fail_closed_without_runtime_identity():
    from types import SimpleNamespace

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.config_workflow = SimpleNamespace(current_config_evidence=lambda *args, **kwargs: True)
    adapter.cli = FixedDomainCli(container_id="a" * 64)
    adapter.reader = None
    job = {
        "operation_id": str(uuid4()),
        "formal_operation_id": str(uuid4()),
        "old_declarations": [],
        "new_declarations": [],
        "shadow_declarations": [],
        "active_declarations": [],
        "candidate_catalog": "C:/private/candidate.properties",
        "roles_verified": False,
    }
    payload = adapter._root_inspect_payload(job, 3)
    assert payload["evidence_source"] == "ROOT_CONFIG_JOURNAL_V1"
    assert payload["evidence_generation"] == 3
    assert payload["roles_verified"] is False
    assert payload["effects_verified"] is False
    assert "password" not in payload and "credentials" not in payload


def test_resume_confirmation_submits_typed_root_proof_before_config_cas(tmp_path: Path):
    operation_id = str(uuid4())
    candidate = tmp_path / "candidate.properties"
    candidate.write_bytes(b"candidate\n")
    store = JobStore(tmp_path / "jobs", require_root=False)
    store.create_or_replay(operation_id, create_credentials())
    store.update_job(
        operation_id,
        status="NEEDS_ATTENTION",
        stage="VERIFYING_JAVA",
        host_phase="active",
        generation=1,
        active_formal_operation_id=str(uuid4()),
        candidate_catalog=str(candidate),
    )

    class Reader:
        def loaded_catalog(self):
            return sha256(candidate.read_bytes()), {"id": "java"}

    class Workflow:
        current_config_evidence = staticmethod(lambda *args, **kwargs: True)
        root_role_evidence = staticmethod(lambda *args, **kwargs: True)
        confirm = staticmethod(lambda **kwargs: {"status": "NEEDS_ATTENTION"})

    class Cli:
        def __init__(self):
            self.payloads = []

        @staticmethod
        def argv(action, operation_id):
            return ["fixed", action, operation_id]

        def invoke(self, action, operation_id, payload):
            self.payloads.append((action, payload))
            response = {
                "operation": {"id": operation_id, "status": "REGISTERING"},
                "generation": 1,
                "fence": {"generation": 1},
            }
            response.update({
                key: payload.get(key)
                for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")
            })
            return response

    cli = Cli()
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.cli = cli
    adapter.reader = Reader()
    adapter.config_workflow = Workflow()
    context = __import__("runtime_release.onboarding", fromlist=["ExecutionContext"]).ExecutionContext(store, operation_id)
    context.intent(stage=OnboardingStage.VERIFYING_JAVA.value, argv=["bounded", "resume"], effect="resume-observation")
    context.result(stage=OnboardingStage.VERIFYING_JAVA.value, result={"status": "COMPLETED"})
    result = adapter._resume_tail(store.load_job(operation_id), context)
    assert result.status == "NEEDS_ATTENTION"
    assert cli.payloads[0][0] == "inspect"
    assert cli.payloads[0][1]["evidence_source"] == "ROOT_CONFIG_JOURNAL_V1"
    assert cli.payloads[0][1]["roles_verified"] is True


@pytest.mark.skipif(os.name != "posix" or os.geteuid() != 0, reason="Linux flock/socket lifecycle")
def test_second_service_and_socket_replacement_cannot_take_over_job_root(tmp_path: Path):
    identity = __import__("runtime_release.onboarding", fromlist=["_proc_identity"])._proc_identity(os.getpid())

    class SlowAdapter:
        def __init__(self):
            self.started = __import__("threading").Event()
            self.release = __import__("threading").Event()

        def authorize_submission(self, operation_id, credentials):
            del operation_id, credentials

        def execute(self, job, credentials, context):
            self.started.set()
            self.release.wait(5)
            return AdapterResult("PASS", OnboardingStage.COMPLETED.value)

        def confirm(self, job, credentials, context):
            return AdapterResult("NEEDS_ATTENTION", OnboardingStage.NEEDS_ATTENTION.value, "CONFIRMATION_REQUIRED")

    adapter = SlowAdapter()
    job_root = tmp_path / "jobs"
    socket_one = tmp_path / "socket-one" / "control.sock"
    service = OnboardingHostService(
        socket_path=socket_one,
        job_root=job_root,
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: identity),
        require_root=False,
        poll_interval=0.05,
    )
    service.start()
    client = OnboardingSocketClient(socket_one)
    client.request({"version": 1, "action": "submit", "operation_id": str(uuid4()), "credentials": create_credentials()})
    assert adapter.started.wait(2)
    service.stop()
    second = OnboardingHostService(
        socket_path=tmp_path / "socket-two" / "control.sock",
        job_root=job_root,
        adapter=SlowAdapter(),
        peer_verifier=ProcPeerIdentityVerifier(lambda: identity),
        require_root=False,
    )
    with pytest.raises(Exception):
        second.start()
    replacement = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    socket_one.unlink()
    replacement.bind(str(socket_one))
    adapter.release.set()
    service.stop()
    assert socket_one.exists()
    replacement.close()
    socket_one.unlink()


def test_authorize_keeps_old_unregistered_and_exception_declarations(tmp_path: Path):
    class Cli:
        container_provider = None

        @staticmethod
        def argv(action, operation_id):
            return ["fixed", action, operation_id]

        @staticmethod
        def invoke(action, operation_id, payload):
            assert action == "authorize"
            return {
                "operation": {
                    "id": operation_id,
                    "mode": "CREATE",
                    "proxmox_node": "node-a",
                    "proxmox_vm_id": 7,
                    "connection_id": "new-cid",
                    "declarations": [
                        {
                            "provider": "primary",
                            "proxmox_node": "node-a",
                            "proxmox_vm_id": 7,
                            "connection_id": "new-cid",
                            "certificate_policy": "STRICT",
                        }
                    ],
                }
            }

    class Workflow:
        @staticmethod
        def current_declarations():
            return [
                {
                    "provider": "primary",
                    "proxmox_node": "old-node",
                    "proxmox_vm_id": 8,
                    "connection_id": "old-cid",
                    "certificate_policy": "TEST_DEDICATED_EXCEPTION",
                }
            ]

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.cli = Cli()
    adapter.config_workflow = Workflow()
    store = JobStore(tmp_path / "jobs", require_root=False)
    operation_id = str(uuid4())
    store.create_or_replay(operation_id, create_credentials())
    context = __import__("runtime_release.onboarding", fromlist=["ExecutionContext"]).ExecutionContext(store, operation_id)
    adapter_result = adapter._authorized(operation_id, context)
    assert adapter_result["mode"] == "CREATE"
    saved = store.load_job(operation_id)
    assert {item["connection_id"] for item in saved["old_declarations"]} == {"old-cid"}
    assert {item["connection_id"] for item in saved["new_declarations"]} == {"new-cid"}
    assert {item["connection_id"] for item in saved["active_declarations"]} == {"old-cid", "new-cid"}
    assert saved["old_declarations"][0]["certificate_policy"] == "TEST_DEDICATED_EXCEPTION"


@pytest.mark.skipif(os.name != "posix", reason="official producer durability is POSIX-only")
def test_production_adapter_uses_real_official_producer_for_staged_and_active(tmp_path: Path):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_c2_sources import Reader, input_files

    catalog, approval = input_files(tmp_path)
    reader = Reader(catalog)
    adapter = ProductionOnboardingAdapter(
        runtime_root=tmp_path,
        environment="synthetic",
        source_commit="a" * 40,
        catalog_path=catalog,
        cli=FixedDomainCli(container_id="a" * 64),
        reader=reader,
        provider_values=reader.provider_values,
    )
    job = {"job_dir": str(tmp_path / "job")}
    (tmp_path / "job").mkdir(mode=0o700)
    staged = adapter._produce_state(
        job=job,
        candidate=catalog,
        approval=approval,
        output=tmp_path / "job" / "producer-staged",
        authorized={},
        state="STAGED",
    )
    active = adapter._produce_state(
        job=job,
        candidate=catalog,
        approval=approval,
        output=tmp_path / "job" / "producer-active",
        authorized={},
        state="ACTIVE",
    )
    staged_values = json.loads(Path(staged["output_path"]).read_text())
    active_values = json.loads(Path(active["output_path"]).read_text())
    assert staged_values["APP_REGISTRATION_ENABLED"] == "false"
    assert active_values["APP_REGISTRATION_ENABLED"] == "true"
    assert "synthetic-password" not in staged_values["APP_REGISTRATION_SOURCE_JSON"]


def test_config_workflow_binds_real_role_snapshot_to_normal_config_calls(tmp_path: Path):
    from types import SimpleNamespace

    from runtime_release.config import ConfigRevision, SourceIdentity, _render_env_text, import_actual
    from test_runtime_release_config import actual_values, role_snapshots

    source = SourceIdentity(str(tmp_path), "a" * 40, "b" * 64)
    base = ConfigRevision.from_draft(
        "base",
        import_actual(
            actual_values(),
            environment="synthetic",
            source=source,
            role_values=role_snapshots(actual=True),
        ),
    )
    registry = tmp_path / "registry"
    revisions = registry / "revisions"
    revisions.mkdir(parents=True)
    catalog = tmp_path / "catalog.properties"
    catalog.write_text("connection.old.protocol=rdp\n", encoding="ascii")
    source_values = tmp_path / "source-values.json"
    source_values.write_text("{}", encoding="ascii")
    env_values = actual_values()
    (tmp_path / ".env").write_text(_render_env_text(env_values), encoding="utf-8")
    (tmp_path / ".env").chmod(0o600)
    calls: list[str] = []

    class Store:
        def __init__(self):
            self.revisions = revisions

        @staticmethod
        def current():
            return SimpleNamespace(revision="base")

        @staticmethod
        def read_revision(value):
            return base

    class App:
        registry_root = registry
        environment = "synthetic"
        version_root = tmp_path

        def __init__(self):
            self.store = Store()

        def config_import(self, *, snapshot, revision, registration_source):
            payload = json.loads(Path(snapshot).read_text(encoding="utf-8"))
            assert isinstance(payload["role_values"], dict)
            assert all(isinstance(item, dict) for item in payload["role_values"].values())
            calls.append("config_import")
            (revisions / f"{revision}.json").write_text("{}", encoding="ascii")

        def configplan(self, **kwargs):
            calls.append("configplan")
            return {
                "config_plan": {"plan_id": "plan", "plan_fingerprint": "f"},
                "operation_plan": {
                    "version": 1,
                    "operation_id": str(uuid4()),
                    "kind": "config",
                    "environment": "synthetic",
                    "project": "synthetic",
                    "target_revision": kwargs["target_revision"],
                    "version_root": str(tmp_path),
                    "source_commit": "a" * 40,
                    "services": ["api"],
                    "need_drain": [],
                    "base_revision": "base",
                    "metadata": {},
                },
            }

        def apply(self, plan):
            calls.append("apply")
            return {"status": "COMMITTED", "operation_id": plan["operation_plan"]["operation_id"]}

    workflow = __import__("runtime_release.onboarding", fromlist=["RuntimeApplicationConfigWorkflow"]).RuntimeApplicationConfigWorkflow(
        application=App(), catalog_path=catalog
    )
    result = workflow.apply(
        operation_id=str(uuid4()),
        generation=1,
        source_values=source_values,
        candidate_catalog=catalog,
        mode="CREATE",
        phase="staged-off",
        catalog_path=catalog,
    )
    assert result["status"] == "COMMITTED"
    assert calls == ["config_import", "configplan", "apply"]
