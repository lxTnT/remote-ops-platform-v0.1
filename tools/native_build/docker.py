from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import time
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .contracts import NativeBuildError, require_full_image_id


@dataclass(frozen=True)
class DockerResult:
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0


def _subprocess_runner(arguments: Sequence[str], **kwargs: Any) -> DockerResult:
    try:
        result = subprocess.run(
            list(arguments),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **kwargs,
        )
    except FileNotFoundError as exc:
        raise NativeBuildError("DOCKER_UNAVAILABLE", "Docker CLI is not available") from exc
    except subprocess.TimeoutExpired as exc:
        raise NativeBuildError("COMMAND_TIMEOUT", "Docker command exceeded its bounded timeout") from exc
    return DockerResult(result.stdout or "", result.stderr or "", result.returncode)


class DockerAdapter:
    """A strict, argument-vector-only Docker CLI adapter.

    The adapter intentionally has no pull, shell, or implicit-tag helpers.  All
    callers pass a fixed sequence and the orchestrator enforces the offline
    and source identity contracts around it.
    """

    def __init__(
        self,
        *,
        binary: str | None = None,
        runner: Callable[..., DockerResult] | None = None,
        default_timeout: float = 1800.0,
    ) -> None:
        self.binary = binary or shutil.which("docker") or "docker"
        self.runner = runner or _subprocess_runner
        self.default_timeout = default_timeout
        self._bound_journal: Any | None = None
        self._bound_run_root: Path | None = None
        self._command_sequence = 0
        self._log_sequence = 0
        self._owned_starts: dict[str, float] = {}

    def bind_run(self, journal: Any, run_root: Path) -> None:
        """Bind command receipts to one already-created execute run.

        PLAN never calls this method.  The caller owns creation and security
        checks for ``run_root``; this adapter only appends private command
        receipts and associates owned containers with the supplied journal.
        """

        if not run_root.is_absolute() or run_root.is_symlink() or not run_root.is_dir():
            raise NativeBuildError("DOCKER_RUN_ROOT_INVALID", "Docker run root is not an owned directory")
        if self._bound_run_root is not None and self._bound_run_root != run_root:
            raise NativeBuildError("DOCKER_RUN_ALREADY_BOUND", "Docker adapter is already bound to another run")
        self._bound_journal = journal
        self._bound_run_root = run_root
        # A resume creates a fresh adapter. Continue the private log namespace
        # instead of overwriting (or colliding with) the first run's evidence.
        for path in run_root.glob("docker-log-*-*.log"):
            match = re.fullmatch(r"docker-log-(\d+)-[a-z]+\.log", path.name)
            if match:
                if path.is_symlink() or not path.is_file():
                    raise NativeBuildError("DOCKER_RUN_ROOT_INVALID", "private log path is unsafe")
                self._log_sequence = max(self._log_sequence, int(match[1]))

    def _receipt_path(self) -> Path:
        if self._bound_run_root is None:
            raise NativeBuildError("DOCKER_RUN_NOT_BOUND", "Docker execute path is not bound to a run")
        return self._bound_run_root / "docker-command-receipts.jsonl"

    def _append_receipt(self, row: Mapping[str, Any]) -> None:
        path = self._receipt_path()
        payload = (json.dumps(dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_symlink():
            os.close(fd)
            raise NativeBuildError("DOCKER_RUN_ROOT_INVALID", "private command receipt is unsafe")
        with os.fdopen(fd, "ab") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())

    def _write_private_log(self, suffix: str, payload: str) -> str:
        if self._bound_run_root is None:
            raise NativeBuildError("DOCKER_RUN_NOT_BOUND", "Docker execute path is not bound to a run")
        self._log_sequence += 1
        name = f"docker-log-{self._log_sequence:04d}-{suffix}.log"
        path = self._bound_run_root / name
        data = payload.encode("utf-8", errors="replace")
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        return hashlib.sha256(data).hexdigest()

    def pending_owned_containers(self) -> dict[str, Mapping[str, Any]]:
        latest: dict[str, Mapping[str, Any]] = {}
        if self._bound_journal is not None:
            for row in self._bound_journal.data.get("owned_objects", []):
                if row.get("kind") in {"container", "container-intent"}:
                    latest[str(row.get("identity", ""))] = row
        return {cid: row for cid, row in latest.items() if row.get("state") not in {"CLEANED", "RESOLVED"}}

    def cleanup_confirmed_containers(self) -> list[str]:
        failures: list[str] = []
        for identifier, row in self.pending_owned_containers().items():
            # UNKNOWN must be independently resolved, never guessed from an
            # image, name, or a repeated start/wait request.
            if row.get("state") != "CLEANUP_PENDING":
                failures.append("OWNED_CONTAINER_UNRESOLVED")
                continue
            try:
                ids = self.run(("ps", "-aq", "--no-trunc")).stdout.splitlines()
                if identifier in ids:
                    current = self.container_inspect(identifier)
                    if current.get("Id") != identifier or current.get("State", {}).get("Running") is not False:
                        failures.append("OWNED_CONTAINER_UNRESOLVED")
                        continue
                    self.run(("container", "rm", identifier))
                    if identifier in self.run(("ps", "-aq", "--no-trunc")).stdout.splitlines():
                        failures.append("CONTAINER_CLEANUP_FAILED")
                        continue
                self._record_owned("container", identifier, purpose=row.get("purpose"), state="CLEANED", ended_at=time.time())
            except (NativeBuildError, ValueError, TypeError):
                failures.append("CONTAINER_CLEANUP_FAILED")
        return failures

    def run_external(self, arguments: Sequence[str], *, purpose: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Capture ordinary build-command streams in the same private run."""
        started = time.time()
        try:
            result = subprocess.run(list(arguments), check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if self._bound_run_root is not None:
                stdout = getattr(exc, "stdout", "") or ""
                stderr = getattr(exc, "stderr", "") or ""
                if isinstance(stdout, bytes):
                    stdout = stdout.decode("utf-8", errors="replace")
                if isinstance(stderr, bytes):
                    stderr = stderr.decode("utf-8", errors="replace")
                self._append_receipt({"purpose": purpose, "start": started, "end": time.time(), "exit": None, "state": "UNKNOWN", "stdout_sha256": self._write_private_log("stdout", stdout), "stderr_sha256": self._write_private_log("stderr", stderr)})
            raise NativeBuildError("COMMAND_TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "COMMAND_UNAVAILABLE", "external build command did not complete") from None
        if self._bound_run_root is not None:
            self._append_receipt({"purpose": purpose, "start": started, "end": time.time(), "elapsed": time.time()-started, "exit": result.returncode, "stdout_sha256": self._write_private_log("stdout", result.stdout), "stderr_sha256": self._write_private_log("stderr", result.stderr)})
        return result

    def _record_owned(self, kind: str, identity: str, **values: Any) -> None:
        if self._bound_journal is None:
            raise NativeBuildError("DOCKER_RUN_NOT_BOUND", "Docker execute path is not bound to a run")
        recorder = getattr(self._bound_journal, "record_owned", None)
        if callable(recorder):
            recorder(kind, identity, **values)

    def _begin_owned(self, arguments: Sequence[str], *, purpose: str) -> str:
        if self._bound_run_root is None:
            raise NativeBuildError("DOCKER_RUN_NOT_BOUND", "Docker execute path is not bound to a run")
        if isinstance(arguments, (str, bytes)) or any(str(value) in {"run", "--rm"} for value in arguments[:2]):
            raise NativeBuildError("DOCKER_ARGUMENT_INVALID", "owned container arguments must omit run and --rm")
        started_at = time.time()
        self._command_sequence += 1
        intent = uuid.uuid4().hex
        self._record_owned("container-intent", intent, purpose=purpose, state="REQUESTED", started_at=started_at)
        created = self.run(("create", *tuple(str(value) for value in arguments)))
        identifier = created.stdout.strip().lower()
        if len(identifier) != 64 or any(char not in "0123456789abcdef" for char in identifier):
            raise NativeBuildError("CONTAINER_ID_INVALID", "docker create did not return a full container ID")
        self._record_owned("container", identifier, purpose=purpose, state="CREATED", started_at=started_at)
        self._record_owned("container-intent", intent, purpose=purpose, state="RESOLVED", container_id=identifier)
        self._owned_starts[identifier] = started_at
        self._append_receipt({"purpose": purpose, "container_id": identifier, "state": "CREATED", "start": started_at})
        return identifier

    def _finish_owned(
        self,
        identifier: str,
        *,
        purpose: str,
        exit_code: int | None,
        unknown: bool = False,
        already_waited: bool = False,
    ) -> DockerResult:
        ended_at = time.time()
        if unknown:
            self._record_owned("container", identifier, purpose=purpose, state="UNKNOWN", ended_at=ended_at)
            self._append_receipt({"purpose": purpose, "container_id": identifier, "state": "UNKNOWN", "end": ended_at})
            return DockerResult(returncode=-1)
        if not already_waited:
            self.run(("stop", "--time", "1", identifier), check=False)
            waited = self.run(("wait", identifier), check=False)
            try:
                exit_code = int(waited.stdout.strip())
            except ValueError:
                exit_code = None
        logs = self.run(("logs", identifier), check=False)
        stdout_hash = self._write_private_log("stdout", logs.stdout)
        stderr_hash = self._write_private_log("stderr", logs.stderr)
        inspect_result = self.run(("container", "inspect", identifier), check=False)
        inspect_hash = self._write_private_log("inspect", inspect_result.stdout + inspect_result.stderr)
        try:
            documents = json.loads(inspect_result.stdout)
            current = documents[0] if isinstance(documents, list) and len(documents) == 1 else None
            valid_end = (inspect_result.returncode == 0 and isinstance(current, dict)
                         and current.get("Id") == identifier
                         and current.get("State", {}).get("Running") is False
                         and type(exit_code) is int
                         and current.get("State", {}).get("ExitCode") == exit_code)
        except (ValueError, TypeError):
            valid_end = False
        if not valid_end:
            self._finish_owned(identifier, purpose=purpose, exit_code=None, unknown=True)
            raise NativeBuildError("CONTAINER_END_UNKNOWN", "owned container termination could not be confirmed")
        cleanup = self.run(("container", "rm", "-f", identifier), check=False)
        absence = self.run(("ps", "-aq", "--no-trunc"), check=False)
        if cleanup.returncode != 0 or absence.returncode != 0 or identifier in absence.stdout.splitlines():
            self._record_owned("container", identifier, purpose=purpose, state="CLEANUP_PENDING", ended_at=ended_at)
            self._append_receipt({"purpose": purpose, "container_id": identifier, "state": "CLEANUP_PENDING", "end": ended_at, "exit": exit_code, "stdout_sha256": stdout_hash, "stderr_sha256": stderr_hash, "inspect_sha256": inspect_hash})
            raise NativeBuildError("CONTAINER_CLEANUP_FAILED", "owned Docker container cleanup failed")
        self._record_owned("container", identifier, purpose=purpose, state="CLEANED", ended_at=ended_at, exit_code=exit_code)
        started_at = self._owned_starts.pop(identifier, ended_at)
        self._append_receipt({"purpose": purpose, "container_id": identifier, "state": "CLEANED", "end": ended_at, "elapsed": max(0.0, ended_at - started_at), "exit": exit_code, "stdout_sha256": stdout_hash, "stderr_sha256": stderr_hash, "inspect_sha256": inspect_hash})
        return DockerResult(stdout=logs.stdout, stderr=logs.stderr, returncode=exit_code)

    def begin_owned(self, arguments: Sequence[str], *, purpose: str) -> str:
        return self._begin_owned(arguments, purpose=purpose)

    def finish_owned(
        self,
        identifier: str,
        *,
        purpose: str,
        exit_code: int | None = 0,
        unknown: bool = False,
    ) -> DockerResult:
        return self._finish_owned(identifier, purpose=purpose, exit_code=exit_code, unknown=unknown)

    def run_owned(self, arguments: Sequence[str], *, purpose: str, timeout: float | None = None) -> DockerResult:
        identifier = self._begin_owned(arguments, purpose=purpose)
        try:
            self.run(("start", identifier), timeout=timeout)
            wait = self.run(("wait", identifier), timeout=timeout)
            try:
                exit_code = int(wait.stdout.strip())
            except ValueError as exc:
                self._finish_owned(identifier, purpose=purpose, exit_code=None, unknown=True)
                raise NativeBuildError("CONTAINER_WAIT_INVALID", "docker wait returned an invalid exit code") from exc
            return self._finish_owned(identifier, purpose=purpose, exit_code=exit_code, already_waited=True)
        except NativeBuildError as exc:
            if exc.code in {"COMMAND_TIMEOUT", "DOCKER_JSON_INVALID", "CONTAINER_WAIT_INVALID", "DOCKER_COMMAND_FAILED"}:
                try:
                    self._finish_owned(identifier, purpose=purpose, exit_code=None, unknown=True)
                except NativeBuildError:
                    pass
            raise

    def run(
        self,
        arguments: Sequence[str],
        *,
        check: bool = True,
        timeout: float | None = None,
    ) -> DockerResult:
        if isinstance(arguments, (str, bytes)):
            raise TypeError("DockerAdapter requires an argument sequence, not a shell string")
        vector = tuple(str(argument) for argument in arguments)
        if any("\x00" in argument for argument in vector):
            raise NativeBuildError("DOCKER_ARGUMENT_INVALID", "Docker argument contains NUL")
        command_started = time.time()
        try:
            result = self.runner(
                (self.binary, *vector),
                timeout=self.default_timeout if timeout is None else timeout,
            )
        except NativeBuildError:
            raise
        except subprocess.TimeoutExpired as exc:
            raise NativeBuildError("COMMAND_TIMEOUT", "Docker command exceeded its bounded timeout") from exc
        if not isinstance(result, DockerResult):
            # Strict adapters used by tests may return CompletedProcess.
            result = DockerResult(
                stdout=str(getattr(result, "stdout", "") or ""),
                stderr=str(getattr(result, "stderr", "") or ""),
                returncode=int(getattr(result, "returncode", 1)),
            )
        if self._bound_run_root is not None:
            self._command_sequence += 1
            stdout_hash = self._write_private_log("stdout", result.stdout)
            stderr_hash = self._write_private_log("stderr", result.stderr)
            self._append_receipt(
                {
                    "purpose": "DOCKER_COMMAND",
                    "arguments": list(vector),
                    "start": command_started,
                    "end": time.time(),
                    "elapsed": max(0.0, time.time() - command_started),
                    "exit": result.returncode,
                    "stdout_sha256": stdout_hash,
                    "stderr_sha256": stderr_hash,
                }
            )
        if check and result.returncode != 0:
            raise NativeBuildError(
                "DOCKER_COMMAND_FAILED",
                f"Docker command failed with exit code {result.returncode}",
            )
        return result

    def json(self, arguments: Sequence[str], *, timeout: float | None = None) -> Any:
        result = self.run(arguments, timeout=timeout)
        try:
            return json.loads(result.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise NativeBuildError("DOCKER_JSON_INVALID", "Docker returned invalid JSON") from exc

    def image_inspect(self, reference: str) -> dict[str, Any]:
        document = self.json(("image", "inspect", reference))
        if not isinstance(document, list) or len(document) != 1 or not isinstance(document[0], dict):
            raise NativeBuildError("IMAGE_INSPECT_INVALID", "Docker image inspect did not return one object")
        return document[0]

    def image_id(self, reference: str) -> str:
        inspect = self.image_inspect(reference)
        return require_full_image_id(str(inspect.get("Id", "")))

    def image_present(self, reference: str) -> bool:
        result = self.run(("image", "inspect", reference), check=False)
        if result.returncode == 0:
            return True
        lowered = (result.stdout + "\n" + result.stderr).lower()
        if "no such image" in lowered or "no such object" in lowered:
            return False
        raise NativeBuildError("IMAGE_INSPECT_FAILED", "Docker image presence check failed")

    def container_create(self, arguments: Sequence[str]) -> str:
        result = self.run(("create", *arguments))
        identifier = result.stdout.strip()
        if len(identifier) != 64 or any(char not in "0123456789abcdefABCDEF" for char in identifier):
            raise NativeBuildError("CONTAINER_ID_INVALID", "docker create did not return a full container ID")
        return identifier.lower()

    def container_start(self, identifier: str) -> None:
        self.run(("start", identifier))

    def container_wait(self, identifier: str) -> int:
        result = self.run(("wait", identifier))
        value = result.stdout.strip()
        try:
            code = int(value)
        except ValueError as exc:
            raise NativeBuildError("CONTAINER_WAIT_INVALID", "docker wait returned an invalid exit code") from exc
        return code

    def container_inspect(self, identifier: str) -> dict[str, Any]:
        document = self.json(("container", "inspect", identifier))
        if not isinstance(document, list) or len(document) != 1 or not isinstance(document[0], dict):
            raise NativeBuildError("CONTAINER_INSPECT_INVALID", "Docker container inspect did not return one object")
        return document[0]

    def container_exec(self, identifier: str, arguments: Sequence[str], *, timeout: float | None = None) -> DockerResult:
        return self.run(("exec", identifier, *arguments), timeout=timeout)

    def container_copy(self, source: Path | str, destination: str) -> None:
        self.run(("cp", str(source), destination))

    def container_remove(self, identifier: str, *, force: bool = True, check: bool = True) -> DockerResult:
        arguments: list[str] = ["container", "rm"]
        if force:
            arguments.append("-f")
        arguments.append(identifier)
        return self.run(arguments, check=check)

    def container_run(self, arguments: Sequence[str], *, timeout: float | None = None) -> DockerResult:
        return self.run(("run", *arguments), timeout=timeout)

    def image_commit(self, arguments: Sequence[str]) -> None:
        self.run(("commit", *arguments))

    def image_tag(self, source: str, target: str) -> None:
        self.run(("image", "tag", source, target))

    def image_remove(self, reference: str) -> None:
        self.run(("image", "rm", reference))

    def image_save(self, reference: str, output: Path, *, timeout: float | None = None) -> None:
        self.run(("image", "save", "--output", str(output), reference), timeout=timeout)

    def buildx_load(self, arguments: Sequence[str], *, timeout: float | None = None) -> None:
        self.run(("buildx", "build", *arguments), timeout=timeout)

    def volume_present(self, name: str) -> bool:
        result = self.run(("volume", "inspect", name), check=False)
        if result.returncode == 0:
            return True
        lowered = (result.stdout + "\n" + result.stderr).lower()
        if "no such volume" in lowered or "no such object" in lowered:
            return False
        raise NativeBuildError("VOLUME_INSPECT_FAILED", "Docker cache volume presence check failed")

    def volume_create(self, name: str) -> None:
        self.run(("volume", "create", name))


def image_config(inspect: Mapping[str, Any]) -> Mapping[str, Any]:
    value = inspect.get("Config")
    if not isinstance(value, Mapping):
        raise NativeBuildError("IMAGE_CONFIG_INVALID", "Docker image config is missing")
    return value


def image_labels(inspect: Mapping[str, Any]) -> Mapping[str, str]:
    labels = image_config(inspect).get("Labels")
    if labels is None:
        return {}
    if not isinstance(labels, Mapping):
        raise NativeBuildError("IMAGE_CONFIG_INVALID", "Docker image labels are malformed")
    return {str(key): str(value) for key, value in labels.items()}


def assert_linux_amd64(inspect: Mapping[str, Any], *, code: str = "IMAGE_PLATFORM_INVALID") -> None:
    if inspect.get("Architecture") != "amd64" or inspect.get("Os") != "linux":
        raise NativeBuildError(code, "image is not linux/amd64")
