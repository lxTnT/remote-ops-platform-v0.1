from __future__ import annotations

import os
import hashlib
import json
import stat
import shutil
import subprocess
import sys
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

from .contracts import (
    MAVEN_CACHE_VOLUME,
    MAVEN_DIGEST_REFERENCE,
    MAVEN_OFFLINE_IMAGE_ID,
    MAVEN_OFFLINE_REFERENCE,
    GUACD_PATCH_PATH,
    OFFICIAL_IMAGES,
    STOCK_GUACD_IMAGE,
    BuildRequest,
    NativeBuildError,
    commit_exists,
    canonical_json,
    digest_json,
    git_head,
    git_status,
    serialize_error,
    sha256_file,
    validate_request,
)
from .docker import DockerAdapter, assert_linux_amd64
from .images import (
    Baseline,
    FrontendImageBuilder,
    RebasedImageBuilder,
    assert_tag_absent,
    cleanup_stage_tags,
    export_archives,
    inspect_official_images,
    inspect_patched_guacd,
    inspect_official_image,
    load_legacy_reference,
    prepare_rebase_context,
    publish_tags,
    resolve_baseline,
    resolve_frontend_toolchain,
)
from .jar import MavenBuilder
from .receipt import PHASES, ReceiptJournal
from .source import FrozenSource, create_build_attempt, freeze_source, verify_frozen_source
from .transaction import (
    PublicationResult,
    ensure_no_symlink_path,
    rename_noreplace,
    verify_owner_marker,
    write_owner_marker,
    sync_directory,
)


def _run_id() -> str:
    return uuid.uuid4().hex


def _root_for(request: BuildRequest, run_id: str) -> Path:
    return request.output_directory.parent / f".{request.output_directory.name}.native-run-{run_id}"


def _stage_for(request: BuildRequest, run_id: str) -> Path:
    return request.output_directory.parent / f".{request.output_directory.name}.native-stage-{run_id}"


def _assert_parent(request: BuildRequest) -> None:
    parent = request.output_directory.parent
    if parent.exists() and parent.is_symlink():
        raise NativeBuildError("OUTPUT_PATH_UNSAFE", "output parent is a symlink")
    parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    ensure_no_symlink_path(parent, allow_missing_leaf=False)


class NativeCandidateBuilder:
    def __init__(self, request: BuildRequest, *, docker: DockerAdapter | None = None) -> None:
        self.request = request
        self.docker = docker or DockerAdapter()
        self.run_id: str | None = request.resume_run
        self.run_root: Path | None = None
        self.stage_output: Path | None = None
        self.journal: ReceiptJournal | None = None
        self.final_tags: dict[str, tuple[str, str]] = {}
        self.stage_results: dict[str, dict[str, Any]] = {}
        self.tags_published = False
        self.output_published = False
        self.publication_state = "not_published"
        self.legacy_reference: Any = None
        self._legacy_reference_identity: tuple[int, int, int, int, int] | None = None
        self._legacy_reference_digest: str | None = None
        self.reuse_session = None

    @property
    def journal_required(self) -> ReceiptJournal:
        if self.journal is None:
            raise RuntimeError("journal is not initialized")
        return self.journal

    def plan(self) -> dict[str, Any]:
        # Plan is read-only, but it has the same frozen-source identity gate as
        # execution.  A malformed or dirty source must be rejected before any
        # dependency inventory is presented as actionable.
        validate_request(self.request, check_source=True)
        missing: list[dict[str, str]] = []

        def check(name: str, callback) -> Any:
            try:
                return callback()
            except NativeBuildError as exc:
                missing.append({"name": name, **serialize_error(exc)})
            except (OSError, subprocess.SubprocessError):
                missing.append({"name": name, "code": "PLAN_CHECK_FAILED", "message": "read-only plan check failed"})
            return None

        checks: dict[str, Any] = {
            "linux_execution": os.name != "nt" and sys.platform.startswith("linux"),
            "docker_cli": shutil.which("docker") is not None,
            "node": shutil.which("node") is not None,
            "npm": shutil.which("npm") is not None,
            "source_commit": self.request.source_commit,
            "image_tag": self.request.image_tag,
            "output_directory": str(self.request.output_directory),
            "api_target": self.request.api_target,
            "gateway_target": self.request.gateway_target,
            "frontend_target": self.request.frontend_target,
            "official_images": {},
            "no_pull": True,
            "reuse_enabled": False,
            "output_atomic_primitive": "renameat2(RENAME_NOREPLACE)",
            "lock": "/run/lock/remote-ops-native-candidate.lock",
            "phases": list(PHASES),
        }
        checks["validation_profile"] = self.request.validation_profile
        checks['reuse_mode']=self.request.reuse_mode
        if self.request.reuse_mode!='full':
            from runtime_release import artifact_proof
            checks['reuse_evaluation']='QUALIFICATION_AND_OWNED_DEPENDENCY_PROBE_AT_EXECUTION'
            checks['component_inputs']={role:{'input_files':rows,'artifact_source_digest':artifact_proof.input_digest(rows)}
                for role in artifact_proof.ROLES for rows in [artifact_proof.git_inputs(self.request.repository,self.request.source_commit,role)]}
            checks['reuse_reference']='REQUESTED_NOT_YET_QUALIFIED' if self.request.reuse_from else 'NO_REFERENCE'
        checks["native_validation"] = ["frozen-source-full-view", "git-executable-metadata", "effective-config-rootfs", "frontend-dist-config-full-view", "single-link-final-files"]
        if self.request.validation_profile == "native":
            checks["legacy_reference"] = {"status": "NOT_REQUESTED", "path": None, "record": None}
        else:
            try:
                actual = sha256_file(self.request.legacy_reference)
                checks["legacy_reference"] = {
                    "path": str(self.request.legacy_reference),
                    "expected_sha256": self.request.legacy_reference_sha256,
                    "actual_sha256": actual,
                    "hash_matches": actual == self.request.legacy_reference_sha256,
                }
                if actual != self.request.legacy_reference_sha256:
                    missing.append(
                        {
                            "name": "legacy_reference",
                            "code": "LEGACY_REFERENCE_HASH_MISMATCH",
                            "message": "approved legacy reference hash differs",
                        }
                    )
                else:
                    self.legacy_reference = self._load_reference()
            except NativeBuildError as exc:
                missing.append({"name": "legacy_reference", **serialize_error(exc)})
        checks["source"] = {
            "head": git_head(self.request.repository),
            "clean": not bool(git_status(self.request.repository)),
            "commit_exists": commit_exists(self.request.repository, self.request.source_commit),
        }
        if not checks["source"]["commit_exists"]:
            raise NativeBuildError("SOURCE_COMMIT_UNKNOWN", "source commit is not present in the repository")
        checks["output"] = {
            "parent": str(self.request.output_directory.parent),
            "target_absent": not self.request.output_directory.exists() and not self.request.output_directory.is_symlink(),
        }
        try:
            ensure_no_symlink_path(self.request.output_directory.parent, allow_missing_leaf=False)
            checks["output"]["parent_safe"] = True
        except NativeBuildError as exc:
            checks["output"]["parent_safe"] = False
            missing.append({"name": "output_parent", **serialize_error(exc)})
        if not checks["output"]["target_absent"]:
            missing.append({"name": "output", "code": "OUTPUT_ALREADY_EXISTS", "message": "candidate output already exists"})
        checks["dependencies"] = {
            "docker_cli": shutil.which("docker") or "MISSING",
            "node": shutil.which("node") or "MISSING",
            "npm": shutil.which("npm") or "MISSING",
            "maven_digest_reference": MAVEN_DIGEST_REFERENCE,
            "maven_offline_reference": MAVEN_OFFLINE_REFERENCE,
            "maven_cache_volume": MAVEN_CACHE_VOLUME,
            "official_set": list(OFFICIAL_IMAGES),
        }
        if not sys.platform.startswith("linux"):
            missing.append({"name": "linux", "code": "NATIVE_LINUX_REQUIRED", "message": "Linux daemon checks were not run"})
        if not checks["docker_cli"]:
            missing.append({"name": "docker_cli", "code": "DOCKER_UNAVAILABLE", "message": "Docker CLI is unavailable"})
        else:
            check("docker_server", lambda: self.docker.run(("version", "--format", "{{.Server.Version}}"), timeout=60))
            for name, reference in (("api_baseline", self.request.api_baseline_image), ("gateway_baseline", self.request.gateway_baseline_image)):
                value = check(name, lambda reference=reference: resolve_baseline(self.docker, reference, self.request.api_target if name == "api_baseline" else self.request.gateway_target, self.request.repository))
                if value is not None:
                    checks.setdefault("baselines", {})[name.split("_")[0]] = asdict(value)
            for image in OFFICIAL_IMAGES:
                value = check(f"official:{image}", lambda image=image: inspect_official_image(self.docker, image))
                if value is not None:
                    try:
                        value = {**value, "inspect": self.docker.image_inspect(image)}
                    except NativeBuildError as exc:
                        missing.append({"name": f"official:{image}", **serialize_error(exc)})
                        value = None
                if value is not None:
                    checks["official_images"][image] = value
            if self.request.patched_guacd_image_id is not None:
                def guacd_plan():
                    patch = subprocess.run(
                        ["git", "-C", str(self.request.repository), "show",
                         f"{self.request.source_commit}:{GUACD_PATCH_PATH}"],
                        capture_output=True, timeout=30, check=False,
                    )
                    stock = checks["official_images"].get(STOCK_GUACD_IMAGE)
                    if patch.returncode != 0 or stock is None:
                        raise NativeBuildError("PATCHED_GUACD_INVALID", "frozen patch or stock image missing")
                    return inspect_patched_guacd(
                        self.docker, self.request.guacd_target, self.request.patched_guacd_image_id,
                        hashlib.sha256(patch.stdout).hexdigest(), stock,
                    )
                checks["patched_guacd"] = check("patched_guacd", guacd_plan)
            def maven_plan():
                if self.docker.image_present(MAVEN_DIGEST_REFERENCE):
                    inspect = self.docker.image_inspect(MAVEN_DIGEST_REFERENCE)
                    assert_linux_amd64(inspect)
                    if MAVEN_DIGEST_REFERENCE not in (inspect.get("RepoDigests") or []):
                        raise NativeBuildError("MAVEN_IMAGE_DIGEST_INVALID", "fixed Maven digest reference is not present")
                    return {"reference": MAVEN_DIGEST_REFERENCE, "image_id": str(inspect.get("Id", ""))}
                if not self.docker.image_present(MAVEN_OFFLINE_REFERENCE):
                    raise NativeBuildError("MAVEN_IMAGE_UNAVAILABLE", "fixed offline Maven image is not present locally")
                inspect = self.docker.image_inspect(MAVEN_OFFLINE_REFERENCE)
                assert_linux_amd64(inspect)
                if str(inspect.get("Id", "")).lower() != MAVEN_OFFLINE_IMAGE_ID:
                    raise NativeBuildError("MAVEN_IMAGE_ID_INVALID", "offline Maven image ID differs from the approved identity")
                return {"reference": MAVEN_OFFLINE_REFERENCE, "image_id": MAVEN_OFFLINE_IMAGE_ID}
            checks["maven"] = check("maven", maven_plan)
            try:
                checks["maven_cache"] = {"present": self.docker.volume_present(MAVEN_CACHE_VOLUME)}
                if not checks["maven_cache"]["present"]:
                    missing.append(
                        {
                            "name": "maven_cache",
                            "code": "MAVEN_CACHE_MISSING",
                            "message": "fixed Maven cache volume is unavailable",
                        }
                    )
            except NativeBuildError as exc:
                missing.append({"name": "maven_cache", **serialize_error(exc)})
            target_rows: dict[str, bool] = {}
            for target in (self.request.api_target, self.request.gateway_target, self.request.frontend_target):
                try:
                    occupied = bool(self.docker.image_present(target))
                    target_rows[target] = occupied
                    if occupied:
                        missing.append(
                            {
                                "name": f"target:{target}",
                                "code": "DOCKER_TAG_ALREADY_EXISTS",
                                "message": "candidate output tag already exists",
                            }
                        )
                except NativeBuildError as exc:
                    missing.append({"name": f"target:{target}", **serialize_error(exc)})
            checks["target_tags"] = target_rows
        toolchain_versions: dict[str, str] = {}
        for name in ("node", "npm"):
            path = checks["dependencies"][name]
            if path == "MISSING":
                missing.append({"name": name, "code": f"FRONTEND_{name.upper()}_MISSING", "message": f"required {name} command is unavailable"})
            else:
                value = check(
                    f"{name}_version",
                    lambda path=path: subprocess.run(
                        [path, "--version"], check=True, capture_output=True, text=True, timeout=30
                    ).stdout.strip(),
                )
                if value is not None:
                    toolchain_versions[name] = str(value)
        checks["toolchain"] = toolchain_versions
        checks["missing_or_invalid"] = missing
        checks["input_snapshot"] = {
            "source_commit": self.request.source_commit,
            "validation_profile": self.request.validation_profile,
            "image_tag": self.request.image_tag,
            "output_directory": str(self.request.output_directory),
            "legacy_reference": checks.get("legacy_reference"),
            "baselines": checks.get("baselines", {}),
            "official_images": checks.get("official_images", {}),
            "maven": checks.get("maven"),
            "maven_cache": checks.get("maven_cache"),
            "target_tags": checks.get("target_tags", {}),
            "platform": "linux/amd64",
            "offline": True,
            "reuse_enabled": False,
        }
        if self.request.patched_guacd_image_id is not None:
            checks["input_snapshot"]["patched_guacd_image_id"] = self.request.patched_guacd_image_id
            checks["input_snapshot"]["patched_guacd"] = checks.get("patched_guacd")
        checks["input_digest"] = digest_json(checks["input_snapshot"])
        return {"schema_version": 1, "status": "PLAN", "checks": checks}

    def _prepare_journal(self, run_id: str, run_root: Path) -> ReceiptJournal:
        journal_path = run_root / "journal.json"
        if self.request.resume_run is not None:
            if run_root.is_symlink() or not run_root.is_dir():
                raise NativeBuildError("RESUME_RUN_INVALID", "resume run root is not an owned directory")
            verify_owner_marker(run_root, run_id)
            try:
                journal_info = journal_path.lstat()
                current_uid = int(getattr(os, "getuid", lambda: -1)())
                if (
                    stat.S_ISLNK(journal_info.st_mode)
                    or not stat.S_ISREG(journal_info.st_mode)
                    or journal_info.st_nlink != 1
                    or (sys.platform.startswith("linux") and stat.S_IMODE(journal_info.st_mode) != 0o600)
                    or (sys.platform.startswith("linux") and journal_info.st_uid != current_uid)
                ):
                    raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal identity is not exact")
            except OSError as exc:
                raise NativeBuildError("RESUME_JOURNAL_INVALID", "resume journal cannot be inspected") from exc
            journal = ReceiptJournal.load(journal_path)
            if journal.run_id != run_id:
                raise NativeBuildError("RESUME_RUN_MISMATCH", "resume journal path does not match the requested run")
            snapshot = journal.data.get("input_snapshot", {})
            if snapshot.get("validation_profile") is not None:
                reference = snapshot.get("legacy_reference", {})
                requested_path = str(self.request.legacy_reference) if self.request.legacy_reference is not None else None
                if (snapshot["validation_profile"] != self.request.validation_profile
                    or reference.get("path") != requested_path
                    or reference.get("expected_sha256") != self.request.legacy_reference_sha256):
                    raise NativeBuildError("RESUME_INPUT_CHANGED", "resume profile/reference differs from the original run")
            return journal
        run_root.mkdir(mode=0o700, parents=False, exist_ok=False)
        run_root.chmod(0o700)
        write_owner_marker(run_root, run_id)
        journal = ReceiptJournal(
            journal_path,
            run_id=run_id,
            source_commit=self.request.source_commit,
            input_snapshot={},
        )
        journal.write()
        return journal

    def _load_reference(self) -> Any:
        path = self.request.legacy_reference
        expected = self.request.legacy_reference_sha256
        if path is None or expected is None:
            raise NativeBuildError("LEGACY_REFERENCE_REQUIRED", "approved legacy reference input is required")
        before = self._reference_identity(path)
        actual = sha256_file(path)
        if actual != expected:
            raise NativeBuildError("LEGACY_REFERENCE_HASH_MISMATCH", "approved legacy reference hash differs")
        reference = load_legacy_reference(path, expected, self.request.source_commit)
        if self._reference_identity(path) != before:
            raise NativeBuildError("LEGACY_REFERENCE_CHANGED", "approved legacy reference changed while it was read")
        self._legacy_reference_identity = before
        self._legacy_reference_digest = actual
        return reference

    @staticmethod
    def _reference_identity(path: Path) -> tuple[int, int, int, int, int]:
        try:
            ensure_no_symlink_path(path.parent, allow_missing_leaf=False)
            info = path.lstat()
        except OSError as exc:
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "approved legacy reference cannot be inspected") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "approved legacy reference identity is unsafe")
        return (int(info.st_dev), int(info.st_ino), int(info.st_size), int(info.st_mtime_ns), int(info.st_mode))

    def _maven_snapshot(self) -> dict[str, Any]:
        resolver = MavenBuilder(self.docker, self.journal_required)
        image, image_id = resolver.resolve_image()
        present = bool(self.docker.volume_present(MAVEN_CACHE_VOLUME))
        if not present:
            raise NativeBuildError("MAVEN_CACHE_MISSING", "fixed Maven cache volume is unavailable")
        return {"reference": image, "image_id": image_id, "cache": {"name": MAVEN_CACHE_VOLUME, "present": True}}

    def _preflight(self) -> tuple[Baseline, Baseline, dict[str, dict[str, str]]]:
        api = resolve_baseline(
            self.docker,
            self.request.api_baseline_image,
            self.request.api_target,
            self.request.repository,
        )
        gateway = resolve_baseline(
            self.docker,
            self.request.gateway_baseline_image,
            self.request.gateway_target,
            self.request.repository,
        )
        official = inspect_official_images(self.docker)
        # Archive validation needs the complete planned daemon inspect, while
        # the manifest deliberately carries only the stable 11-field identity.
        for image, row in official.items():
            row["inspect"] = self.docker.image_inspect(image)
        resolve_frontend_toolchain()
        return api, gateway, official

    def _input_snapshot(
        self,
        frozen: FrozenSource,
        api: Baseline,
        gateway: Baseline,
        official: Mapping[str, Mapping[str, str]],
    ) -> dict[str, Any]:
        native_paths = [frozen.context / "tools/build-native-candidate.py"] + sorted(
            (frozen.context / "tools/native_build").rglob("*.py")
        )
        native_code = {
            path.relative_to(frozen.context).as_posix(): sha256_file(path)
            for path in native_paths
        }
        if self.legacy_reference is not None:
            if hasattr(self.legacy_reference, "__dataclass_fields__"):
                reference_record: Any = asdict(self.legacy_reference)
            elif isinstance(self.legacy_reference, Mapping):
                reference_record = dict(self.legacy_reference)
            else:
                reference_record = {"value": str(self.legacy_reference)}
            if isinstance(reference_record, dict) and isinstance(reference_record.get("path"), Path):
                reference_record["path"] = str(reference_record["path"])
            actual_reference_digest = sha256_file(self.request.legacy_reference) if self.request.legacy_reference else None
            if (
                self.request.legacy_reference is None
                or self._legacy_reference_identity is None
                or self._reference_identity(self.request.legacy_reference) != self._legacy_reference_identity
                or actual_reference_digest != self._legacy_reference_digest
            ):
                raise NativeBuildError("LEGACY_REFERENCE_CHANGED", "approved legacy reference changed after validation")
            reference_snapshot: Any = {
                "path": str(self.request.legacy_reference),
                "expected_sha256": self.request.legacy_reference_sha256,
                "actual_sha256": actual_reference_digest,
                "record": reference_record,
            }
        else:
            reference_snapshot = {
                "path": str(self.request.legacy_reference) if self.request.legacy_reference else None,
                "expected_sha256": self.request.legacy_reference_sha256,
                "record": None,
                "status": "NOT_REQUESTED",
            }
        if hasattr(self.docker, "volume_present") and self.journal is not None:
            maven = self._maven_snapshot()
        else:
            maven = {
                "reference": "UNRESOLVED",
                "image_id": "UNRESOLVED",
                "cache": {"name": MAVEN_CACHE_VOLUME, "present": False},
            }
        return {
            "source_commit": self.request.source_commit,
            "validation_profile": self.request.validation_profile,
            "source_digest": frozen.source_digest,
            "image_tag": self.request.image_tag,
            "output_directory": str(self.request.output_directory),
            "api_baseline": asdict(api),
            "gateway_baseline": asdict(gateway),
            "official_images": {key: dict(value) for key, value in official.items()},
            **({"patched_guacd_image_id": self.request.patched_guacd_image_id}
               if self.request.patched_guacd_image_id is not None else {}),
            "platform": "linux/amd64",
            "offline": True,
            "reuse_enabled": False,
            "archive_helper": str(self.request.repository / "tools" / "rewrite-docker-archive-tag.py"),
            "tool_inputs": {
                relative: sha256_file(frozen.context / relative)
                for relative in (
                    "tools/build-pure-python-wheel.py",
                    "tools/rewrite-docker-archive-tag.py",
                    "deploy/p2-003/scripts/verify-offline-rebase.py",
                    "tools/artifact-inputs/native-build.json",
                )
            },
            "native_code": native_code,
            "toolchain": self._toolchain_snapshot(),
            "maven": maven,
            "maven_cache": dict(maven.get("cache", {})),
            "legacy_reference": reference_snapshot,
            "target_tags": self._target_tag_snapshot(),
        }

    def _target_tag_snapshot(self) -> dict[str, dict[str, bool]]:
        rows: dict[str, dict[str, bool]] = {}
        if not hasattr(self.docker, "image_present"):
            return rows
        for target in (self.request.api_target, self.request.gateway_target, self.request.frontend_target):
            present = bool(self.docker.image_present(target))
            owned = self._owned_identity("final-tag", target) if self.journal is not None else None
            if owned:
                if not present or self.docker.image_id(target) != owned:
                    raise NativeBuildError("DOCKER_TAG_EXTERNAL_REPLACEMENT", f"owned final tag changed: {target}")
                # A tag already published by this run is not a new input.  It
                # remains bound by owned_objects and is rechecked separately.
                present = False
            rows[target] = {"present": present}
        return rows

    def _toolchain_snapshot(self) -> dict[str, str]:
        result = self.docker.run(("version", "--format", "{{.Server.Version}}"), timeout=60)
        docker_version = result.stdout.strip()
        if not docker_version:
            raise NativeBuildError("DOCKER_VERSION_UNAVAILABLE", "Docker server version is missing")
        values = {"python": sys.version.split()[0], "docker_server": docker_version}
        for name in ("node", "npm"):
            path = shutil.which(name)
            if path is None:
                values[name] = "MISSING"
                continue
            values[f"{name}_path"] = str(Path(path).resolve())
            try:
                command = subprocess.run(
                    [path, "--version"],
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise NativeBuildError("TOOLCHAIN_VERSION_UNAVAILABLE", f"unable to resolve {name} version") from exc
            if command.returncode != 0 or not command.stdout.strip():
                raise NativeBuildError("TOOLCHAIN_VERSION_UNAVAILABLE", f"unable to resolve {name} version")
            values[name] = command.stdout.strip()
        return values

    def _create_or_load_source(self) -> FrozenSource:
        journal = self.journal_required
        source_row = journal.data.get("phase_results", {}).get("SOURCE", {})
        artifact = source_row.get("source") if isinstance(source_row, dict) else None
        if journal.phase_complete("SOURCE") and isinstance(artifact, dict):
            root = Path(str(artifact.get("root", "")))
            context = Path(str(artifact.get("context", "")))
            archive = Path(str(artifact.get("archive", "")))
            source_digest = str(artifact.get("source_digest", ""))
            archive_digest = str(artifact.get("archive_digest", ""))
            if root.is_dir() and context.is_dir() and archive.is_file() and source_digest and archive_digest:
                return verify_frozen_source(
                    root=root,
                    context=context,
                    archive=archive,
                    run_root=self.run_root_required,
                    run_id=self.run_id or "",
                    source_commit=self.request.source_commit,
                    source_digest=source_digest,
                    archive_digest=archive_digest,
                )
            raise NativeBuildError("RESUME_SOURCE_INVALID", "completed source phase is no longer available")
        frozen = freeze_source(self.request.repository, self.request.source_commit, self.run_root_required, self.run_id or "")
        journal.record_phase(
            "SOURCE",
            "COMPLETE",
            source={
                "root": str(frozen.root),
                "context": str(frozen.context),
                "archive": str(frozen.archive),
                "source_digest": frozen.source_digest,
                "archive_digest": frozen.archive_digest,
            },
        )
        return frozen

    @property
    def run_root_required(self) -> Path:
        if self.run_root is None:
            raise RuntimeError("run root is not initialized")
        return self.run_root

    @property
    def stage_output_required(self) -> Path:
        if self.stage_output is None:
            raise NativeBuildError("OUTPUT_STAGE_MISSING", "native staging output is missing")
        return self.stage_output

    def _owned_identity(self, kind: str, identity: str) -> str | None:
        for entry in reversed(self.journal_required.data.get("owned_objects", [])):
            if isinstance(entry, dict) and entry.get("kind") == kind and entry.get("identity") == identity:
                value = entry.get("image_id")
                return str(value) if value else None
        return None

    def _check_output_and_tags(self, stage_tags: Mapping[str, str]) -> None:
        resuming = self.request.resume_run is not None
        if self.request.output_directory.exists() or self.request.output_directory.is_symlink():
            if not (resuming and self.journal_required.phase_complete("PUBLISH")):
                raise NativeBuildError("OUTPUT_ALREADY_EXISTS", "final output directory already exists")
        if self.stage_output is not None and self.stage_output.exists():
            if not (resuming and self.journal_required.phase_complete("EXPORT_VALIDATE")):
                raise NativeBuildError("OUTPUT_STAGE_COLLISION", "native staging output already exists")
        for target in (self.request.api_target, self.request.gateway_target, self.request.frontend_target):
            if resuming:
                owned = self._owned_identity("final-tag", target)
                if owned:
                    if self.docker.image_id(target) != owned:
                        raise NativeBuildError("DOCKER_TAG_EXTERNAL_REPLACEMENT", f"owned final tag changed: {target}")
                    continue
            assert_tag_absent(self.docker, target)
        for component, tag in stage_tags.items():
            if resuming:
                owned = self._owned_identity("image", tag)
                if owned:
                    if self.docker.image_id(tag) != owned:
                        raise NativeBuildError("DOCKER_TAG_EXTERNAL_REPLACEMENT", f"owned staging tag changed: {tag}")
                    continue
            assert_tag_absent(self.docker, tag)

    def _record_failure(self, phase: str, error: BaseException) -> None:
        journal = self.journal_required
        serialized = serialize_error(error)
        if self.output_published and journal.phase_complete("PUBLISH"):
            journal.data.setdefault("supplemental_failures", []).append(serialized)
            journal.set_cleanup("PENDING", failures=["PUBLISHED_OUTPUT_FINALIZATION_PENDING"])
            return
        unknown = serialized["code"] in {
            "COMMAND_TIMEOUT",
            "CONTAINER_WAIT_INVALID",
            "DOCKER_JSON_INVALID",
            "OUTPUT_PUBLICATION_UNKNOWN",
            "OUTPUT_ATOMIC_RENAME_FAILED",
            "OUTPUT_PARENT_FSYNC_FAILED",
            "INTERRUPTED",
        }
        if self.publication_state in {"unknown", "published"}:
            unknown = True
        if journal.data.get("phase_results", {}).get(phase, {}).get("state") == "UNKNOWN":
            unknown = True
        pending = self._pending_containers()
        if any(row.get("state") != "CLEANUP_PENDING" for row in pending.values()):
            unknown = True
        if pending:
            journal.set_cleanup("PENDING", failures=["OWNED_CONTAINER_UNRESOLVED"])
        journal.record_phase(phase, "UNKNOWN" if unknown else "FAILED", primary_failure=serialized)

    def _pending_containers(self) -> dict[str, Mapping[str, Any]]:
        latest: dict[str, Mapping[str, Any]] = {}
        for row in self.journal_required.data.get("owned_objects", []):
            if isinstance(row, dict) and row.get("kind") in {"container", "container-intent"}:
                latest[str(row.get("identity", ""))] = row
        return {cid: row for cid, row in latest.items() if row.get("state") not in {"CLEANED", "RESOLVED"}}

    def _cleanup_owned_containers(self) -> list[str]:
        if not self._pending_containers():
            return []
        cleanup = getattr(self.docker, "cleanup_confirmed_containers", None)
        if not callable(cleanup):
            return ["OWNED_CONTAINER_UNRESOLVED"]
        return list(cleanup())

    def _rollback_published_tags(self) -> list[str]:
        failures: list[str] = []
        # Only a journal-confirmed tag belongs to this run.  A plan entry or a
        # same-ID foreign tag is never sufficient evidence for deletion.
        for entry in self.journal_required.data.get("owned_objects", []):
            if not isinstance(entry, dict) or entry.get("kind") != "final-tag":
                continue
            if str(entry.get("state", "CONFIRMED")).upper() not in {"CONFIRMED", "PUBLISHED"}:
                continue
            target = str(entry.get("identity", ""))
            expected_id = str(entry.get("image_id", ""))
            if not target or not expected_id:
                continue
            try:
                if not self.docker.image_present(target):
                    continue
                observed = self.docker.image_id(target)
                if observed != expected_id:
                    failures.append(f"DOCKER_TAG_EXTERNAL_REPLACEMENT:{target}")
                    continue
                self.docker.image_remove(target)
            except NativeBuildError as exc:
                failures.append(f"{exc.code}:{target}")
        return failures

    def _cleanup_owned_stage_tags(self, *, preserve_verified_artifacts: bool = False) -> list[str]:
        failures: list[str] = []
        verified = {(row.get("stage_tag"), row.get("image_id")) for row in self.journal_required.data.get("artifacts", [])
                    if isinstance(row, dict) and row.get("kind") == "image"} if preserve_verified_artifacts else set()
        for entry in self.journal_required.data.get("owned_objects", []):
            if not isinstance(entry, dict) or entry.get("kind") != "image":
                continue
            tag = str(entry.get("identity", ""))
            expected = str(entry.get("image_id", ""))
            if (tag, expected) in verified:
                continue
            if str(entry.get("state", "CONFIRMED")).upper() not in {"CONFIRMED", "PUBLISHED"}:
                continue
            if not tag.startswith("remote-ops/") or "native-stage-" not in tag:
                continue
            try:
                if not self.docker.image_present(tag):
                    continue
                if self.docker.image_id(tag) != expected:
                    raise NativeBuildError("STAGING_IMAGE_EXTERNAL_CHANGE", f"staging tag changed: {tag}")
                self.docker.image_remove(tag)
            except NativeBuildError as exc:
                failures.append(f"{exc.code}:{tag}")
        return failures

    def _remove_owned_stage_output(self) -> list[str]:
        if self.stage_output is None or not self.stage_output.exists():
            return []
        failures: list[str] = []
        try:
            if self.stage_output.is_symlink() or not self.stage_output.is_dir():
                raise NativeBuildError("OUTPUT_STAGE_UNSAFE", "staging output changed to a non-directory")
            verify_owner_marker(self.stage_output, self.run_id or "")
            for path in self.stage_output.rglob("*"):
                if path.is_symlink():
                    raise NativeBuildError("OUTPUT_STAGE_UNSAFE", "staging output contains a symlink")
            shutil.rmtree(self.stage_output)
        except (OSError, NativeBuildError) as exc:
            failures.append(f"{getattr(exc, 'code', 'STAGING_OUTPUT_CLEANUP_FAILED')}:{self.stage_output}")
        return failures

    def _verify_published_output(self, *, require_result: bool = True) -> None:
        output = self.request.output_directory
        if output.is_symlink() or not output.is_dir():
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output directory is unavailable")
        transfer = self.journal_required.data.get("publication_transfer", {})
        if transfer.get("source") != str(self.stage_output) or transfer.get("target") != str(output):
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "private directory transfer receipt is missing")
        verify_owner_marker(output, self.run_id or "", transferred_from=self.stage_output,
                            directory_identity=(transfer.get("device"), transfer.get("inode")),
                            marker_sha256=transfer.get("marker_sha256"), allow_removed_after_transfer=True)
        archive_rows = [item for item in self.journal_required.data.get("artifacts", []) if item.get("kind") == "image-archive"]
        if len(archive_rows) != 8:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output receipt is missing archive rows")
        manifest_path = output / "MANIFEST.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output manifest is missing")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output manifest is invalid") from exc
        if not isinstance(manifest, list) or len(manifest) != 8:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output manifest is incomplete")
        exported = self.journal_required.data.get("phase_results", {}).get("EXPORT_VALIDATE", {})
        if manifest != exported.get("manifest"):
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "complete manifest differs from private export receipt")
        fields = {"image", "image_id", "platform", "source_commit", "repo_digest", "build_mode", "baseline_image_id", "baseline_original_revision", "baseline_reference", "archive", "sha256"}
        patched_tag = self.request.guacd_target if self.request.patched_guacd_image_id else None
        if any(
            not isinstance(row, dict)
            or set(row) != (fields | {"patch_sha256"} if row.get("image") == patched_tag else fields)
            for row in manifest
        ):
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "manifest fields differ from the build contract")
        manifest_by_image = {row["image"]: row for row in manifest}
        if len(manifest_by_image) != 8:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "manifest image identities are duplicated")
        file_hashes = exported.get("public_file_hashes")
        required_files = {"MANIFEST.json", "MANIFEST.sha256", "ARCHIVES.sha256", "SOURCE-COMMIT.txt", "jar/remote-ops-guacamole-extension-0.1.0.jar", "jar/validation.json", "jar/JAR.sha256"}
        if self.request.reuse_mode!='full':required_files.update({'ARTIFACT-MANIFEST-V2.json','artifact-revocations.json'})
        if not isinstance(file_hashes, dict) or set(file_hashes) != required_files:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "private output integrity receipt is incomplete")
        for relative, expected in file_hashes.items():
            artifact = output / relative
            ensure_no_symlink_path(artifact, allow_missing_leaf=False)
            if not artifact.is_file() or sha256_file(artifact) != expected:
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "published file differs from private output receipt")
        manifest_digest = sha256_file(manifest_path)
        digest_path = output / "MANIFEST.sha256"
        if not digest_path.is_file() or digest_path.read_text(encoding="ascii").strip() != f"{manifest_digest}  MANIFEST.json":
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output manifest hash differs")
        for row in archive_rows:
            name = str(row.get("archive", ""))
            if Path(name).name != name or not name or name in {".", ".."}:
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "archive receipt path is invalid")
            archive = output / name
            if not archive.is_file() or archive.is_symlink() or sha256_file(archive) != str(row.get("sha256", "")):
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output archive differs from its receipt")
            row_fields = fields | {"patch_sha256"} if row.get("image") == patched_tag else fields
            if manifest_by_image.get(row.get("image")) != {key: row.get(key) for key in row_fields}:
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output manifest differs from its receipt")
        source_commit = output / "SOURCE-COMMIT.txt"
        if not source_commit.is_file() or source_commit.read_text(encoding="ascii").strip() != self.request.source_commit:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output source identity differs")
        result_path = output / "result.json"
        if result_path.is_symlink():
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "result receipt path is unsafe")
        if require_result:
            if not result_path.is_file() or result_path.is_symlink():
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output result receipt is missing")
            try:
                document = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output result receipt is invalid") from exc
            if not isinstance(document, dict) or document.get("run_id") != self.run_id or document.get("input_digest") != self.journal_required.data.get("input_digest"):
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed output result identity differs")
            if document.get("source_commit") != self.request.source_commit or document.get("artifacts") != self.journal_required.data.get("artifacts"):
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", "published result artifact binding differs")
        jar_path = output / "jar" / "remote-ops-guacamole-extension-0.1.0.jar"
        jar_digest_path = output / "jar" / "JAR.sha256"
        validation_path = output / "jar" / "validation.json"
        if (
            jar_path.is_symlink()
            or not jar_path.is_file()
            or not jar_digest_path.is_file()
            or validation_path.is_symlink()
            or not validation_path.is_file()
        ):
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed production JAR output is incomplete")
        jar_digest = sha256_file(jar_path)
        original_jar = self._jar_receipt()
        if original_jar.get("sha256") != jar_digest or exported.get("jar", {}).get("sha256") != jar_digest:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "production JAR differs from private build/export receipt")
        if jar_digest_path.read_text(encoding="ascii").strip() != f"{jar_digest}  remote-ops-guacamole-extension-0.1.0.jar":
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed production JAR hash differs")
        try:
            validation = json.loads(validation_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed production JAR validation is invalid") from exc
        if not isinstance(validation, dict) or validation.get('release_source_commit' if self.request.reuse_mode!='full' else 'source_commit') != self.request.source_commit or validation.get("sha256") != jar_digest:
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "completed production JAR validation is not bound")
        if validation != exported.get("jar", {}).get("validation"):
            raise NativeBuildError("RESUME_OUTPUT_CHANGED", "JAR validation differs from private export receipt")
        for target in (self.request.api_target, self.request.gateway_target, self.request.frontend_target):
            owned = self._owned_identity("final-tag", target)
            if not owned:
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", f"completed final tag ownership is missing: {target}")
            if self.docker.image_id(target) != owned:
                raise NativeBuildError("RESUME_OUTPUT_CHANGED", f"completed final tag differs: {target}")

    def _jar_receipt(self) -> dict[str, Any]:
        rows = [item for item in self.journal_required.data.get("artifacts", []) if item.get("kind") == "jar"]
        if not rows or not isinstance(rows[-1], dict):
            raise NativeBuildError("RESUME_JAR_INVALID", "production JAR receipt is missing")
        return dict(rows[-1])

    def _jar_source_path(self, row: Mapping[str, Any]) -> Path:
        value = row.get("source_path") or row.get("path")
        path = Path(str(value or ""))
        if self.run_root is None:
            raise NativeBuildError("RESUME_JAR_INVALID", "production JAR receipt path is invalid")
        if not path.is_absolute():
            path = self.run_root / path
        try:
            path.relative_to(self.run_root)
        except ValueError as exc:
            raise NativeBuildError("RESUME_JAR_INVALID", "production JAR receipt escaped the run root") from exc
        return path

    def _verify_staged_jar(self, stage: Path) -> dict[str, Any]:
        jar = stage / "jar" / "remote-ops-guacamole-extension-0.1.0.jar"
        sidecar = stage / "jar" / "JAR.sha256"
        validation = stage / "jar" / "validation.json"
        if jar.is_symlink() or not jar.is_file() or sidecar.is_symlink() or not sidecar.is_file() or not validation.is_file():
            raise NativeBuildError("JAR_OUTPUT_INVALID", "staged production JAR output is incomplete")
        digest = sha256_file(jar)
        if digest != self._jar_receipt().get("sha256"):
            raise NativeBuildError("JAR_OUTPUT_INVALID", "staged JAR differs from private build receipt")
        if sidecar.read_text(encoding="ascii").strip() != f"{digest}  remote-ops-guacamole-extension-0.1.0.jar":
            raise NativeBuildError("JAR_OUTPUT_INVALID", "staged production JAR hash differs")
        try:
            document = json.loads(validation.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NativeBuildError("JAR_OUTPUT_INVALID", "staged production JAR validation is invalid") from exc
        if not isinstance(document, dict) or document.get("sha256") != digest:
            raise NativeBuildError("JAR_OUTPUT_INVALID", "staged production JAR validation is not bound")
        return {"path": "jar/remote-ops-guacamole-extension-0.1.0.jar", "sha256": digest, "validation": document}

    def _stage_jar(self, row: Mapping[str, Any], stage: Path) -> dict[str, Any]:
        if getattr(self,'reuse_session',None) is not None:
            return self.reuse_session.stage_jar(row,stage)
        source = self._jar_source_path(row)
        expected = str(row.get("sha256", ""))
        if not source.is_file() or source.is_symlink() or sha256_file(source) != expected:
            raise NativeBuildError("JAR_OUTPUT_INVALID", "production JAR source no longer matches its receipt")
        destination = stage / "jar" / "remote-ops-guacamole-extension-0.1.0.jar"
        destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        try:
            shutil.copyfile(source, destination)
            destination.chmod(0o644)
            digest = sha256_file(destination)
            if digest != expected:
                raise NativeBuildError("JAR_OUTPUT_INVALID", "copied production JAR hash differs")
            (destination.parent / "JAR.sha256").write_text(
                f"{digest}  remote-ops-guacamole-extension-0.1.0.jar\n", encoding="ascii"
            )
            source_receipt = dict(row)
            relative_source = source.relative_to(self.run_root).as_posix() if self.run_root is not None else source.name
            source_receipt["source_path"] = relative_source
            source_receipt["path"] = "jar/remote-ops-guacamole-extension-0.1.0.jar"
            source_receipt["validation_path"] = "jar/validation.json"
            source_receipt["jar_sha256_path"] = "jar/JAR.sha256"
            validation = {
                "schema_version": 1,
                "source_commit": self.request.source_commit,
                "sha256": digest,
                "source_receipt": source_receipt,
            }
            (destination.parent / "validation.json").write_bytes(canonical_json(validation))
            (destination.parent / "JAR.sha256").chmod(0o644)
            (destination.parent / "validation.json").chmod(0o644)
        except OSError as exc:
            raise NativeBuildError("JAR_OUTPUT_INVALID", "unable to publish production JAR into staging") from exc
        staged = self._verify_staged_jar(stage)
        source_row = dict(row)
        source_row["kind"] = "jar"
        source_row["source_path"] = source.relative_to(self.run_root).as_posix() if self.run_root is not None else source.name
        source_row["path"] = staged["path"]
        source_row["validation_path"] = "jar/validation.json"
        source_row["jar_sha256_path"] = "jar/JAR.sha256"
        source_row["published"] = True
        self.journal_required.data["artifacts"] = [
            source_row if item is row else source_row if item.get("kind") == "jar" and item.get("sha256") == expected else item
            for item in self.journal_required.data.get("artifacts", [])
        ]
        self.journal_required.record_artifact(kind="jar-export", **staged)
        return staged

    def execute(self) -> dict[str, Any]:
        request = self.request
        self.run_id = request.resume_run or _run_id()
        self.run_root = _root_for(request, self.run_id)
        self.stage_output = _stage_for(request, self.run_id)
        _assert_parent(request)
        if request.resume_run is None and self.run_root.exists():
            raise NativeBuildError("RUN_DIRECTORY_COLLISION", "native run directory already exists")
        self.journal = self._prepare_journal(self.run_id, self.run_root)
        journal = self.journal_required
        bind_run = getattr(self.docker, "bind_run", None)
        stage_tags = {
            "api": f"remote-ops/api:native-stage-{self.run_id}",
            "gateway": f"remote-ops/gateway:native-stage-{self.run_id}",
            "frontend": f"remote-ops/frontend:native-stage-{self.run_id}",
        }
        current_phase = "PLAN"
        cleanup_failures: list[str] = []
        try:
            if callable(bind_run):
                bind_run(journal, self.run_root)
            if request.reuse_mode!='full' and request.resume_run is not None:
                unresolved=[name for name,row in journal.data.get('phase_results',{}).items() if row.get('state') in {'RUNNING','UNKNOWN'}]
                if unresolved and unresolved!=['PUBLISH']:
                    raise NativeBuildError('RESUME_UNKNOWN','unresolved external phase is confirm-only')
            current_phase = "SOURCE"
            frozen = self._create_or_load_source()
            api_baseline, gateway_baseline, official = self._preflight()
            if request.patched_guacd_image_id is not None:
                patch_digest = sha256_file(frozen.context / GUACD_PATCH_PATH)
                stock = official.pop(STOCK_GUACD_IMAGE)
                official[request.guacd_target] = inspect_patched_guacd(
                    self.docker, request.guacd_target, request.patched_guacd_image_id,
                    patch_digest, stock,
                )
            if request.legacy_reference is not None or request.legacy_reference_sha256 is not None:
                self.legacy_reference = self._load_reference()
            snapshot = self._input_snapshot(frozen, api_baseline, gateway_baseline, official)
            if request.reuse_mode!='full':
                from .reuse import ReuseSession
                self.reuse_session=ReuseSession(self,frozen,snapshot)
                snapshot['reuse']=self.reuse_session.plan()
                snapshot['reuse_enabled']=request.reuse_mode=='auto'
            digest = digest_json(snapshot)
            if request.resume_run is not None:
                journal.assert_resume_inputs(
                    run_id=self.run_id,
                    source_commit=request.source_commit,
                    input_digest=digest,
                    input_snapshot=snapshot,
                )
            journal.data["validation_profile"] = request.validation_profile
            journal.data["legacy_comparison"] = (
                "NOT_REQUESTED" if request.validation_profile == "native"
                else "PASS" if journal.phase_complete("IMAGES") else "REQUESTED"
            )
            if request.resume_run is not None:
                for evidence in journal.data.get("artifacts", []):
                    if evidence.get("kind") != "validation-view":
                        continue
                    path = Path(evidence.get("path", ""))
                    expected_path = self.run_root_required / "validation" / (str(evidence.get("component")) + "-view.json")
                    if (path != expected_path or path.is_symlink() or not path.is_file()
                        or path.stat().st_nlink != 1 or sha256_file(path) != evidence.get("sha256")):
                        raise NativeBuildError("RESUME_VALIDATION_CHANGED", "private validation evidence changed")
            publish_row = journal.data.get("phase_results", {}).get("PUBLISH", {})
            if (
                request.resume_run is not None
                and isinstance(publish_row, dict)
                and publish_row.get("state") == "UNKNOWN"
                and journal.data.get("publication_state") in {"published", "unknown"}
            ):
                if not request.output_directory.is_dir() or request.output_directory.is_symlink():
                    raise NativeBuildError("RESUME_UNKNOWN", "unknown publication state requires output verification")
                transfer = journal.data.get("publication_transfer", {})
                if transfer.get("source") != str(self.stage_output) or transfer.get("target") != str(request.output_directory):
                    raise NativeBuildError("RESUME_UNKNOWN", "publication transfer receipt is missing")
                verify_owner_marker(request.output_directory, self.run_id, transferred_from=self.stage_output,
                                    directory_identity=(transfer.get("device"), transfer.get("inode")),
                                    marker_sha256=transfer.get("marker_sha256"), allow_removed_after_transfer=True)
                self._verify_published_output(require_result=False)
                sync_directory(request.output_directory)
                sync_directory(request.output_directory.parent)
                self.output_published = True
                self.publication_state = "published"
                cleanup_failures.extend(self._cleanup_owned_stage_tags())
                cleanup_failures.extend(self._cleanup_owned_containers())
                journal.set_cleanup("PENDING" if cleanup_failures else "COMPLETE", failures=cleanup_failures or None)
                if cleanup_failures:
                    raise NativeBuildError("RESUME_UNKNOWN", "publication owned cleanup is not complete")
                journal.resolve_publication(output=str(request.output_directory), evidence={
                    "directory_verified": True, "artifacts_verified": True,
                    "final_tags_verified": True, "owned_cleanup_complete": True,
                })
                (request.output_directory / ".native-build-owner").unlink(missing_ok=True)
                sync_directory(request.output_directory)
                journal.write_result(request.output_directory)
                return dict(journal.data)
            else:
                journal.data["input_digest"] = digest
                journal.data["input_snapshot"] = snapshot
                journal.record_phase("PLAN", "COMPLETE", input_digest=digest, source_commit=request.source_commit)
            if request.resume_run is not None and journal.phase_complete("PUBLISH") and request.output_directory.is_dir():
                self._verify_published_output(require_result=(request.output_directory / "result.json").exists())
                self.output_published = True
                self.publication_state = "published"
                cleanup_failures.extend(
                    cleanup_stage_tags(self.docker, self.stage_results, journal) if self.stage_results else []
                )
                cleanup_failures.extend(self._cleanup_owned_stage_tags())
                cleanup_failures.extend(self._cleanup_owned_containers())
                journal.set_cleanup("PENDING" if cleanup_failures else "COMPLETE", failures=cleanup_failures or None)
                journal.write_result(request.output_directory)
                return dict(journal.data)
            if request.resume_run is not None:
                unresolved = [phase for phase, row in journal.data.get("phase_results", {}).items()
                              if row.get("state") in {"RUNNING", "UNKNOWN"}]
                if unresolved:
                    raise NativeBuildError("RESUME_UNKNOWN", "interrupted phase requires explicit evidence resolution")
                pending_failures = self._cleanup_owned_containers()
                if pending_failures:
                    raise NativeBuildError("RESUME_UNKNOWN", "owned containers must be settled before retry")
            self._check_output_and_tags(stage_tags)
            current_phase = "JAR"
            if journal.phase_complete("JAR"):
                jar_result = self._jar_receipt()
                jar_path = self._jar_source_path(jar_result)
                if not jar_path.is_file() or jar_path.is_symlink() or sha256_file(jar_path) != str(jar_result.get("sha256", "")):
                    raise NativeBuildError("RESUME_JAR_INVALID", "completed JAR hash no longer matches its receipt")
            else:
                attempt_index = 1 + sum(1 for path in (self.run_root_required / "attempts").glob("jar-*") if path.is_dir()) if (self.run_root_required / "attempts").exists() else 1
                jar_context = create_build_attempt(frozen, self.run_root_required, f"jar-{attempt_index}")
                production_root = jar_context / "gateway/guacamole-extension/production"
                journal.record_phase("JAR", "RUNNING", attempt=str(jar_context))
                if self.reuse_session is not None and self.reuse_session.components['guacamole-extension-jar']['action']=='REUSE':
                    jar_result=self.reuse_session.jar()
                    journal.record_artifact(kind='jar',**jar_result)
                else:
                    jar_result = MavenBuilder(self.docker, journal).build(production_root, request.source_commit, self.run_id)
                journal.record_phase("JAR", "COMPLETE", artifact=jar_result, attempt=str(jar_context))
            current_phase = "IMAGES"
            if journal.phase_complete("IMAGES"):
                rows = {item.get("component"): item for item in journal.data.get("artifacts", []) if item.get("kind") == "image"}
                if set(rows) != {"api", "gateway", "frontend"}:
                    raise NativeBuildError("RESUME_IMAGES_INVALID", "completed image phase is missing component receipts")
                self.stage_results = {key: dict(value) for key, value in rows.items()}
                for component, row in self.stage_results.items():
                    stage_tag = str(row.get("stage_tag", stage_tags[component]))
                    if self.docker.image_id(stage_tag) != str(row.get("image_id", "")):
                        raise NativeBuildError("RESUME_IMAGES_INVALID", f"completed {component} image identity changed")
            else:
                journal.record_phase("IMAGES", "RUNNING")
                legacy_reference = self.legacy_reference
                rebase_context = prepare_rebase_context(self.docker, frozen, api_baseline, gateway_baseline, request.source_commit)
                rebased = RebasedImageBuilder(self.docker, journal, request.source_commit, self.run_id, legacy_reference)
                frontend_index = 1 + sum(1 for path in (self.run_root_required / "attempts").glob("frontend-*") if path.is_dir()) if (self.run_root_required / "attempts").exists() else 1
                frontend_context = create_build_attempt(frozen, self.run_root_required, f"frontend-{frontend_index}")
                pending_results = (
                    ("api", lambda: rebased.build_component("api", api_baseline, rebase_context, stage_tags["api"])),
                    ("gateway", lambda: rebased.build_component("gateway", gateway_baseline, rebase_context, stage_tags["gateway"])),
                    ("frontend", lambda: self.reuse_session.frontend(stage_tags['frontend'])
                        if self.reuse_session is not None and self.reuse_session.components['frontend-image']['action']=='REUSE'
                        else FrontendImageBuilder(self.docker, journal, request.source_commit, legacy_reference=legacy_reference).build(frontend_context, stage_tags["frontend"])),
                )
                if request.resume_run is not None:
                    for old in journal.data.get("artifacts", []):
                        if old.get("kind") != "image" or old.get("component") not in stage_tags:
                            continue
                        tag = stage_tags[old["component"]]
                        if old.get("stage_tag") != tag or self._owned_identity("image", tag) != old.get("image_id"):
                            raise NativeBuildError("RESUME_IMAGES_INVALID", "completed component ownership changed")
                        if self.docker.image_id(tag) != old["image_id"]:
                            raise NativeBuildError("RESUME_IMAGES_INVALID", "completed component identity changed")
                        self.stage_results[old["component"]] = dict(old)
                for component, build in pending_results:
                    if component in self.stage_results:
                        continue
                    result = build()
                    result = dict(result)
                    result["tag_suffix"] = request.image_tag
                    result["stage_tag"] = stage_tags[component]
                    result["kind"] = "image"
                    journal.record_artifact(**result)
                    self.stage_results[component] = result
                journal.record_phase("IMAGES", "COMPLETE", components=list(self.stage_results))
                journal.data["legacy_comparison"] = "NOT_REQUESTED" if request.validation_profile == "native" else "PASS"
            current_phase = "EXPORT_VALIDATE"
            if journal.phase_complete("EXPORT_VALIDATE"):
                manifest_rows = [item for item in journal.data.get("artifacts", []) if item.get("kind") == "image-archive"]
                if len(manifest_rows) != 8 or self.stage_output is None:
                    raise NativeBuildError("RESUME_EXPORT_INVALID", "completed export phase is missing eight archive receipts")
                verify_owner_marker(self.stage_output, self.run_id)
                for row in manifest_rows:
                    archive = self.stage_output / str(row.get("archive", ""))
                    if not archive.is_file() or sha256_file(archive) != str(row.get("sha256", "")):
                        raise NativeBuildError("RESUME_EXPORT_INVALID", "completed archive hash no longer matches its receipt")
                manifest = manifest_rows
            else:
                journal.record_phase("EXPORT_VALIDATE", "RUNNING")
                prior = [row for row in journal.data.get("artifacts", []) if row.get("kind") in {"image-archive", "jar-export"}]
                if prior:
                    journal.data.setdefault("superseded_artifacts", []).extend(prior)
                    journal.data["artifacts"] = [row for row in journal.data["artifacts"] if row.get("kind") not in {"image-archive", "jar-export"}]
                    journal.write()
                if self.stage_output.exists():
                    raise NativeBuildError("OUTPUT_STAGE_COLLISION", "native staging output appeared before export")
                self.stage_output.mkdir(mode=0o755, parents=True, exist_ok=False)
                write_owner_marker(self.stage_output, self.run_id)
                manifest = export_archives(
                    self.docker,
                    frozen.context,
                    self.stage_results,
                    official,
                    self.stage_output,
                    request.source_commit,
                    journal,
                    **({'reuse':self.reuse_session} if self.reuse_session is not None else {}),
                )
                jar_export = self._stage_jar(jar_result, self.stage_output)
                if self.reuse_session is not None:
                    self.reuse_session.publish_proof(manifest,jar_export,self.stage_output)
                journal.record_phase(
                    "EXPORT_VALIDATE",
                    "COMPLETE",
                    manifest=manifest,
                    jar=jar_export,
                    output_stage=str(self.stage_output),
                    public_file_hashes={relative: sha256_file(self.stage_output / relative) for relative in (
                        "MANIFEST.json", "MANIFEST.sha256", "ARCHIVES.sha256", "SOURCE-COMMIT.txt",
                        "jar/remote-ops-guacamole-extension-0.1.0.jar", "jar/validation.json", "jar/JAR.sha256",
                    )+ (('ARTIFACT-MANIFEST-V2.json','artifact-revocations.json') if self.reuse_session is not None else ())},
                )
            if journal.phase_complete("EXPORT_VALIDATE"):
                self._verify_staged_jar(self.stage_output_required)
                exported = journal.data["phase_results"]["EXPORT_VALIDATE"]
                hashes = exported.get("public_file_hashes")
                if not isinstance(hashes, dict) or len(hashes) != (9 if self.reuse_session is not None else 7):
                    raise NativeBuildError("RESUME_EXPORT_INVALID", "private export integrity receipt is incomplete")
                for relative, expected in hashes.items():
                    path = self.stage_output_required / relative
                    ensure_no_symlink_path(path, allow_missing_leaf=False)
                    if not path.is_file() or sha256_file(path) != expected:
                        raise NativeBuildError("RESUME_EXPORT_INVALID", "staged export differs from private receipt")
            current_phase = "PUBLISH"
            if journal.phase_complete("PUBLISH"):
                if not request.output_directory.is_dir():
                    raise NativeBuildError("RESUME_PUBLISH_INVALID", "completed publication output is missing")
                self.output_published = True
            else:
                journal.record_phase("PUBLISH", "RUNNING")
                self.final_tags = {
                    f"remote-ops/{component}:{request.image_tag}": (stage_tags[component], str(self.stage_results[component]["image_id"]))
                    for component in ("api", "gateway", "frontend")
                }
                publish_tags(self.docker, self.final_tags, journal)
                self.tags_published = True
                if self.stage_output is None:
                    raise NativeBuildError("OUTPUT_STAGE_MISSING", "native staging output is missing")
                verify_owner_marker(self.stage_output, self.run_id)
                directory_info = self.stage_output.lstat()
                journal.data["publication_transfer"] = {
                    "source": str(self.stage_output), "target": str(request.output_directory),
                    "device": directory_info.st_dev, "inode": directory_info.st_ino,
                    "marker_sha256": sha256_file(self.stage_output / ".native-build-owner"),
                }
                journal.write()
                publication = rename_noreplace(self.stage_output, request.output_directory, owner_run_id=self.run_id)
                if publication is None:
                    publication = PublicationResult("published", self.stage_output, request.output_directory)
                self.publication_state = publication.state
                self.output_published = publication.state == "published"
                journal.data["publication_state"] = publication.state
                journal.data["output_published"] = self.output_published
                if publication.error is not None:
                    journal.record_phase(
                        "PUBLISH",
                        "UNKNOWN",
                        output=str(request.output_directory),
                        primary_failure=serialize_error(publication.error),
                    )
                    raise publication.error
                marker = request.output_directory / ".native-build-owner"
                marker.unlink(missing_ok=False)
                journal.record_phase("PUBLISH", "COMPLETE", output=str(request.output_directory))
            failures = cleanup_stage_tags(self.docker, self.stage_results, journal)
            cleanup_failures.extend(failures)
            cleanup_failures.extend(self._cleanup_owned_containers())
            if cleanup_failures:
                journal.set_cleanup("PENDING", failures=cleanup_failures)
            else:
                journal.set_cleanup("COMPLETE")
            journal.write_result(request.output_directory)
            return dict(journal.data)
        except BaseException as exc:
            try:
                self._record_failure(current_phase, exc)
            except BaseException:
                pass
            cleanup_failures.extend(self._cleanup_owned_containers())
            if self.publication_state == "not_published":
                cleanup_failures.extend(self._rollback_published_tags())
                # Validated component artifacts are retained for a same-input
                # retry. Only unvalidated owned staging objects are discarded.
                cleanup_failures.extend(self._cleanup_owned_stage_tags(preserve_verified_artifacts=True))
                if not journal.phase_complete("EXPORT_VALIDATE"):
                    cleanup_failures.extend(self._remove_owned_stage_output())
            else:
                cleanup_failures.extend(cleanup_stage_tags(self.docker, self.stage_results, journal) if self.stage_results else [])
                cleanup_failures.extend(self._cleanup_owned_stage_tags())
                if self.publication_state == "published" and not cleanup_failures:
                    cleanup_failures.append("PUBLISHED_OUTPUT_POSTCHECK_FAILED")
            if cleanup_failures:
                try:
                    journal.set_cleanup("PENDING", failures=cleanup_failures)
                    if self.output_published and request.output_directory.is_dir():
                        journal.write_result(request.output_directory)
                except BaseException:
                    pass
            raise
