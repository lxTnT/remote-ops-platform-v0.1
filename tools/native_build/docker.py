from __future__ import annotations

import json
import shutil
import subprocess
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
