from __future__ import annotations

import inspect
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONTROL_WRAPPER = ROOT / "deploy" / "p2-003" / "scripts" / "proxmox-refresh-control.sh"


def _wrapper_namespace(
    monkeypatch,
    *,
    arguments: tuple[str, ...] = ("enable", "--reason", "ACTIVATION_BEGIN"),
) -> dict[str, object]:
    source = CONTROL_WRAPPER.read_text(encoding="utf-8").replace("\r\n", "\n")
    marker = "python3 - \"$ROOT_DIR\" \"$BASHPID\" \"$BASH_SOURCE\" \"$@\" <<'PY'\n"
    start = source.index(marker) + len(marker)
    end = source.index("\nPY\n", start)
    program = source[start:end]
    program = program.split("\ntry:\n    if os.geteuid() != 0:", 1)[0]

    # The production wrapper is Linux-only; its Python functions are executable
    # on Windows when the host-only flock module is stubbed at import time.
    monkeypatch.setitem(sys.modules, "fcntl", types.ModuleType("fcntl"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "proxmox-refresh-control.sh",
            str(ROOT / "deploy" / "p2-003"),
            "123",
            str(CONTROL_WRAPPER),
            *arguments,
        ],
    )
    namespace: dict[str, object] = {}
    exec(compile(program, str(CONTROL_WRAPPER), "exec"), namespace)
    return namespace


def _parse_wrapper_cli(namespace: dict[str, object], path: Path, *, kind: str, **kwargs: str):
    parser = namespace["parse_cli"]
    assert callable(parser)
    if "kind" in inspect.signature(parser).parameters:
        return parser(path, kind=kind, **kwargs)
    return parser(path)


def test_control_cli_uses_a_private_bounded_mysql_engine() -> None:
    source = (ROOT / "backend" / "app" / "cli.py").read_text(encoding="utf-8")
    factory = source.split("def _control_session_factory", 1)[1].split("\ndef ", 1)[0]
    assert "create_engine(" in factory
    assert "pool_timeout=2" in factory
    assert '"connect_timeout": 3' in factory
    assert '"read_timeout": 5' in factory
    assert '"write_timeout": 5' in factory
    assert "MYSQL_REQUIRED" in factory
    assert "from app.db.session import SessionLocal" not in source.split(
        "def _session_local", 1
    )[0]


def test_control_wrapper_uses_v2_phases_fingerprints_and_a_persistent_gate() -> None:
    wrapper = (
        ROOT / "deploy" / "p2-003" / "scripts" / "proxmox-refresh-control.sh"
    ).read_text(encoding="utf-8")
    for contract in (
        "proxmox-refresh-control-attestation-v2",
        "REMOTE_OPS_CONTROL_PHASE",
        "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT",
        "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID",
        r"FLOCK\s+ADVISORY\s+WRITE",
        "stat.S_ISVTX",
        'Path("/var/lib/remote-ops")',
        '"proxmox-refresh-control"',
        '"inflight.json"',
        "def inflight_record(",
        '"version": 2',
        "src_dir_fd=directory_fd",
        "def read_trusted_input(",
        "os.fsync(directory_fd)",
        "CONTROL_COMMIT_UNKNOWN",
        "CONTROL_OPERATION_IN_PROGRESS",
        "DRAIN_OWNER_ATTESTATION",
        'control_code = "CONTROL_COMMIT_UNKNOWN"',
        'mode == "drain"',
        '"DRAIN_INSPECT_STARTED"',
        '"config", "--format", "json"',
        'scripts/ubuntu-preflight.sh',
        'residual_present = marker in {"PRESENT", "MALFORMED"}',
        'if residual_present and action != "status":',
        "def compute_drain_deadline(",
        "if rc == 124:",
        "DISABLE_DRAIN_CONFIRMED",
        "time.monotonic()",
    ):
        assert contract in wrapper
    assert "chmod 700 /run/lock" not in wrapper
    assert "chown root:root /run/lock" not in wrapper
    assert "proxmox_api_token" not in wrapper
    assert "APP_PROXMOX_CA_CERT_FILE" in wrapper


def test_deploy_and_rollback_share_the_lock_and_inherited_marker() -> None:
    deploy = (
        ROOT / "deploy" / "p2-003" / "scripts" / "ubuntu-deploy.sh"
    ).read_text(encoding="utf-8")
    for contract in (
        "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock",
        "FLOCK[[:space:]]+ADVISORY[[:space:]]+WRITE",
        "stat.S_ISVTX",
        "REMOTE_OPS_DEPLOY_INVOCATION_ID",
        "REMOTE_OPS_DEPLOY_DEADLINE_NS",
        '"$DEPLOY_GUARD_ACTION" == rollback',
        '"$requested_action" == deploy',
        "pass_fds",
        'run_bounded 300 docker load --input',
        'run_bounded 180 docker compose',
        'run_bounded 1800 bash',
        'deploy_guard_update "ROLLBACK_STARTED"',
        "def make_inflight_payload(",
        '"version": 2',
        "src_dir_fd=directory_fd",
        "DEPLOY_OPERATION_UNKNOWN",
        "os.fsync(directory_fd)",
        '[[ -f "$DEPLOY_LOCK_PATH" && ! -L "$DEPLOY_LOCK_PATH" ]]',
    ):
        assert contract in deploy
    assert "chmod 700 /run/lock" not in deploy
    assert "chown root:root /run/lock" not in deploy


@pytest.mark.parametrize(
    "output",
    [
        "malformed noise\nRESULT: PASS\nCODE: STATUS_OK\n",
        "RESULT: PASS\nCODE: STATUS_OK\nFENCE_STATE: CONFIRMED_FALSE\n",
        (
            "RESULT: PASS\nCODE: STATUS_OK\nFENCE_STATE: CONFIRMED_FALSE\n"
            "DRAIN_STATE: NOT_ATTEMPTED\nUNKNOWN: accepted?\n"
        ),
        (
            "RESULT: PASS\nCODE: STATUS_OK\nFENCE_STATE: CONFIRMED_FALSE\n"
            "DRAIN_STATE: NOT_ATTEMPTED\nextra trailing output\n"
        ),
        (
            "RESULT: PASS\nCODE: STATUS_OK\nFENCE_STATE: CONFIRMED_FALSE\n"
            "DRAIN_STATE: TIMEOUT\n"
        ),
    ],
)
def test_production_cli_parser_rejects_non_protocol_status_output(
    tmp_path: Path, monkeypatch, output: str
) -> None:
    namespace = _wrapper_namespace(monkeypatch, arguments=("status",))
    path = tmp_path / "cli-output.txt"
    path.write_text(output, encoding="utf-8")

    with pytest.raises(RuntimeError):
        _parse_wrapper_cli(namespace, path, kind="status")


def test_production_cli_parser_accepts_exact_status_inspect_and_owner_outputs(
    tmp_path: Path, monkeypatch
) -> None:
    namespace = _wrapper_namespace(monkeypatch, arguments=("status",))
    path = tmp_path / "cli-output.txt"
    path.write_text(
        "\n".join(
            [
                "RESULT: PASS",
                "CODE: STATUS_OK",
                "FENCE_STATE: CONFIRMED_FALSE",
                "DRAIN_STATE: NOT_ATTEMPTED",
                "SCHEMA_OK: true",
                "DB_TIME_OK: true",
                "ENABLED: false",
                "TIME_BLOCK: false",
                "OWNER_PRESENT: false",
                "CLAIM_ACTIVE: false",
                "PENDING_PRESENT: false",
                "CIRCUIT_ACTIVE: false",
                "CONSECUTIVE_FAILURES: 0",
                "HEARTBEAT_AGE_SECONDS: NONE",
                "PENDING_DEADLINE_AGE_SECONDS: NONE",
                "LAST_CONTROL_RESULT: NONE",
                "LAST_CONTROL_REASON: NONE",
                "",
            ]
        ),
        encoding="utf-8",
    )
    status = _parse_wrapper_cli(namespace, path, kind="status")
    assert status["CODE"] == "STATUS_OK"

    path.write_text(
        "RESULT: PASS\nCODE: DRAIN_SNAPSHOT_OK\nFENCE_STATE: CONFIRMED_FALSE\n"
        "DRAIN_STATE: CONFIRMED\n",
        encoding="utf-8",
    )
    drain = _parse_wrapper_cli(namespace, path, kind="inspect", mode="drain")
    assert drain["DRAIN_STATE"] == "CONFIRMED"

    owner = "f" * 64
    path.write_text(
        "RESULT: FAIL\nCODE: CONTROL_COMMIT_UNKNOWN\nFENCE_STATE: CONFIRMED_FALSE\n"
        f"DRAIN_STATE: NOT_ATTEMPTED\nDRAIN_OWNER_ATTESTATION: {owner}\n",
        encoding="utf-8",
    )
    apply = _parse_wrapper_cli(namespace, path, kind="apply", action="disable")
    assert apply["DRAIN_OWNER_ATTESTATION"] == owner


def test_enable_full_preflight_failure_prevents_recreate_and_apply(
    tmp_path: Path, monkeypatch
) -> None:
    namespace = _wrapper_namespace(monkeypatch)
    events: list[tuple[str, object]] = []
    output_path = tmp_path / "command-output.txt"
    output_path.write_text("", encoding="utf-8")
    namespace.update(
        {
            "action": "enable",
            "reason": "ACTIVATION_BEGIN",
            "deadline": time.monotonic() + 180,
            "compose_project": "remote-ops-p2-003",
            "api_image": "remote-ops/api:test",
            "api_image_digest": "sha256:" + "c" * 64,
            "source_commit": "a" * 40,
        }
    )

    def enumerate_worker() -> bool:
        calls = sum(1 for name, _ in events if name == "enumerate") + 1
        events.append(("enumerate", calls))
        if calls <= 2:
            namespace.update(worker_id="b" * 64, worker_env_state="DISABLED", worker_valid=True)
        else:
            namespace.update(worker_id="c" * 64, worker_env_state="ENABLED", worker_valid=True)
        return True

    def run_external(_cap: float, argv: list[str], **_kwargs):
        events.append(("external", argv))
        if argv[0] == "bash" and argv[-1].endswith("ubuntu-preflight.sh"):
            return 1, output_path
        return 0, output_path

    def admin_command(kind: str, **_kwargs):
        events.append(("admin", kind))
        return 0, output_path, {
            "RESULT": "PASS",
            "CODE": "ACTIVATION_PREFLIGHT_OK"
            if kind == "inspect"
            else "CONTROL_CHANGED",
            "FENCE_STATE": "CONFIRMED_FALSE"
            if kind == "inspect"
            else "CONFIRMED_TRUE",
            "DRAIN_STATE": "NOT_ATTEMPTED",
        }

    namespace.update(
        {
            "load_identity": lambda: events.append(("identity", None)),
            "load_env_helper": lambda: types.SimpleNamespace(
                snapshot=lambda _path: {"raw": b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false"},
                enabled_value=lambda _raw: False,
            ),
            "enumerate_worker": enumerate_worker,
            "assert_inputs": lambda: events.append(("assert_inputs", None)),
            "host_runtime_snapshot": lambda: {"bin": "/trusted-runtime/bin"},
            "run_external": run_external,
            "admin_command": admin_command,
            "ensure_gate_directory": lambda: events.append(("gate_dir", None)),
            "write_gate": lambda phase, **_kwargs: events.append(("gate", phase)),
            "clear_gate": lambda: events.append(("clear_gate", None)),
        }
    )

    with pytest.raises(RuntimeError, match="^CONTROL_HOST_PREFLIGHT_FAILED$"):
        namespace["run_enable"]()

    external_commands = [value for name, value in events if name == "external"]
    assert any(
        isinstance(argv, list)
        and argv[:1] == ["bash"]
        and argv[-1].endswith("ubuntu-preflight.sh")
        for argv in external_commands
    )
    assert not any(isinstance(argv, list) and "up" in argv for argv in external_commands)
    assert ("admin", "apply") not in events
    assert not any(name == "gate" for name, _ in events)


def _identity_root(
    root: Path,
    *,
    revision: str,
    api_manifest_id: str | None,
    malformed_manifest: bool = False,
) -> tuple[str, str]:
    source_commit = "a" * 40
    api_image = "remote-ops/api:test"
    actual_id = "sha256:" + "d" * 64
    (root / "offline-images").mkdir(parents=True)
    (root / "offline-images" / "SOURCE-COMMIT.txt").write_text(
        source_commit + "\n", encoding="ascii"
    )
    env_text = "\n".join(
        [
            "COMPOSE_PROJECT_NAME=remote-ops-p2-003",
            f"FE012_21_IMAGE_REVISION={revision}",
            f"API_IMAGE={api_image}",
            "APP_PROXMOX_API_BASE_URL=https://pve.example/api2/json",
            "OFFLINE_IMAGE_DIR=offline-images",
            "",
        ]
    )
    (root / ".env").write_text(env_text, encoding="utf-8")
    (root / "docker-compose.yml").write_text(
        "services:\n"
        "  api:\n    image: ${API_IMAGE:?set API_IMAGE}\n"
        "  admin-cli:\n    profiles: [admin]\n    image: ${API_IMAGE:?set API_IMAGE}\n",
        encoding="utf-8",
    )
    rows = []
    for index, image in enumerate(
        (
            api_image,
            "remote-ops/gateway:test",
            "mysql:8.4",
            "nginx:1.27-alpine",
            "guacamole/guacamole:1.6.0",
            "guacamole/guacd:1.6.0",
        )
    ):
        if index == 0 and api_manifest_id is None:
            continue
        rows.append(
            {
                "image": image,
                "image_id": api_manifest_id if index == 0 else "sha256:" + f"{index:064x}",
                "platform": "linux/amd64",
                "source_commit": source_commit,
                "repo_digest": "",
                "build_mode": "online",
                "baseline_image_id": "",
                "baseline_original_revision": "",
                "baseline_reference": "",
                "archive": f"image-{index}.tar",
                "sha256": f"{index:064x}",
            }
        )
    manifest = "{ malformed" if malformed_manifest else json.dumps(rows)
    (root / "offline-images" / "MANIFEST.json").write_text(manifest, encoding="utf-8")
    return api_image, actual_id


@pytest.mark.parametrize(
    ("revision", "manifest_id", "malformed", "reject"),
    [
        ("a" * 40, "sha256:" + "d" * 64, False, False),
        ("", "sha256:" + "d" * 64, False, True),
        ("a" * 40, "sha256:" + "e" * 64, False, True),
        ("a" * 40, None, False, True),
        ("a" * 40, "sha256:" + "d" * 64, True, True),
    ],
)
def test_load_identity_rejects_unbound_manifest_before_admin_cli(
    tmp_path: Path,
    monkeypatch,
    revision: str,
    manifest_id: str | None,
    malformed: bool,
    reject: bool,
) -> None:
    namespace = _wrapper_namespace(monkeypatch)
    api_image, actual_id = _identity_root(
        tmp_path,
        revision=revision,
        api_manifest_id=manifest_id,
        malformed_manifest=malformed,
    )
    namespace["root"] = tmp_path
    namespace["run_dir"] = tmp_path
    commands: list[list[str]] = []
    image_label = "a" * 40
    command_output = tmp_path / "inspect-output.txt"
    config_output = tmp_path / "compose-config.json"
    config_output.write_text(
        json.dumps({"services": {"api": {"image": api_image}, "admin-cli": {"image": api_image}}}),
        encoding="utf-8",
    )

    def run_external(_cap: float, argv: list[str], **_kwargs):
        commands.append(argv)
        if argv[:2] == ["docker", "compose"]:
            profiles = [
                argv[index + 1] for index, item in enumerate(argv[:-1]) if item == "--profile"
            ]
            services = {"api": {"image": api_image}}
            if "admin" in profiles:
                services["admin-cli"] = {"image": api_image}
            config_output.write_text(json.dumps({"services": services}), encoding="utf-8")
            return 0, config_output
        if "image" in argv and "inspect" in argv:
            value = image_label if "revision" in " ".join(argv) else actual_id
            command_output.write_text(value, encoding="ascii")
            return 0, command_output
        return 1, command_output

    namespace["run_external"] = run_external

    if reject:
        with pytest.raises(RuntimeError, match="CONTROL_IMAGE_IDENTITY_INVALID"):
            namespace["load_identity"]()
    else:
        namespace["load_identity"]()
        assert namespace["api_image_digest"] == actual_id

    assert not any("admin-cli" in argv for argv in commands)


@pytest.mark.parametrize(
    "failure",
    ["none", "wrong-admin-image", "wrong-daemon-id", "wrong-revision-label", "missing-admin"],
)
def test_identity_render_explicitly_activates_admin_and_keeps_image_guards(
    tmp_path: Path, monkeypatch, failure: str
) -> None:
    monkeypatch.delenv("COMPOSE_PROFILES", raising=False)
    namespace = _wrapper_namespace(monkeypatch)
    api_image, actual_id = _identity_root(
        tmp_path, revision="a" * 40, api_manifest_id="sha256:" + "d" * 64
    )
    namespace["root"] = tmp_path
    namespace["run_dir"] = tmp_path
    commands: list[list[str]] = []
    output = tmp_path / "identity-output.txt"

    def run_external(_cap: float, argv: list[str], **_kwargs):
        commands.append(argv)
        if argv[:2] == ["docker", "compose"]:
            profiles = [
                argv[index + 1] for index, item in enumerate(argv[:-1]) if item == "--profile"
            ]
            services = {"api": {"image": api_image}}
            if "admin" in profiles and failure != "missing-admin":
                services["admin-cli"] = {
                    "image": (
                        "remote-ops/api:foreign" if failure == "wrong-admin-image" else api_image
                    )
                }
            output.write_text(json.dumps({"services": services}), encoding="utf-8")
            return 0, output
        if argv[:3] == ["docker", "image", "inspect"]:
            if "revision" in " ".join(argv):
                value = "b" * 40 if failure == "wrong-revision-label" else "a" * 40
            else:
                value = "sha256:" + "e" * 64 if failure == "wrong-daemon-id" else actual_id
            output.write_text(value, encoding="ascii")
            return 0, output
        return 1, output

    namespace["run_external"] = run_external
    if failure == "none":
        namespace["load_identity"]()
        assert namespace["api_image_digest"] == actual_id
    else:
        with pytest.raises(RuntimeError, match="CONTROL_IMAGE_IDENTITY_INVALID"):
            namespace["load_identity"]()
    config_calls = [argv for argv in commands if argv[:2] == ["docker", "compose"]]
    assert len(config_calls) == 1
    assert config_calls[0][-5:] == ["--profile", "admin", "config", "--format", "json"]
    assert "COMPOSE_PROFILES" not in os.environ


def test_drain_deadline_uses_claim_lease_plus_two_and_total_budget(
    monkeypatch,
) -> None:
    namespace = _wrapper_namespace(monkeypatch, arguments=("disable", "--reason", "WINDOW_END"))
    deadline_fn = namespace.get("compute_drain_deadline")
    assert callable(deadline_fn), "wrapper must expose its production drain budget calculation"
    assert deadline_fn(100.0, 30, 500.0) == 132.0
    assert deadline_fn(100.0, 30, 125.0) == 125.0
    with pytest.raises(RuntimeError):
        deadline_fn(100.0, 0, 500.0)
    with pytest.raises(RuntimeError):
        deadline_fn(100.0, 31, 500.0)


@pytest.mark.parametrize(
    ("expected_worker", "observed_worker", "observed_state", "expected"),
    [
        ("a" * 64, "a" * 64, "STOPPED", True),
        ("a" * 64, "a" * 64, "ENABLED", False),
        ("a" * 64, "b" * 64, "STOPPED", False),
        ("a" * 64, "NONE", "STOPPED", False),
        ("NONE", "NONE", "STOPPED", True),
    ],
)
def test_settle_requires_the_exact_worker_to_remain_stopped(
    monkeypatch,
    expected_worker: str,
    observed_worker: str,
    observed_state: str,
    expected: bool,
) -> None:
    namespace = _wrapper_namespace(
        monkeypatch, arguments=("disable", "--reason", "WINDOW_END")
    )

    def enumerate_worker() -> bool:
        namespace.update(
            worker_id=observed_worker,
            worker_env_state=observed_state,
            worker_valid=True,
        )
        return True

    namespace["enumerate_worker"] = enumerate_worker
    check = namespace.get("exact_worker_stopped")
    assert callable(check)
    assert check(expected_worker) is expected


def test_control_inflight_record_carries_fixed_recovery_identity(monkeypatch) -> None:
    namespace = _wrapper_namespace(monkeypatch)
    namespace.update(
        action="disable",
        operation_id="12345678-1234-1234-1234-123456789abc",
        source_commit="a" * 40,
        api_image="remote-ops/api:test",
        api_image_digest="sha256:" + "d" * 64,
        compose_project="remote-ops-p2-003",
    )
    builder = namespace.get("inflight_record")
    assert callable(builder), "control gate must build the versioned recovery record"
    record = builder(
        "WORKER_STOP_STARTED",
        service="proxmox-refresh-worker",
        container_id="UNKNOWN",
        result_code="CONTROL_OPERATION_IN_PROGRESS",
    )
    assert record == {
        "version": 2,
        "invocation_id": "12345678-1234-1234-1234-123456789abc",
        "action": "disable",
        "source_commit": "a" * 40,
        "image": "remote-ops/api:test",
        "image_id": "sha256:" + "d" * 64,
        "compose_project": "remote-ops-p2-003",
        "service": "proxmox-refresh-worker",
        "container_id": "UNKNOWN",
        "phase": "WORKER_STOP_STARTED",
        "result_code": "CONTROL_OPERATION_IN_PROGRESS",
    }
    assert not any("secret" in key.lower() or "token" in key.lower() for key in record)


def test_deploy_inflight_record_carries_fixed_recovery_identity() -> None:
    import ast
    import re

    deploy_text = (ROOT / "deploy" / "p2-003" / "scripts" / "ubuntu-deploy.sh").read_text(
        encoding="utf-8"
    )
    match = re.search(
        r"(?ms)^  python3 - \"\$mode\".*?<<'PY'\r?\n(.*?)\r?\nPY\r?$",
        deploy_text,
    )
    assert match is not None
    module = ast.parse(match.group(1))
    builder_node = next(
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "make_inflight_payload"
    )
    isolated = ast.Module(body=[builder_node], type_ignores=[])
    namespace: dict[str, object] = {}
    exec(compile(isolated, "ubuntu-deploy-marker", "exec"), namespace)
    builder = namespace["make_inflight_payload"]
    payload = builder(
        invocation="12345678-1234-1234-1234-123456789abc",
        action="deploy",
        source_commit="UNKNOWN",
        image="UNKNOWN",
        image_id="UNKNOWN",
        compose_project="remote-ops-p2-003",
        service="compose-up",
        container_id="UNKNOWN",
        phase="DEPLOY_UP_STARTED",
        result_code="DEPLOY_OPERATION_IN_PROGRESS",
    )
    assert payload == {
        "version": 2,
        "invocation_id": "12345678-1234-1234-1234-123456789abc",
        "action": "deploy",
        "source_commit": "UNKNOWN",
        "image": "UNKNOWN",
        "image_id": "UNKNOWN",
        "compose_project": "remote-ops-p2-003",
        "service": "compose-up",
        "container_id": "UNKNOWN",
        "phase": "DEPLOY_UP_STARTED",
        "result_code": "DEPLOY_OPERATION_IN_PROGRESS",
    }
    assert not any("secret" in key.lower() or "token" in key.lower() for key in payload)


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: -1)() != 0,
    reason="Linux root filesystem permission and fd race checks require the isolated harness",
)
def test_control_input_reader_rejects_untrusted_ancestor_and_keeps_open_inode(
    tmp_path: Path, monkeypatch
) -> None:
    namespace = _wrapper_namespace(monkeypatch)
    root = tmp_path / "deploy-root"
    scripts = root / "scripts"
    scripts.mkdir(parents=True, mode=0o700)
    input_path = scripts / "runtime-env.sh"
    input_path.write_bytes(b"trusted-input")
    os.chmod(root, 0o700)
    os.chmod(scripts, 0o700)
    os.chmod(input_path, 0o600)
    namespace["root"] = root
    reader = namespace.get("read_trusted_input")
    assert callable(reader)

    original_read = os.read
    raced = False

    def replace_path_after_open(fd: int, size: int) -> bytes:
        nonlocal raced
        if not raced:
            raced = True
            input_path.unlink()
            input_path.symlink_to(root / "replacement.sh")
            (root / "replacement.sh").write_bytes(b"untrusted-replacement")
        return original_read(fd, size)

    monkeypatch.setattr(os, "read", replace_path_after_open)
    content, _metadata = reader("scripts/runtime-env.sh")
    assert content == b"trusted-input"
    assert input_path.is_symlink()

    monkeypatch.setattr(os, "read", original_read)
    os.chmod(scripts, 0o777)
    with pytest.raises(RuntimeError):
        reader("scripts/runtime-env.sh")


def test_control_cli_main_handles_invalid_arguments_and_root_gate(monkeypatch, capsys) -> None:
    import app.cli as cli

    monkeypatch.setattr(sys, "argv", ["remote-ops", "proxmox-refresh-control", "enable"])
    with pytest.raises(SystemExit) as missing_reason:
        cli.main()
    assert missing_reason.value.code == 2

    monkeypatch.setattr(
        sys,
        "argv",
        ["remote-ops", "proxmox-refresh-control", "inspect", "--mode", "unknown"],
    )
    with pytest.raises(SystemExit) as invalid_mode:
        cli.main()
    assert invalid_mode.value.code == 2

    monkeypatch.setattr(sys, "argv", ["remote-ops", "proxmox-refresh-control", "status"])
    monkeypatch.setattr(cli, "_is_root", lambda: False)
    monkeypatch.setattr(
        cli,
        "_control_session_factory",
        lambda: pytest.fail("root gate must precede engine creation"),
    )
    assert cli.main() == 1
    assert "CODE: CONTROL_NOT_ROOT" in capsys.readouterr().out


def test_control_cli_main_status_uses_private_read_only_path(monkeypatch, capsys) -> None:
    import app.cli as cli

    class FakeEngine:
        def dispose(self) -> None:
            pass

    class SessionContext:
        def __enter__(self):
            return object()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(sys, "argv", ["remote-ops", "proxmox-refresh-control", "status"])
    monkeypatch.setattr(cli, "_is_root", lambda: True)
    monkeypatch.setattr(cli, "_control_session_factory", lambda: (FakeEngine(), SessionContext))
    monkeypatch.setattr(
        cli,
        "refresh_control_status",
        lambda _session: types.SimpleNamespace(values={"enabled": False}),
    )

    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "CODE: STATUS_OK" in output
    assert "FENCE_STATE: CONFIRMED_FALSE" in output
    assert "OWNER_PRESENT: NONE" in output
    assert "DRAIN_OWNER_ATTESTATION" not in output


def test_control_cli_factory_selects_a_private_bounded_mysql_engine(monkeypatch) -> None:
    import app.cli as cli

    calls: list[tuple[object, dict[str, object]]] = []

    class FakeEngine:
        dialect = types.SimpleNamespace(name="mysql")

        def dispose(self) -> None:
            pass

    engine = FakeEngine()
    monkeypatch.setenv("APP_DATABASE_URL", "mysql+pymysql://test.invalid/control")
    monkeypatch.setattr(
        cli,
        "create_engine",
        lambda url, **kwargs: calls.append((url, kwargs)) or engine,
    )
    monkeypatch.setattr(cli.event, "listens_for", lambda *_args, **_kwargs: lambda func: func)
    monkeypatch.setattr(cli, "sessionmaker", lambda _engine, **_kwargs: object())

    selected_engine, _sessions = cli._control_session_factory()

    assert selected_engine is engine
    assert calls == [
        (
            "mysql+pymysql://test.invalid/control",
            {
                "pool_pre_ping": True,
                "pool_timeout": 2,
                "isolation_level": "READ COMMITTED",
                "connect_args": {
                    "connect_timeout": 3,
                    "read_timeout": 5,
                    "write_timeout": 5,
                },
            },
        )
    ]


@pytest.mark.parametrize("mode", ["schema", "preflight", "fence", "drain"])
def test_control_cli_main_executes_each_internal_inspect_branch(
    monkeypatch, capsys, mode: str
) -> None:
    import app.cli as cli

    events: list[str] = []

    class FakeEngine:
        def dispose(self) -> None:
            events.append("dispose")

    class SessionContext:
        def __enter__(self):
            return object()

        def __exit__(self, *_args):
            return False

    engine = FakeEngine()
    monkeypatch.setattr(cli, "_is_root", lambda: True)
    monkeypatch.setattr(cli, "_control_session_factory", lambda: (engine, SessionContext))
    monkeypatch.setenv("REMOTE_OPS_CONTROL_ACTION", "enable" if mode == "preflight" else "disable")
    monkeypatch.setenv(
        "REMOTE_OPS_CONTROL_REASON",
        "ACTIVATION_BEGIN" if mode == "preflight" else "WINDOW_END",
    )
    monkeypatch.setattr(
        cli,
        "request_from_environment",
        lambda *_args, **_kwargs: types.SimpleNamespace(
            worker_container_id="NONE", worker_env_state="STOPPED"
        ),
    )
    monkeypatch.setattr(cli, "require_control_schema", lambda _session: events.append("schema"))
    monkeypatch.setattr(
        cli,
        "refresh_control_status",
        lambda _session, **_kwargs: events.append("preflight") or types.SimpleNamespace(values={}),
    )
    monkeypatch.setattr(cli, "read_fence", lambda _session: events.append("fence") or False)
    monkeypatch.setattr(
        cli,
        "drain_snapshot",
        lambda *_args, **_kwargs: events.append("drain")
        or ("CONFIRMED_FALSE", "CONFIRMED"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["remote-ops", "proxmox-refresh-control", "inspect", "--mode", mode],
    )

    assert cli.main() == 0
    assert mode in events
    output = capsys.readouterr().out
    assert "RESULT: PASS" in output
    if mode == "schema":
        assert "CODE: CONTROL_SCHEMA_OK" in output
        assert "SCHEMA_0023_OK" not in output
    assert events[-1] == "dispose"


@pytest.mark.parametrize("code,accepted", [("CONTROL_SCHEMA_OK", True),
                                          ("SCHEMA_0023_OK", False), ("SCHEMA_OK", False)])
def test_a0_wrapper_schema_success_code_is_neutral(tmp_path, monkeypatch, code, accepted):
    namespace = _wrapper_namespace(monkeypatch, arguments=("disable", "--reason", "WINDOW_END"))
    path = tmp_path / "schema-output.txt"
    path.write_text(f"RESULT: PASS\nCODE: {code}\nFENCE_STATE: UNKNOWN\n"
                    "DRAIN_STATE: NOT_ATTEMPTED\n", encoding="utf-8")
    if accepted:
        assert _parse_wrapper_cli(namespace, path, kind="inspect", mode="schema")["CODE"] == code
    else:
        with pytest.raises(RuntimeError):
            _parse_wrapper_cli(namespace, path, kind="inspect", mode="schema")


def test_control_cli_emits_unknown_commit_owner_only_after_false_readback(
    monkeypatch, capsys
) -> None:
    import app.cli as cli

    class FakeEngine:
        def dispose(self) -> None:
            pass

    class SessionContext:
        def __enter__(self):
            return object()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(cli, "_is_root", lambda: True)
    monkeypatch.setattr(cli, "_control_session_factory", lambda: (FakeEngine(), SessionContext))
    monkeypatch.setattr(cli, "request_from_environment", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        cli,
        "execute_refresh_control",
        lambda *_args: types.SimpleNamespace(
            code="CONTROL_COMMIT_UNKNOWN",
            effective_enabled=None,
            drain_owner_hash="f" * 64,
        ),
    )
    monkeypatch.setenv("REMOTE_OPS_CONTROL_ACTION", "disable")
    monkeypatch.setenv("REMOTE_OPS_CONTROL_REASON", "WINDOW_END")

    for readback, expect_owner in ((False, True), (True, False), (None, False)):
        if readback is None:
            def failed_readback(_session):
                raise RuntimeError("readback unavailable")

            monkeypatch.setattr(cli, "read_fence", failed_readback)
        else:
            monkeypatch.setattr(cli, "read_fence", lambda _session, value=readback: value)
        assert cli.proxmox_refresh_control_command("disable", "WINDOW_END") == 1
        output = capsys.readouterr().out
        assert ("DRAIN_OWNER_ATTESTATION:" in output) is expect_owner


@pytest.mark.parametrize(
    ("action", "reason"),
    [("enable", "ACTIVATION_BEGIN"), ("disable", "WINDOW_END")],
)
def test_control_cli_main_routes_apply_actions(
    monkeypatch, capsys, action: str, reason: str
) -> None:
    import app.cli as cli

    class FakeEngine:
        def dispose(self) -> None:
            pass

    class SessionContext:
        def __enter__(self):
            return object()

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(cli, "_is_root", lambda: True)
    monkeypatch.setattr(cli, "_control_session_factory", lambda: (FakeEngine(), SessionContext))
    monkeypatch.setattr(cli, "request_from_environment", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        cli,
        "execute_refresh_control",
        lambda *_args: types.SimpleNamespace(
            code="CONTROL_CHANGED",
            effective_enabled=action == "enable",
            drain_owner_hash=None,
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["remote-ops", "proxmox-refresh-control", action, "--reason", reason],
    )

    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "RESULT: PASS" in output
    assert "CODE: CONTROL_CHANGED" in output
    expected_fence = "CONFIRMED_TRUE" if action == "enable" else "CONFIRMED_FALSE"
    assert f"FENCE_STATE: {expected_fence}" in output


def _run_settle_only_main(
    monkeypatch,
    tmp_path: Path,
    *,
    pending: bool,
    owner: str | None = None,
) -> tuple[int, list[str]]:
    import sqlalchemy
    import sqlalchemy.orm

    import app.tasks.proxmox_refresh_scheduler as scheduler
    from app.db.base import Base
    from app.db.models import ProxmoxRefreshControl

    sqlite_engine = sqlalchemy.create_engine("sqlite://")
    Base.metadata.create_all(sqlite_engine)
    real_sessions = sqlalchemy.orm.sessionmaker(sqlite_engine, expire_on_commit=False)
    active_owner = "a" * 64 if pending else None
    with real_sessions() as session:
        session.add(
            ProxmoxRefreshControl(
                id=1,
                enabled=False,
                owner_hash=active_owner,
                pending_instance_id=__import__("uuid").uuid4() if pending else None,
            )
        )
        session.commit()

    events: list[str] = []

    class FakeRuntimeEngine:
        dialect = types.SimpleNamespace(name="mysql")

        def dispose(self) -> None:
            events.append("engine-disposed")

    class GuardedEnvironment(dict):
        def get(self, key, default=None):
            if key in {"APP_PROXMOX_API_TOKEN", "APP_PROXMOX_CA_CERT_FILE"}:
                raise AssertionError(f"settle-only read a PVE secret setting: {key}")
            return super().get(key, default)

    class DenyNetworkProvider:
        def __init__(self, settings, *, stopping):
            assert not hasattr(settings, "proxmox_api_token")
            assert not hasattr(settings, "proxmox_ca_cert_file")
            events.append("provider-constructed")

        def hard_exit_guaranteed(self) -> bool:
            return False

        def get_vm_status(self, *_args, **_kwargs):
            raise AssertionError("settle-only must not call the PVE provider")

    fake_engine = FakeRuntimeEngine()
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda *_args, **_kwargs: fake_engine)
    monkeypatch.setattr(
        sqlalchemy.event,
        "listens_for",
        lambda *_args, **_kwargs: lambda func: func,
    )
    monkeypatch.setattr(sqlalchemy.orm, "sessionmaker", lambda *_args, **_kwargs: real_sessions)
    monkeypatch.setattr(scheduler, "IsolatedProxmoxProvider", DenyNetworkProvider)
    monkeypatch.setattr(scheduler, "HEALTH_PATH", tmp_path / "settle-health.json")
    monkeypatch.setattr(scheduler, "coverage_metrics", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(sys, "argv", ["refresh-worker", "--settle-only"])
    if owner is not None:
        sys.argv.extend(["--confirm-stopped-owner", owner])
    monkeypatch.setattr(
        scheduler.os,
        "environ",
        GuardedEnvironment(
            {"APP_DATABASE_URL": "sqlite://", "APP_PROXMOX_API_BASE_URL": ""}
        ),
    )

    try:
        result = scheduler.main()
    finally:
        sqlite_engine.dispose()
    return result, events


def test_scheduler_main_settle_only_without_pending_is_db_only_and_succeeds(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    result, events = _run_settle_only_main(monkeypatch, tmp_path, pending=False)
    assert result == 0
    assert events == ["provider-constructed", "engine-disposed"]
    output = json.loads(capsys.readouterr().out)
    assert output["mode"] == "SETTLED_ONLY"
    assert output["claim_lease_seconds"] == 30


def test_scheduler_main_settle_only_pending_owner_mismatch_exits_three_without_provider_call(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    result, events = _run_settle_only_main(
        monkeypatch,
        tmp_path,
        pending=True,
        owner="b" * 64,
    )
    assert result == 3
    assert events == ["provider-constructed", "engine-disposed"]
    output = json.loads(capsys.readouterr().out)
    assert output["mode"] == "EXIT_CONFIRMATION_REQUIRED"
    assert output["claim_lease_seconds"] == 30
