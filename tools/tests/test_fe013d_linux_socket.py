"""Opt-in Linux/Docker proof for the FE-013D host socket trust boundary.

The test uses the cached API image as the source of its Python runtime, then
overrides only the entrypoint with a short synthetic client.  That overlay is
deliberately a test harness; it does not prove the production image command.
No image pull, database, Docker socket, network, or existing project is used.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.onboarding import (  # noqa: E402
    AdapterResult,
    DockerApiIdentityProvider,
    OnboardingHostService,
    OnboardingSecurityError,
    OnboardingSocketClient,
    OnboardingStage,
    PeerCredentials,
    ProcPeerIdentityVerifier,
)


pytestmark = pytest.mark.skipif(
    os.name != "posix"
    or not hasattr(os, "geteuid")
    or os.geteuid() != 0
    or os.environ.get("FE013D_TEST_DOCKER") != "1",
    reason="Linux root Docker evidence requires FE013D_TEST_DOCKER=1",
)


IMAGE = "remote-ops/api:v0.12.0-rc.4"
SOURCE_COMMIT = "717538c9295cf525e7b9d0d679accbbc199860a7"
TASK_LABEL = "fe013d.test.task"
SOCKET_MOUNT = "/run/remote-ops-onboarding"
SOCKET_NAME = "control.sock"
SOCKET_GID = 1001
FULL_ID = re.compile(r"[0-9a-f]{64}\Z")


class _PassAdapter:
    """Complete synthetic jobs without invoking any real domain command."""

    def authorize_submission(self, operation_id: str, credentials: dict[str, Any]) -> None:
        # This transport probe isolates the database/PVE preflight; those
        # consumers are exercised separately against the disposable database.
        assert operation_id and "password" in credentials

    def execute(self, job: dict[str, Any], credentials: dict[str, Any], context: Any) -> AdapterResult:
        return AdapterResult(
            "PASS",
            OnboardingStage.COMPLETED.value,
            fields={"result_instance_id": "synthetic-instance"},
            clear_credentials=True,
        )

    def confirm(self, job: dict[str, Any], credentials: dict[str, Any], context: Any) -> AdapterResult:
        return AdapterResult("PASS", OnboardingStage.COMPLETED.value, clear_credentials=True)


def _docker(args: list[str], *, timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    """Run one bounded local Docker CLI call without a shell."""

    try:
        return subprocess.run(
            ["docker", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AssertionError("docker CLI is unavailable") from exc
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(f"docker command timed out: {args[:3]}") from exc


def _cached_image_labels() -> dict[str, Any]:
    try:
        result = _docker(["image", "inspect", IMAGE, "--format", "{{json .Config.Labels}}"])
    except AssertionError as exc:
        pytest.skip(str(exc))
    if result.returncode != 0:
        pytest.skip("cached FE-013D API image is unavailable; no pull is permitted")
    try:
        labels = json.loads(result.stdout.strip() or "null")
    except json.JSONDecodeError:
        pytest.skip("cached FE-013D API image has no readable labels")
    if not isinstance(labels, dict) or labels.get("org.opencontainers.image.revision") != SOURCE_COMMIT:
        pytest.skip("cached API image source label is not the frozen SOURCE717 commit")
    return labels


def _client_script(*, mode: str, operation_id: str) -> str:
    """Return a tiny PID1 client used only as a test entrypoint overlay."""

    if mode not in {"api", "worker"}:
        raise ValueError(mode)
    return f"""
import json
import os
import socket
import sys
import time

SOCKET = {f'{SOCKET_MOUNT}/{SOCKET_NAME}'!r}
MODE = {mode!r}
OPERATION_ID = {operation_id!r}

def ask(request):
    deadline = time.monotonic() + 8
    while True:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(5)
            try:
                connection.connect(SOCKET)
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
                continue
            connection.sendall((json.dumps(request, separators=(",", ":")) + "\\n").encode())
            raw = bytearray()
            while not raw.endswith(b"\\n"):
                chunk = connection.recv(4096)
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > 32768:
                    raise RuntimeError("response too large")
            if not raw.endswith(b"\\n"):
                raise RuntimeError("response missing frame terminator")
            return json.loads(raw.decode())
        finally:
            connection.close()

def emit(label, response):
    print(json.dumps(dict(client_pid=os.getpid(), label=label, response=response), separators=(",", ":")), flush=True)

if MODE == "worker":
    emit("capability", ask(dict(version=1, action="status", operation_id=None)))
else:
    responses = []
    capability = ask(dict(version=1, action="status", operation_id=None))
    responses.append(dict(label="capability", response=capability))
    credentials = dict(
        hostname="synthetic.invalid",
        port=3389,
        username="synthetic-user",
        password="local-test",
        domain=None,
    )
    submit = ask(dict(version=1, action="submit", operation_id=OPERATION_ID, credentials=credentials))
    responses.append(dict(label="submit", response=submit))
    last = None
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        last = ask(dict(version=1, action="status", operation_id=OPERATION_ID))
        responses.append(dict(label="status", response=last))
        if last.get("status") == "COMPLETED":
            break
        time.sleep(0.05)
    emit("summary", dict(last=last, responses=responses))

# Keep the process alive so Docker's State.Pid remains the exact peer PID while
# the host checks the identity and while the replacement API is created.
time.sleep(60)
"""


def _inspect(docker_id_or_name: str) -> dict[str, Any]:
    result = _docker(["inspect", docker_id_or_name])
    if result.returncode != 0:
        raise AssertionError(f"docker inspect failed for generated container: {docker_id_or_name[:12]}")
    try:
        rows = json.loads(result.stdout)
        row = rows[0]
    except (json.JSONDecodeError, IndexError, TypeError, KeyError) as exc:
        raise AssertionError("docker inspect returned malformed generated-container data") from exc
    if not isinstance(row, dict):
        raise AssertionError("docker inspect returned a non-object generated-container row")
    return row


def _create_container(
    *,
    task_id: str,
    name: str,
    project: str,
    service: str,
    user: str,
    working_dir: Path,
    socket_dir: Path,
    operation_id: str,
    generated_ids: dict[str, str],
) -> tuple[str, dict[str, Any]]:
    script = _client_script(mode="api" if service == "api" else "worker", operation_id=operation_id)
    mount = f"type=bind,source={socket_dir},destination={SOCKET_MOUNT},readonly"
    result = _docker(
        [
            "run",
            "--pull=never",
            "--detach",
            "--name",
            name,
            "--network",
            "none",
            "--user",
            user,
            "--group-add",
            str(SOCKET_GID),
            "--label",
            f"{TASK_LABEL}={task_id}",
            "--label",
            f"com.docker.compose.project={project}",
            "--label",
            f"com.docker.compose.service={service}",
            "--label",
            f"com.docker.compose.project.working_dir={working_dir}",
            "--mount",
            mount,
            "--entrypoint",
            "python",
            IMAGE,
            "-u",
            "-c",
            script,
        ],
        timeout=12.0,
    )
    if result.returncode != 0:
        raise AssertionError(f"test container failed to start: {result.stderr[-600:]}")
    reported_id = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if FULL_ID.fullmatch(reported_id):
        generated_ids.setdefault(reported_id, name)
    row = _inspect(name)
    container_id = row.get("Id")
    if not isinstance(container_id, str) or not FULL_ID.fullmatch(container_id):
        raise AssertionError("generated Docker container did not expose a full 64-character ID")
    generated_ids[container_id] = name
    labels = row.get("Config", {}).get("Labels") or {}
    if not isinstance(labels, dict):
        raise AssertionError("generated Docker container has malformed labels")
    assert labels.get(TASK_LABEL) == task_id
    assert labels.get("com.docker.compose.project") == project
    assert labels.get("com.docker.compose.service") == service
    assert labels.get("com.docker.compose.project.working_dir") == str(working_dir)
    assert labels.get("org.opencontainers.image.revision") == SOURCE_COMMIT
    group_add = row.get("HostConfig", {}).get("GroupAdd") or []
    assert str(SOCKET_GID) in {str(item) for item in group_add}
    mounts = row.get("Mounts") or []
    socket_mounts = [item for item in mounts if item.get("Destination") == SOCKET_MOUNT]
    assert len(socket_mounts) == 1 and socket_mounts[0].get("RW") is False
    assert all(
        "docker.sock" not in str(item.get("Source", ""))
        and "docker.sock" not in str(item.get("Destination", ""))
        for item in mounts
    )
    return container_id, row


def _log_records(container_id: str) -> list[dict[str, Any]]:
    result = _docker(["logs", container_id], timeout=5.0)
    if result.returncode != 0:
        return []
    records: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def _wait_for_record(container_id: str, label: str, *, timeout: float = 12.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for record in _log_records(container_id):
            if record.get("label") == label:
                return record
        time.sleep(0.05)
    raise AssertionError(f"generated container did not emit {label} before the bounded deadline")


def _cleanup_generated(generated_ids: dict[str, str], task_id: str) -> list[str]:
    """Remove only full IDs whose live labels prove this test owns them."""

    issues: list[str] = []
    for container_id, expected_name in list(generated_ids.items()):
        try:
            row = _inspect(container_id)
        except AssertionError:
            continue
        labels = row.get("Config", {}).get("Labels") or {}
        actual_name = str(row.get("Name", "")).lstrip("/")
        if (
            not FULL_ID.fullmatch(container_id)
            or row.get("Id") != container_id
            or actual_name != expected_name
            or not isinstance(labels, dict)
            or labels.get(TASK_LABEL) != task_id
        ):
            issues.append(f"refused cleanup for unproven container {container_id[:12]}")
            continue
        result = _docker(["rm", "-f", container_id], timeout=8.0)
        if result.returncode != 0:
            issues.append(f"cleanup failed for generated container {container_id[:12]}")

    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result = _docker(["ps", "-aq", "--no-trunc", "--filter", f"label={TASK_LABEL}={task_id}"], timeout=5.0)
        if result.returncode == 0:
            remaining = [item for item in result.stdout.split() if item]
            if not remaining:
                return issues
        time.sleep(0.05)
    issues.append(f"generated Docker resources remain for task {task_id}")
    return issues


def test_linux_root_socket_peer_identity_and_api_recreation(tmp_path: Path) -> None:
    """Prove API PID identity, peer rejection, and replacement identity."""

    _cached_image_labels()
    task_id = uuid4().hex
    project = f"fe013d-test-{task_id[:16]}"
    working_dir = tmp_path / "compose-workdir"
    socket_dir = tmp_path / "socket"
    job_root = tmp_path / "jobs"
    for directory, mode in ((working_dir, 0o700), (socket_dir, 0o710), (job_root, 0o700)):
        directory.mkdir(mode=mode)
        directory.chmod(mode)
    os.chown(socket_dir, 0, SOCKET_GID)
    assert stat.S_IMODE(job_root.stat().st_mode) == 0o700
    assert stat.S_IMODE(socket_dir.stat().st_mode) == 0o710
    assert socket_dir.stat().st_uid == 0
    assert socket_dir.stat().st_gid == SOCKET_GID
    socket_path = socket_dir / SOCKET_NAME
    generated_ids: dict[str, str] = {}
    service: OnboardingHostService | None = None
    provider = DockerApiIdentityProvider(
        project=project,
        working_dir=working_dir,
        expected_uid=0,
        expected_gid=0,
        expected_source_commit=SOURCE_COMMIT,
    )
    service = OnboardingHostService(
        socket_path=socket_path,
        job_root=job_root,
        adapter=_PassAdapter(),
        peer_verifier=ProcPeerIdentityVerifier(provider),
        require_root=True,
        poll_interval=0.05,
        socket_gid=SOCKET_GID,
    )
    cleanup_issues: list[str] = []
    old_identity = None
    try:
        service.start()
        first_id, first_row = _create_container(
            task_id=task_id,
            name=f"{project}-api-a",
            project=project,
            service="api",
            user="0:0",
            working_dir=working_dir,
            socket_dir=socket_dir,
            operation_id=str(uuid4()),
            generated_ids=generated_ids,
        )
        first_pid = first_row.get("State", {}).get("Pid")
        assert first_row.get("State", {}).get("Running") is True
        assert isinstance(first_pid, int) and first_pid > 0
        first_summary = _wait_for_record(first_id, "summary")
        responses = first_summary.get("response", {}).get("responses", [])
        # The script is PID 1 in its container namespace; Docker's State.Pid
        # and SO_PEERCRED expose the corresponding host PID to the verifier.
        assert first_summary.get("client_pid") == 1
        assert responses[0]["response"]["ok"] is True
        assert responses[0]["response"]["backend_reachable"] is True
        assert responses[1]["response"]["accepted"] is True
        assert any(item["response"].get("status") == "COMPLETED" for item in responses[2:])

        old_identity = provider()
        assert old_identity.container_id == first_id
        assert old_identity.pid == first_pid
        assert old_identity.uid == 0

        host_response = OnboardingSocketClient(socket_path).request(
            {"version": 1, "action": "status", "operation_id": None}
        )
        assert host_response == {"version": 1, "ok": False, "code": "PEER_FORBIDDEN"}

        worker_id, _ = _create_container(
            task_id=task_id,
            name=f"{project}-worker",
            project=project,
            service="worker",
            user="12345:12345",
            working_dir=working_dir,
            socket_dir=socket_dir,
            operation_id=str(uuid4()),
            generated_ids=generated_ids,
        )
        worker_record = _wait_for_record(worker_id, "capability")
        assert worker_record.get("response") == {"version": 1, "ok": False, "code": "PEER_FORBIDDEN"}

        stopped = _docker(["stop", "--time", "1", first_id], timeout=8.0)
        assert stopped.returncode == 0, stopped.stderr[-600:]
        replacement_id, replacement_row = _create_container(
            task_id=task_id,
            name=f"{project}-api-b",
            project=project,
            service="api",
            user="0:0",
            working_dir=working_dir,
            socket_dir=socket_dir,
            operation_id=str(uuid4()),
            generated_ids=generated_ids,
        )
        replacement_pid = replacement_row.get("State", {}).get("Pid")
        assert replacement_row.get("State", {}).get("Running") is True
        assert isinstance(replacement_pid, int) and replacement_pid > 0
        new_identity = provider()
        assert new_identity.container_id == replacement_id
        assert new_identity.container_id != old_identity.container_id
        assert new_identity.pid == replacement_pid
        assert new_identity.uid == 0
        replacement_summary = _wait_for_record(replacement_id, "summary")
        assert replacement_summary.get("client_pid") == 1
        assert replacement_summary.get("response", {}).get("responses", [])[0]["response"]["ok"] is True
        with pytest.raises(OnboardingSecurityError):
            ProcPeerIdentityVerifier(provider).verify(
                PeerCredentials(pid=old_identity.pid, uid=old_identity.uid, gid=old_identity.gid or 0)
            )
    finally:
        try:
            if service is not None:
                service.stop()
        finally:
            cleanup_issues = _cleanup_generated(generated_ids, task_id)
            (tmp_path / "resource-evidence.json").write_text(
                json.dumps({"task_id": task_id, "generated_ids": generated_ids,
                            "cleanup_issues": cleanup_issues,
                            "all_removed": not cleanup_issues}, sort_keys=True) + "\n",
                encoding="utf-8",
            )
    if cleanup_issues:
        pytest.fail("; ".join(cleanup_issues))
