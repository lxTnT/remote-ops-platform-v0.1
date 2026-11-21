from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
RUN_ID = re.compile(r"^[0-9a-f]{32}$")
IMAGE_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
LOCK_PATH = Path("/run/lock/remote-ops-native-candidate.lock")
STOCK_GUACD_IMAGE = "guacamole/guacd:1.6.0"
GUACD_UPSTREAM_COMMIT = "1f664e08feae6e7d15d8146b78acab2e6fb470ae"
GUACD_PATCH_PATH = "gateway/guacd/shared-drive.patch"
GUACD_PATCH_MODE = "guacd-patched"
OFFICIAL_IMAGES: tuple[str, ...] = (
    "mysql:8.4",
    "mysql:8.0",
    "guacamole/guacamole:1.6.0",
    STOCK_GUACD_IMAGE,
    "nginx:1.27-alpine",
)
CUSTOM_IMAGES: tuple[str, ...] = ("api", "gateway", "frontend")
MAVEN_DIGEST_REFERENCE = (
    "maven@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4"
)
MAVEN_OFFLINE_REFERENCE = "maven:remote-ops-offline-b595d844"
MAVEN_OFFLINE_IMAGE_ID = "sha256:9f6afe3614000e4d676585f3e64d26235788709a34d1189e086a5c5abcf8da09"
MAVEN_CACHE_VOLUME = "remoteops-fe009-production-maven-cache"
PUBLIC_ERROR_MESSAGES = {
    "NATIVE_LINUX_REQUIRED": "native execution requires the assigned Linux builder",
    "SOURCE_WORKTREE_DIRTY": "frozen source worktree is not clean",
    "SOURCE_COMMIT_NOT_HEAD": "source commit does not match the clean HEAD",
    "SOURCE_COMMIT_UNKNOWN": "source commit is not available in the repository",
    "OUTPUT_ALREADY_EXISTS": "candidate output already exists",
    "DOCKER_COMMAND_FAILED": "controlled Docker command failed",
    "COMMAND_TIMEOUT": "controlled command timed out; state requires review",
    "OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE": "atomic no-replace publication is unavailable",
    "RESUME_INPUT_CHANGED": "resume inputs differ from the original run",
    "RESUME_UNKNOWN": "unknown run state cannot be retried automatically",
    "UNEXPECTED_ERROR": "native build operation failed safely; state requires review",
    "INTERRUPTED": "native build was interrupted; state requires review",
    "LEGACY_REFERENCE_REQUIRED": "approved legacy reference input is required",
    "LEGACY_REFERENCE_INVALID": "approved legacy reference input is invalid",
    "LEGACY_REFERENCE_HASH_MISMATCH": "approved legacy reference hash differs",
    "LEGACY_REFERENCE_CHANGED": "approved legacy reference changed while it was read",
    "MAVEN_CACHE_MISSING": "fixed Maven cache volume is unavailable",
    "PATCHED_GUACD_INVALID": "versioned guacd image input is invalid or differs from its provenance",
    "PATCHED_GUACD_PROFILE_UNSUPPORTED": "patched guacd requires full native build without a legacy reference",
}


class NativeBuildError(RuntimeError):
    """A fail-closed error with a stable, reportable reason code."""

    def __init__(self, code: str, message: str, *, phase: str | None = None) -> None:
        self.code = code
        self.phase = phase
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class BuildRequest:
    source_commit: str
    image_tag: str
    output_directory: Path
    api_baseline_image: str
    gateway_baseline_image: str
    repository: Path
    plan: bool = False
    resume_run: str | None = None
    legacy_reference: Path | None = None
    legacy_reference_sha256: str | None = None
    reuse_mode: str = 'full'
    reuse_from: Path | None = None
    reuse_from_sha256: str | None = None
    patched_guacd_image_id: str | None = None

    @property
    def validation_profile(self) -> str:
        if (self.legacy_reference is None) != (self.legacy_reference_sha256 is None):
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "reference path/hash must be supplied together")
        return "native" if self.legacy_reference is None and self.legacy_reference_sha256 is None else "migration-compare"

    @property
    def api_target(self) -> str:
        return f"remote-ops/api:{self.image_tag}"

    @property
    def gateway_target(self) -> str:
        return f"remote-ops/gateway:{self.image_tag}"

    @property
    def frontend_target(self) -> str:
        return f"remote-ops/frontend:{self.image_tag}"

    @property
    def guacd_target(self) -> str:
        return f"remote-ops/guacd:{self.image_tag}"

    def as_input_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["output_directory"] = str(self.output_directory)
        value["repository"] = str(self.repository)
        value.pop("plan", None)
        value.pop("resume_run", None)
        if self.patched_guacd_image_id is None:
            value.pop("patched_guacd_image_id")
        value["validation_profile"] = self.validation_profile
        if value.get("legacy_reference") is not None:
            value["legacy_reference"] = str(value["legacy_reference"])
        if value.get('reuse_from') is not None:value['reuse_from']=str(value['reuse_from'])
        if self.reuse_mode=='full' and self.reuse_from is None:
            for key in ('reuse_mode','reuse_from','reuse_from_sha256'):value.pop(key,None)
        return value


def git_status(repository: Path) -> tuple[str, ...]:
    result = subprocess.run(
        ["git", "-C", str(repository), "status", "--porcelain", "--untracked-files=all"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise NativeBuildError("SOURCE_GIT_UNAVAILABLE", "unable to inspect the source worktree")
    return tuple(line for line in result.stdout.splitlines() if line)


def git_head(repository: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        encoding="ascii",
        errors="replace",
    )
    head = result.stdout.strip().lower()
    if result.returncode != 0 or not FULL_SHA.fullmatch(head):
        raise NativeBuildError("SOURCE_GIT_UNAVAILABLE", "unable to resolve the frozen source HEAD")
    return head


def commit_exists(repository: Path, commit: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(repository), "cat-file", "-e", f"{commit}^{{commit}}"],
        check=False,
        capture_output=True,
        text=True,
        encoding="ascii",
        errors="replace",
    )
    return result.returncode == 0


def validate_request(
    request: BuildRequest,
    *,
    require_linux: bool = False,
    check_source: bool = True,
) -> BuildRequest:
    if request.reuse_mode not in {'full','shadow','auto'}:
        raise NativeBuildError('T2_MODE_INVALID','unknown reuse mode')
    if request.reuse_mode!='full' and request.validation_profile!='native':
        raise NativeBuildError('T2_PROFILE_INVALID','reuse requires the native profile')
    if (request.reuse_from is None) != (request.reuse_from_sha256 is None):
        raise NativeBuildError('T2_REFERENCE_PAIR_INVALID','reuse reference path and hash must be paired')
    if request.reuse_from is not None and (not request.reuse_from.is_absolute()
            or not re.fullmatch('[0-9a-f]{64}',request.reuse_from_sha256 or '')
            or request.reuse_mode=='full'):
        raise NativeBuildError('T2_REFERENCE_INVALID','invalid reuse reference')
    output = request.output_directory
    if not output.is_absolute():
        raise NativeBuildError(
            "OUTPUT_DIRECTORY_MUST_BE_ABSOLUTE",
            "output directory must be an absolute path",
        )
    if output == Path(output.anchor) or output.name in {"", ".", ".."}:
        raise NativeBuildError("OUTPUT_DIRECTORY_INVALID", "output directory must be a new child directory")
    if not FULL_SHA.fullmatch(request.source_commit):
        raise NativeBuildError("SOURCE_COMMIT_INVALID", "source commit must be a full lowercase 40-character SHA")
    if not IMAGE_TAG.fullmatch(request.image_tag):
        raise NativeBuildError("IMAGE_TAG_INVALID", "image tag is outside the controlled character set")
    if not request.api_baseline_image or not request.gateway_baseline_image:
        raise NativeBuildError("BASELINE_IMAGE_REQUIRED", "both baseline image references are required")
    for reference in (request.api_baseline_image, request.gateway_baseline_image):
        if reference.startswith("-") or any(character.isspace() or character == "\x00" for character in reference):
            raise NativeBuildError("BASELINE_IMAGE_INVALID", "baseline image reference contains an unsafe argument")
    targets = {request.api_target, request.gateway_target, request.frontend_target}
    if request.api_baseline_image in targets or request.gateway_baseline_image in targets:
        raise NativeBuildError("BASELINE_USES_OUTPUT_TAG", "baseline image may not use a candidate output tag")
    if not request.repository.is_absolute():
        raise NativeBuildError("REPOSITORY_MUST_BE_ABSOLUTE", "repository must be an absolute path")
    if require_linux and not sys.platform.startswith("linux"):
        raise NativeBuildError(
            "NATIVE_LINUX_REQUIRED",
            "execution requires Linux for renameat2, flock and the Docker daemon contract",
        )
    if not request.repository.is_dir():
        raise NativeBuildError("SOURCE_REPOSITORY_MISSING", "source repository directory is missing")
    if check_source:
        changes = git_status(request.repository)
        if changes:
            raise NativeBuildError(
                "SOURCE_WORKTREE_DIRTY",
                "frozen source worktree contains changes",
            )
        head = git_head(request.repository)
        if head != request.source_commit:
            raise NativeBuildError(
                "SOURCE_COMMIT_NOT_HEAD",
                "source commit must equal the clean repository HEAD",
            )
        if not commit_exists(request.repository, request.source_commit):
            raise NativeBuildError("SOURCE_COMMIT_UNKNOWN", "source commit is not present in the repository")
    if (request.legacy_reference is None) != (request.legacy_reference_sha256 is None):
        raise NativeBuildError("LEGACY_REFERENCE_INVALID", "reference path/hash must be supplied together")
    if request.legacy_reference is not None:
        if not isinstance(request.legacy_reference, Path):
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "reference path must be a nonempty absolute Path")
        if not request.legacy_reference.is_absolute():
            raise NativeBuildError(
                "LEGACY_REFERENCE_INVALID",
                "legacy reference path must be absolute",
            )
        if request.legacy_reference.is_symlink() or not request.legacy_reference.is_file():
            raise NativeBuildError(
                "LEGACY_REFERENCE_INVALID",
                "legacy reference must be a regular file",
            )
    if request.legacy_reference_sha256 is not None and not re.fullmatch(
        r"[0-9a-f]{64}", request.legacy_reference_sha256
    ):
        raise NativeBuildError(
            "LEGACY_REFERENCE_INVALID",
            "legacy reference SHA-256 must be lowercase hexadecimal",
        )
    if request.patched_guacd_image_id is not None:
        if not IMAGE_ID.fullmatch(request.patched_guacd_image_id):
            raise NativeBuildError("PATCHED_GUACD_INVALID", "expected a full lowercase image ID")
        if request.reuse_mode != "full" or request.validation_profile != "native":
            raise NativeBuildError(
                "PATCHED_GUACD_PROFILE_UNSUPPORTED", "patched guacd cannot reuse comparison material"
            )
    if request.resume_run is not None and not RUN_ID.fullmatch(request.resume_run):
        raise NativeBuildError("RESUME_RUN_INVALID", "resume run must be a lowercase UUID hex string")
    return request


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )


def digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise NativeBuildError("INPUT_READ_FAILED", f"unable to read {path}") from exc
    return digest.hexdigest()


def require_full_image_id(value: str, *, code: str = "IMAGE_ID_INVALID") -> str:
    normalized = value.strip().lower()
    if not IMAGE_ID.fullmatch(normalized):
        raise NativeBuildError(code, "Docker image identity must be a complete sha256 ID")
    return normalized


def require_run_id(value: str) -> str:
    normalized = value.lower()
    if not RUN_ID.fullmatch(normalized):
        raise NativeBuildError("RUN_ID_INVALID", "run ID must be a lowercase UUID hex string")
    return normalized


def safe_relative_path(value: str) -> str:
    """Validate a repository/archive path without resolving symlinks."""

    if not value or value.startswith(("/", "\\")):
        raise NativeBuildError("SOURCE_PATH_UNSAFE", "source path must be relative")
    parts = value.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise NativeBuildError("SOURCE_PATH_UNSAFE", "source path contains an unsafe component")
    return "/".join(parts)


def is_safe_regular(path: Path) -> bool:
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def public_error_message(code: str) -> str:
    return PUBLIC_ERROR_MESSAGES.get(code, "native build operation rejected")


def serialize_error(error: BaseException) -> dict[str, str]:
    if isinstance(error, NativeBuildError):
        return {
            "code": error.code,
            "message": public_error_message(error.code),
            **({"phase": error.phase} if error.phase else {}),
        }
    if isinstance(error, KeyboardInterrupt):
        return {"code": "INTERRUPTED", "message": public_error_message("INTERRUPTED")}
    return {"code": "UNEXPECTED_ERROR", "message": public_error_message("UNEXPECTED_ERROR")}
