from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import stat
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.proxmox import control as control_module
from app.proxmox.control import ControlError, execute, status, validate_request
from test_fe01220_control import _proof_request, _request, _session
from test_fe01220_control_entrypoints import _wrapper_namespace

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "deploy/p2-003/scripts/proxmox-refresh-env.py"


def helper():
    spec = importlib.util.spec_from_file_location("env_transaction", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("phase", ["PREFLIGHT", "APPLY"])
def test_enabled_same_cid_phase_still_checks_false_fence_and_activity(phase):
    worker = "a" * 64
    request = _proof_request(
        _request("enable", worker=worker, worker_state="ENABLED"),
        phase=phase,
        preflight_ok=phase == "APPLY",
        preflight_worker_id=worker,
    )
    validate_request(request)
    session, engine = _session()
    try:
        assert status(session, activation_preflight=True).values["enabled"] is False
        if phase == "APPLY":
            assert execute(session, request).code == "CONTROL_CHANGED"
            with pytest.raises(ControlError):
                status(session, activation_preflight=True)
    finally:
        session.close()
        engine.dispose()


@pytest.mark.parametrize("value", [b"false", b"true", b"'false'", b'"true"'])
def test_single_key_bytes_preserve_all_other_lines(value):
    prefix = b"#\xe8\x84\xb1\xe6\x95\x8f\r\nTOKEN=SYNTHETIC\r\n"
    raw = prefix + b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=" + value + b" # mode\r\nLAST=yes"
    changed = helper().enabled_bytes(raw)
    assert changed == prefix + b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true # mode\r\nLAST=yes"
    assert helper().enabled_value(changed) is True


@pytest.mark.parametrize(
    "raw",
    [
        b"OTHER=true\n",
        b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false\n"
        b" export APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=true\n",
        b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=unknown\n",
    ],
)
def test_env_missing_duplicate_and_unknown_are_rejected(raw):
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        helper().enabled_bytes(raw)


def test_env_helper_is_a_trusted_input(monkeypatch):
    namespace = _wrapper_namespace(monkeypatch)
    assert "scripts/proxmox-refresh-env.py" in namespace["input_paths"]


class FileAdapter:
    """Owned Windows byte/replace adapter. POSIX uid/mode/dirfd remain unproved."""

    def __init__(self, owned):
        self.owned = owned
        self.directories = {}
        self.files = {}
        self.calls = []
        self.next_fd = 1000000
        self.fail_replace = False
        self.fail_fsync = False
        self.fail_directory_after_publish = False
        self.env_published = False
        self.bad_link = False
        self.name = "posix"
        self.O_NOFOLLOW = 1 << 24

    def __getattr__(self, name):
        return getattr(os, name)

    def resolve(self, name, dir_fd):
        assert dir_fd in self.directories
        assert Path(name).name == name and name not in {".", ".."}
        return self.directories[dir_fd] / name

    def directory(self, path):
        assert Path(path).is_relative_to(self.owned)
        info = os.stat(path)
        fd = self.next_fd
        self.next_fd += 1
        self.directories[fd] = Path(path)
        return fd, ((info.st_dev, info.st_ino, 0, 0, 0o700),)

    def open(self, name, flags, mode=0o777, *, dir_fd):
        path = self.resolve(name, dir_fd)
        assert flags & self.O_NOFOLLOW
        if flags & os.O_CREAT:
            assert flags & os.O_EXCL and mode == 0o600
        if path.is_symlink():
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        fd = os.open(path, (flags & ~self.O_NOFOLLOW) | getattr(os, "O_BINARY", 0), mode)
        self.files[fd] = path
        self.calls.append(("open", name, flags))
        return fd

    def info(self, path, directory=False):
        original = os.stat(path, follow_symlinks=False)
        return SimpleNamespace(
            st_dev=original.st_dev,
            st_ino=original.st_ino,
            st_uid=0,
            st_gid=0,
            st_mode=(stat.S_IFDIR | 0o700) if directory else (stat.S_IFREG | 0o600),
            st_nlink=2 if self.bad_link and path.name == ".env" else original.st_nlink,
            st_size=original.st_size,
            st_mtime_ns=original.st_mtime_ns,
        )

    def fstat(self, fd):
        return (
            self.info(self.directories[fd], True)
            if fd in self.directories
            else self.info(self.files[fd])
        )

    def stat(self, name, *, dir_fd, follow_symlinks):
        assert follow_symlinks is False
        return self.info(self.resolve(name, dir_fd))

    def fchown(self, fd, uid, gid):
        assert fd in self.files and uid == gid == 0
        self.calls.append(("owner", uid, gid))

    def fchmod(self, fd, mode):
        assert fd in self.files and mode == 0o600
        self.calls.append(("mode", mode))

    def fsync(self, fd):
        self.calls.append(("fsync", "dir" if fd in self.directories else "file"))
        if self.fail_fsync or (
            self.fail_directory_after_publish and self.env_published and fd in self.directories
        ):
            raise OSError("SYNTHETIC_FSYNC_FAILURE")
        if fd in self.files:
            os.fsync(fd)

    def close(self, fd):
        if fd in self.directories:
            del self.directories[fd]
        else:
            self.files.pop(fd)
            os.close(fd)

    def replace(self, src, dst, *, src_dir_fd, dst_dir_fd):
        assert src_dir_fd == dst_dir_fd
        self.calls.append(("replace", src, dst))
        if self.fail_replace:
            raise OSError("SYNTHETIC_REPLACE_FAILURE")
        os.replace(self.resolve(src, src_dir_fd), self.resolve(dst, dst_dir_fd))
        if dst == ".env":
            self.env_published = True

    def unlink(self, name, *, dir_fd):
        os.unlink(self.resolve(name, dir_fd))


@pytest.fixture
def transaction(tmp_path, monkeypatch):
    module = helper()
    adapter = FileAdapter(tmp_path)
    root = tmp_path / "project"
    root.mkdir()
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    path = root / ".env"
    path.write_bytes(
        b"SECRET=SYNTHETIC\r\nAPP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false\r\nOTHER=value"
    )
    monkeypatch.setattr(module, "os", adapter)
    monkeypatch.setattr(module, "_open_directory", adapter.directory)
    before = module.snapshot(path)
    assert before["raw"] == path.read_bytes()
    change = module.prepare(path, recovery, str(uuid.uuid4()), before, lambda: None)
    yield module, adapter, path, change
    assert not adapter.files and not adapter.directories


def test_actual_byte_atomic_replace_and_original_restore(transaction):
    module, adapter, path, change = transaction
    after = module.persist(change, lambda: None)
    assert after["raw"] == module.enabled_bytes(change["before"]["raw"])
    assert after["identity"][1] != change["before"]["identity"][1]
    assert after["identity"][2:6] == change["before"]["identity"][2:6]
    replace_index = next(
        i for i, call in enumerate(adapter.calls) if call[0] == "replace" and call[2] == ".env"
    )
    assert ("fsync", "file") in adapter.calls[:replace_index]
    assert ("fsync", "dir") in adapter.calls[replace_index:]
    restored = module.restore(change, lambda: None)
    assert restored["raw"] == change["before"]["raw"] == path.read_bytes()


@pytest.mark.parametrize("failure", ["replace", "fsync", "hardlink", "external", "parent"])
def test_file_failures_and_drift_preserve_original_backup(transaction, failure):
    module, adapter, path, change = transaction
    before = change["before"]["raw"]
    if failure == "replace":
        adapter.fail_replace = True
    elif failure == "fsync":
        adapter.fail_fsync = True
    elif failure == "hardlink":
        adapter.bad_link = True
    elif failure == "external":
        path.write_bytes(before + b"\nUNRELATED=changed")
    else:
        moved = path.parent.with_name("moved")
        path.parent.rename(moved)
        path.parent.mkdir()
        path.write_bytes(before)
    with pytest.raises((RuntimeError, OSError)):
        module.persist(change, lambda: None)
    assert (change["recovery"] / change["backup"]).read_bytes() == before


def test_restore_refuses_external_environment_change(transaction):
    module, _, path, change = transaction
    module.persist(change, lambda: None)
    path.write_bytes(path.read_bytes() + b"\nEXTERNAL=keep")
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        module.restore(change, lambda: None)
    assert b"EXTERNAL=keep" in path.read_bytes()


@pytest.fixture
def wrapper(transaction, monkeypatch):
    module, adapter, path, _ = transaction
    namespace = _wrapper_namespace(monkeypatch)
    namespace["production_load_env_helper"] = namespace["load_env_helper"]
    recovery = path.parent.parent / "wrapper-recovery"
    recovery.mkdir()
    for relative in namespace["input_paths"]:
        candidate = path.parent / relative
        if relative != ".env":
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_text("SYNTHETIC_INPUT_" + relative, encoding="utf-8")

    def collect():
        result = {}
        for relative in namespace["input_paths"]:
            candidate = path.parent / relative
            info = adapter.info(candidate)
            parent = adapter.info(candidate.parent, True)
            result[relative] = {
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(),
                "identity": module.file_identity(info),
                "parent": (parent.st_dev, parent.st_ino, parent.st_uid, parent.st_gid, 0o700),
            }
        return result

    namespace.update(
        root=path.parent,
        gate_dir=recovery,
        action="enable",
        reason="ACTIVATION_BEGIN",
        deadline=namespace["time"].monotonic() + 180,
        collect_inputs=collect,
        assert_lock=lambda: None,
        env_helper=module,
        load_env_helper=lambda: module,
        load_identity=lambda: None,
        compose_prefix=lambda: ["docker", "compose", "CONTROLLED"],
        ensure_gate_directory=lambda: None,
    )
    namespace["initialize_inputs"]()
    return namespace, module, adapter, path


@pytest.mark.parametrize("state", ["ENABLED", "DISABLED", "STOPPED"])
@pytest.mark.parametrize("env_true", [True, False])
def test_enable_matrix_persists_and_uses_only_expected_worker_action(wrapper, state, env_true):
    namespace, module, _, path = wrapper
    if env_true:
        path.write_bytes(module.enabled_bytes(path.read_bytes()))
        namespace["initialize_inputs"]()
    old = "a" * 64
    new = old if state == "ENABLED" else "b" * 64
    events = []
    count = 0
    initial_fp = namespace["input_fingerprint"]

    def enumerate_worker():
        nonlocal count
        count += 1
        current = state if count <= 2 else "ENABLED"
        namespace.update(
            worker_id=old if count <= 2 else new,
            worker_env_state=current,
            worker_valid=True,
            worker_healthy=True,
        )
        return True

    def external(_cap, argv, **kwargs):
        if argv[:1] == ["bash"]:
            assert argv[-1].endswith("ubuntu-preflight.sh")
        else:
            assert argv == [
                "docker",
                "compose",
                "CONTROLLED",
                "up",
                "-d",
                "--pull",
                "never",
                "--no-build",
                "--no-deps",
                "--force-recreate",
                "--wait",
                "--wait-timeout",
                "95",
                "proxmox-refresh-worker",
            ]
            assert "env" not in kwargs
        events.append(("external", argv))
        return 0, path

    def admin(kind, **kwargs):
        events.append(("admin", kind, kwargs, namespace["input_fingerprint"]))
        if kind == "inspect":
            assert kwargs == dict(
                phase="PREFLIGHT", previous=old, preflight_ok=False, mode="preflight"
            )
            return (
                0,
                path,
                dict(RESULT="PASS", CODE="ACTIVATION_PREFLIGHT_OK", FENCE_STATE="CONFIRMED_FALSE"),
            )
        assert kwargs == dict(phase="APPLY", previous=old, preflight_ok=True)
        assert module.enabled_value(path.read_bytes())
        return 0, path, dict(RESULT="PASS", CODE="CONTROL_CHANGED", FENCE_STATE="CONFIRMED_TRUE")

    namespace.update(
        enumerate_worker=enumerate_worker,
        run_external=external,
        admin_command=admin,
        write_gate=lambda phase, **_kw: events.append(("gate", phase)),
        clear_gate=lambda: events.append(("clear",)),
    )
    namespace["run_enable"]()
    assert namespace["result"] == "PASS" and namespace["code"] == "ENABLE_CONFIRMED"
    assert namespace["residual_present"] is False
    assert module.enabled_value(path.read_bytes())
    assert sum("up" in e[1] for e in events if e[0] == "external") == int(state != "ENABLED")
    if not env_true:
        assert namespace["input_fingerprint"] != initial_fp
    assert events[-1] == ("clear",)


def test_rebind_refuses_other_input_drift_and_unowned_env_change(wrapper):
    namespace, module, _, path = wrapper
    before = module.snapshot(path)
    change = module.prepare(
        path, namespace["gate_dir"], namespace["operation_id"], before, lambda: None
    )
    namespace["env_change"] = change
    after = module.persist(change, lambda: None)
    original_fp = namespace["input_fingerprint"]
    other = path.parent / "docker-compose.yml"
    other.write_text("EXTERNAL_CHANGED")
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        namespace["rebind_env"](after)
    assert namespace["input_fingerprint"] == original_fp


@pytest.mark.parametrize(
    "failure",
    ["known_false", "db_true", "unknown", "restore_failure", "pending", "worker_unhealthy"],
)
def test_enable_failure_recovery_never_writes_database_false_or_replays(wrapper, failure):
    namespace, module, adapter, path = wrapper
    before = path.read_bytes()
    worker = "a" * 64
    stopped = False
    events = []

    def enumerate_worker():
        namespace.update(
            worker_id=worker,
            worker_env_state="STOPPED" if stopped else "ENABLED",
            worker_valid=True,
            worker_healthy=True,
        )
        return True

    def external(_cap, argv, **_kwargs):
        nonlocal stopped
        if argv[:1] == ["bash"]:
            assert argv[-1].endswith("ubuntu-preflight.sh")
        else:
            assert argv == ["docker", "stop", "--time", "5", worker]
            stopped = True
        events.append(("external", tuple(argv)))
        return 0, path

    def admin(kind, **kwargs):
        events.append(("admin", kind, kwargs))
        if kind == "apply":
            if failure == "restore_failure":
                adapter.fail_replace = True
            return (
                1,
                path,
                dict(
                    RESULT="FAIL",
                    CODE="CONTROL_COMMIT_UNKNOWN" if failure == "unknown" else "CONTROL_REJECTED",
                    FENCE_STATE="UNKNOWN",
                ),
            )
        if kind == "scheduler":
            assert kwargs == {"owner": ""}
            return 3, path, {}
        if kwargs["mode"] == "preflight":
            return (
                0,
                path,
                dict(RESULT="PASS", CODE="ACTIVATION_PREFLIGHT_OK", FENCE_STATE="CONFIRMED_FALSE"),
            )
        if kwargs["mode"] == "fence":
            return (
                0,
                path,
                dict(
                    RESULT="PASS",
                    CODE="FENCE_READ_OK",
                    FENCE_STATE="CONFIRMED_TRUE"
                    if failure == "db_true"
                    else "UNKNOWN"
                    if failure == "unknown"
                    else "CONFIRMED_FALSE",
                ),
            )
        assert kwargs["mode"] == "drain"
        return (
            0,
            path,
            dict(
                RESULT="PASS",
                CODE="DRAIN_SNAPSHOT_OK",
                FENCE_STATE="CONFIRMED_FALSE",
                DRAIN_STATE="PENDING" if failure == "pending" else "CONFIRMED",
            ),
        )

    namespace.update(
        enumerate_worker=enumerate_worker,
        run_external=external,
        admin_command=admin,
        write_gate=lambda phase, **_kw: events.append(("gate", phase)),
        clear_gate=lambda: events.append(("clear",)),
    )
    if failure == "worker_unhealthy":
        count = 0

        def unhealthy():
            nonlocal count
            count += 1
            enumerate_worker()
            namespace["worker_healthy"] = count < 3
            return True

        namespace["enumerate_worker"] = unhealthy
    with pytest.raises(
        RuntimeError,
        match="CONTROL_ENV_RESTORE_FAILED"
        if failure == "restore_failure"
        else "CONTROL_WORKER_IDENTITY_UNKNOWN"
        if failure == "worker_unhealthy"
        else "CONTROL_COMMIT_UNKNOWN"
        if failure == "unknown"
        else "CONTROL_REJECTED",
    ):
        namespace["run_enable"]()
    assert stopped and namespace["result"] == "FAIL"
    assert sum(e[0] == "admin" and e[1] == "apply" for e in events) == int(
        failure != "worker_unhealthy"
    )
    assert not any(e[0] == "admin" and e[1] == "disable" for e in events)
    if failure in {"known_false", "worker_unhealthy"}:
        assert path.read_bytes() == before
        assert namespace["residual_present"] is False
        assert events[-1] == ("clear",)
    else:
        assert module.enabled_value(path.read_bytes())
        assert namespace["residual_present"] is True
        change = namespace["env_change"]
        assert (change["recovery"] / change["backup"]).read_bytes() == before


@pytest.mark.parametrize("kind", ["db_true", "unhealthy", "unknown_identity"])
def test_preflight_rejects_before_environment_write(wrapper, kind):
    namespace, _, _, path = wrapper
    before = path.read_bytes()
    events = []

    def enumeration():
        namespace.update(
            worker_id="a" * 64,
            worker_env_state="ENABLED",
            worker_valid=True,
            worker_healthy=kind != "unhealthy",
        )
        return kind != "unknown_identity"

    namespace.update(
        enumerate_worker=enumeration,
        run_external=lambda *_a, **_k: (0, path),
        admin_command=lambda *_a, **_k: (
            1,
            path,
            dict(RESULT="FAIL", CODE="CONTROL_ALREADY_ENABLED", FENCE_STATE="CONFIRMED_TRUE"),
        ),
        write_gate=lambda *_a, **_k: events.append("gate"),
    )
    with pytest.raises(RuntimeError):
        namespace["run_enable"]()
    assert path.read_bytes() == before and events == []


def test_real_hardlink_is_rejected_before_mutation(transaction):
    module, _, path, change = transaction
    os.link(path, path.with_name("alias"))
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        module.persist(change, lambda: None)
    assert path.read_bytes() == change["before"]["raw"]


def test_directory_fsync_failure_after_publish_keeps_durable_backup(transaction):
    module, adapter, path, change = transaction
    adapter.fail_directory_after_publish = True
    with pytest.raises(OSError):
        module.persist(change, lambda: None)
    assert module.enabled_value(path.read_bytes())
    assert (change["recovery"] / change["backup"]).read_bytes() == change["before"]["raw"]
    assert (
        change["after"] == change["before"]
    )  # Receipt never falsely claims completed publication.


def test_unowned_env_rebind_cannot_trust_other_key_changes(wrapper):
    namespace, module, _, path = wrapper
    before = module.snapshot(path)
    change = module.prepare(
        path, namespace["gate_dir"], namespace["operation_id"], before, lambda: None
    )
    namespace["env_change"] = change
    module.persist(change, lambda: None)
    path.write_bytes(path.read_bytes() + b"\nUNRELATED=changed")
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        namespace["rebind_env"](module.snapshot(path))


def test_helper_bytes_are_checked_before_execution(wrapper):
    namespace, _, adapter, path = wrapper
    namespace["read_trusted_input"] = lambda relative: (
        b"raise AssertionError('MUST_NOT_EXECUTE')",
        adapter.info(path.parent / relative),
    )
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        namespace["production_load_env_helper"]()


def test_env_rebind_rejects_old_apply_proof_and_accepts_precise_new_proof(wrapper, monkeypatch):
    namespace, module, _, path = wrapper
    lock = path.parent / "lock"
    lock.write_bytes(b"")
    proof = path.parent / "proof.json"
    metadata = lock.stat()
    request = _proof_request(
        _request(
            "enable",
            operation_id=namespace["operation_id"],
            worker="a" * 64,
            worker_state="ENABLED",
        ),
        preflight_worker_id="a" * 64,
    )
    request = replace(request, input_fingerprint=namespace["input_fingerprint"])
    monkeypatch.setattr(control_module, "CONTROL_LOCK_PATH", str(lock))
    monkeypatch.setattr(control_module, "CONTROL_ATTESTATION_PATH", str(proof))
    monkeypatch.setenv("REMOTE_OPS_CONTROL_ATTESTATION_PATH", str(proof))

    def write_proof(request):
        payload = control_module._attestation_payload(
            request, lock_inode=f"{metadata.st_dev}:{metadata.st_ino}"
        )
        payload["attestation_hash"] = control_module._attestation_hash(payload)
        proof.write_text(json.dumps(payload), encoding="utf-8")

    write_proof(request)
    control_module._validate_wrapper_attestation(request)
    before = module.snapshot(path)
    namespace["env_change"] = module.prepare(
        path, namespace["gate_dir"], namespace["operation_id"], before, lambda: None
    )
    namespace["rebind_env"](module.persist(namespace["env_change"], lambda: None))
    changed = replace(request, input_fingerprint=namespace["input_fingerprint"])
    assert changed.input_fingerprint != request.input_fingerprint
    with pytest.raises(ControlError, match="CONTROL_ATTESTATION_INVALID"):
        control_module._validate_wrapper_attestation(changed)
    write_proof(changed)
    control_module._validate_wrapper_attestation(changed)


def test_private_recovery_record_external_edit_is_not_overwritten(transaction):
    module, _, path, change = transaction
    record = change["recovery"] / change["record"]
    record.write_text("EXTERNAL_RECOVERY_RECORD", encoding="utf-8")
    with pytest.raises(RuntimeError, match="CONTROL_INPUT_CHANGED"):
        module.persist(change, lambda: None)
    assert record.read_text() == "EXTERNAL_RECOVERY_RECORD"
    assert path.read_bytes() == change["before"]["raw"]


@pytest.mark.parametrize("state", ["ENABLED", "DISABLED", "STOPPED"])
@pytest.mark.parametrize("env_true", [True, False])
def test_db_true_matrix_has_no_file_or_worker_mutation(wrapper, state, env_true):
    namespace, module, _, path = wrapper
    if env_true:
        path.write_bytes(module.enabled_bytes(path.read_bytes()))
        namespace["initialize_inputs"]()
    before = path.read_bytes()
    events = []

    def enumerate_worker():
        namespace.update(
            worker_id="a" * 64, worker_env_state=state, worker_valid=True, worker_healthy=True
        )
        return True

    def external(_cap, argv, **_kw):
        assert argv[:1] == ["bash"]
        return 0, path

    namespace.update(
        enumerate_worker=enumerate_worker,
        run_external=external,
        admin_command=lambda *_a, **_kw: (
            1,
            path,
            dict(RESULT="FAIL", CODE="CONTROL_ALREADY_ENABLED", FENCE_STATE="CONFIRMED_TRUE"),
        ),
        write_gate=lambda *_a, **_kw: events.append("gate"),
    )
    with pytest.raises(RuntimeError, match="CONTROL_ALREADY_ENABLED"):
        namespace["run_enable"]()
    assert path.read_bytes() == before and events == []


def test_same_cid_does_not_bypass_live_protected_control_row():
    session, engine = _session()
    request = _proof_request(
        _request("enable", worker="a" * 64, worker_state="ENABLED"), preflight_worker_id="a" * 64
    )
    try:
        from app.db.models import ProxmoxRefreshControl

        session.get(ProxmoxRefreshControl, 1).time_block = True
        session.commit()
        with pytest.raises(ControlError):
            status(session, activation_preflight=True)
        assert execute(session, request).code == "CONTROL_REJECTED"
        assert session.get(ProxmoxRefreshControl, 1).enabled is False
    finally:
        session.close()
        engine.dispose()


def move_recovery_directory(adapter, recovery):
    moved = recovery.with_name(recovery.name + "-moved")
    recovery.rename(moved)
    recovery.mkdir()
    # Model stable POSIX directory descriptors over the actual owned Windows files.
    for fd, path in list(adapter.directories.items()):
        if path == recovery:
            adapter.directories[fd] = moved
    foreign = recovery / "FOREIGN"
    foreign.write_bytes(b"MUST_REMAIN")
    return moved


@pytest.mark.parametrize("stage", ["before_backup", "first_record"])
def test_prepare_binds_initial_recovery_directory_before_any_record(
    transaction, monkeypatch, stage
):
    module, adapter, path, _ = transaction
    recovery = path.parent.parent / ("new-" + stage)
    recovery.mkdir()
    before = path.read_bytes()
    if stage == "before_backup":
        new_file = module._new_file

        def replace_before_backup(directory, name, raw, *args, **kwargs):
            if name.endswith(".before"):
                move_recovery_directory(adapter, recovery)
            return new_file(directory, name, raw, *args, **kwargs)

        monkeypatch.setattr(module, "_new_file", replace_before_backup)
    else:
        record = module._record

        def replace_before_record(change, phase):
            if phase == "PREPARED":
                move_recovery_directory(adapter, recovery)
            return record(change, phase)

        monkeypatch.setattr(module, "_record", replace_before_record)
    with pytest.raises(RuntimeError, match="^CONTROL_INPUT_CHANGED$"):
        module.prepare(path, recovery, str(uuid.uuid4()), module.snapshot(path), lambda: None)
    assert path.read_bytes() == before
    assert list(recovery.iterdir()) == [recovery / "FOREIGN"]
    assert (recovery / "FOREIGN").read_bytes() == b"MUST_REMAIN"
    originals = list(recovery.with_name(recovery.name + "-moved").glob("*.before"))
    assert len(originals) == 1 and originals[0].read_bytes() == before


@pytest.mark.parametrize(
    "stage", ["record", "persist", "after_write_record", "restore", "complete"]
)
def test_later_stages_reject_same_named_recovery_directory(transaction, monkeypatch, stage):
    module, adapter, path, change = transaction
    if stage in {"restore", "complete"}:
        module.persist(change, lambda: None)
    before_env = path.read_bytes()
    recovery = change["recovery"]
    if stage == "after_write_record":
        record = module._record

        def replace_after_record(value, phase):
            result = record(value, phase)
            if phase == "WRITE_STARTED":
                move_recovery_directory(adapter, recovery)
            return result

        monkeypatch.setattr(module, "_record", replace_after_record)
    else:
        move_recovery_directory(adapter, recovery)
    with pytest.raises(RuntimeError, match="^CONTROL_INPUT_CHANGED$"):
        if stage == "record":
            module._record(change, "WRITE_STARTED")
        elif stage == "restore":
            module.restore(change, lambda: None)
        elif stage == "complete":
            module.complete(change, lambda: None)
        else:
            module.persist(change, lambda: None)
    assert path.read_bytes() == before_env
    assert list(recovery.iterdir()) == [recovery / "FOREIGN"]
    moved = recovery.with_name(recovery.name + "-moved")
    assert (moved / change["backup"]).read_bytes() == change["before"]["raw"]


@pytest.mark.parametrize("operation", ["persist", "restore", "complete"])
@pytest.mark.parametrize("drift", ["removed", "bytes", "same_bytes_new_inode"])
def test_bound_backup_identity_and_hash_are_rechecked(transaction, operation, drift):
    module, _, path, change = transaction
    if operation != "persist":
        module.persist(change, lambda: None)
    before_env = path.read_bytes()
    backup = change["recovery"] / change["backup"]
    if drift == "removed":
        backup.unlink()
    elif drift == "bytes":
        backup.write_bytes(b"EXTERNAL_BACKUP")
    else:
        original = backup.read_bytes()
        backup.rename(backup.with_suffix(".saved"))
        backup.write_bytes(original)
    with pytest.raises(RuntimeError, match="^CONTROL_INPUT_CHANGED$"):
        getattr(module, operation)(change, lambda: None)
    assert path.read_bytes() == before_env
    if drift != "removed":
        assert backup.read_bytes() == (
            b"EXTERNAL_BACKUP" if drift == "bytes" else change["before"]["raw"]
        )


def test_bound_recovery_normal_lifecycle_and_original_file_identity(transaction):
    module, _, path, change = transaction
    backup = module.snapshot(change["recovery"] / change["backup"])
    assert change["backup_snapshot"]["identity"] == backup["identity"]
    assert change["backup_sha256"] == hashlib.sha256(backup["raw"]).hexdigest()
    module.persist(change, lambda: None)
    module.complete(change, lambda: None)
    module.restore(change, lambda: None)
    module.complete(change, lambda: None)
    assert path.read_bytes() == change["before"]["raw"]
    record = json.loads((change["recovery"] / change["record"]).read_bytes())
    assert record["backup_sha256"] == change["backup_sha256"]
    assert record["backup_identity"] == list(change["backup_snapshot"]["identity"])
    assert record["recovery_identity"] == list(change["recovery_identity"])


@pytest.mark.parametrize("field", ["device", "inode", "owner", "group", "mode"])
def test_full_recovery_ancestor_chain_is_bound(transaction, monkeypatch, field):
    module, adapter, path, _ = transaction
    recovery = path.parent.parent / ("ancestor-" + field)
    recovery.mkdir()
    prefix = [7, 11, 0, 0, 0o755]

    def opened(directory):
        fd, chain = adapter.directory(directory)
        return fd, ((tuple(prefix), *chain) if Path(directory) == recovery else chain)

    monkeypatch.setattr(module, "_open_directory", opened)
    change = module.prepare(path, recovery, str(uuid.uuid4()), module.snapshot(path), lambda: None)
    index = {"device": 0, "inode": 1, "owner": 2, "group": 3, "mode": 4}[field]
    prefix[index] += 1
    with pytest.raises(RuntimeError, match="^CONTROL_INPUT_CHANGED$"):
        module.persist(change, lambda: None)
    assert path.read_bytes() == change["before"]["raw"]


def test_missing_recovery_directory_is_input_drift(transaction):
    module, _, path, change = transaction
    change["recovery"].rename(change["recovery"].with_name("removed-recovery"))
    with pytest.raises(RuntimeError, match="^CONTROL_INPUT_CHANGED$"):
        module.complete(change, lambda: None)
    assert path.read_bytes() == change["before"]["raw"]
