from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

from .contracts import (
    OFFICIAL_IMAGES,
    BuildRequest,
    NativeBuildError,
    digest_json,
    serialize_error,
    sha256_file,
)
from .docker import DockerAdapter
from .images import (
    Baseline,
    FrontendImageBuilder,
    RebasedImageBuilder,
    assert_tag_absent,
    cleanup_stage_tags,
    export_archives,
    inspect_official_images,
    prepare_rebase_context,
    publish_tags,
    resolve_baseline,
)
from .jar import MavenBuilder
from .receipt import PHASES, ReceiptJournal
from .source import FrozenSource, freeze_source
from .transaction import ensure_no_symlink_path, rename_noreplace, verify_owner_marker, write_owner_marker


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

    @property
    def journal_required(self) -> ReceiptJournal:
        if self.journal is None:
            raise RuntimeError("journal is not initialized")
        return self.journal

    def plan(self) -> dict[str, Any]:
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
            "official_images": list(OFFICIAL_IMAGES),
            "no_pull": True,
            "reuse_enabled": False,
            "output_atomic_primitive": "renameat2(RENAME_NOREPLACE)",
            "lock": "/run/lock/remote-ops-native-candidate.lock",
            "phases": list(PHASES),
        }
        if checks["docker_cli"] and sys.platform.startswith("linux"):
            try:
                checks["official_images"] = inspect_official_images(self.docker)
                checks["baselines"] = {
                    "api": asdict(resolve_baseline(self.docker, self.request.api_baseline_image, self.request.api_target, self.request.repository)),
                    "gateway": asdict(resolve_baseline(self.docker, self.request.gateway_baseline_image, self.request.gateway_target, self.request.repository)),
                }
            except NativeBuildError as exc:
                checks["missing_or_invalid"] = serialize_error(exc)
        else:
            checks["missing_or_invalid"] = {"code": "NATIVE_LINUX_REQUIRED", "message": "Linux daemon checks were not run"}
        return {"schema_version": 1, "status": "PLAN", "checks": checks}

    def _prepare_journal(self, run_id: str, run_root: Path) -> ReceiptJournal:
        journal_path = run_root / "journal.json"
        if self.request.resume_run is not None:
            journal = ReceiptJournal.load(journal_path)
            if journal.run_id != run_id:
                raise NativeBuildError("RESUME_RUN_MISMATCH", "resume journal path does not match the requested run")
            return journal
        run_root.mkdir(mode=0o700, parents=False, exist_ok=False)
        journal = ReceiptJournal(
            journal_path,
            run_id=run_id,
            source_commit=self.request.source_commit,
            input_snapshot={},
        )
        journal.write()
        return journal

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
        return api, gateway, official

    def _input_snapshot(
        self,
        frozen: FrozenSource,
        api: Baseline,
        gateway: Baseline,
        official: Mapping[str, Mapping[str, str]],
    ) -> dict[str, Any]:
        return {
            "source_commit": self.request.source_commit,
            "source_digest": frozen.source_digest,
            "image_tag": self.request.image_tag,
            "output_directory": str(self.request.output_directory),
            "api_baseline": asdict(api),
            "gateway_baseline": asdict(gateway),
            "official_images": {key: dict(value) for key, value in official.items()},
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
            "toolchain": self._toolchain_snapshot(),
        }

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
            if root.is_dir() and context.is_dir() and archive.is_file() and source_digest:
                return FrozenSource(root=root, context=context, archive=archive, source_commit=self.request.source_commit, source_digest=source_digest)
            raise NativeBuildError("RESUME_SOURCE_INVALID", "completed source phase is no longer available")
        frozen = freeze_source(self.request.repository, self.request.source_commit, self.run_root_required)
        journal.record_phase(
            "SOURCE",
            "COMPLETE",
            source={"root": str(frozen.root), "context": str(frozen.context), "archive": str(frozen.archive), "source_digest": frozen.source_digest},
        )
        return frozen

    @property
    def run_root_required(self) -> Path:
        if self.run_root is None:
            raise RuntimeError("run root is not initialized")
        return self.run_root

    def _owned_identity(self, kind: str, identity: str) -> str | None:
        for entry in self.journal_required.data.get("owned_objects", []):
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
        unknown = serialized["code"] in {
            "COMMAND_TIMEOUT",
            "CONTAINER_WAIT_INVALID",
            "OUTPUT_PUBLICATION_UNKNOWN",
            "OUTPUT_ATOMIC_RENAME_FAILED",
        }
        journal.record_phase(phase, "UNKNOWN" if unknown else "FAILED", primary_failure=serialized)

    def _rollback_published_tags(self) -> list[str]:
        failures: list[str] = []
        if not self.tags_published:
            return failures
        for target, (_source, expected_id) in self.final_tags.items():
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

    def _cleanup_owned_stage_tags(self) -> list[str]:
        failures: list[str] = []
        for entry in self.journal_required.data.get("owned_objects", []):
            if not isinstance(entry, dict) or entry.get("kind") != "image":
                continue
            tag = str(entry.get("identity", ""))
            expected = str(entry.get("image_id", ""))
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
        stage_tags = {
            "api": f"remote-ops/api:native-stage-{self.run_id}",
            "gateway": f"remote-ops/gateway:native-stage-{self.run_id}",
            "frontend": f"remote-ops/frontend:native-stage-{self.run_id}",
        }
        current_phase = "PLAN"
        cleanup_failures: list[str] = []
        try:
            current_phase = "SOURCE"
            frozen = self._create_or_load_source()
            api_baseline, gateway_baseline, official = self._preflight()
            snapshot = self._input_snapshot(frozen, api_baseline, gateway_baseline, official)
            digest = digest_json(snapshot)
            if request.resume_run is not None:
                journal.assert_resume_inputs(
                    run_id=self.run_id,
                    source_commit=request.source_commit,
                    input_digest=digest,
                    input_snapshot=snapshot,
                )
            else:
                journal.data["input_digest"] = digest
                journal.data["input_snapshot"] = snapshot
                journal.record_phase("PLAN", "COMPLETE", input_digest=digest, source_commit=request.source_commit)
            if request.resume_run is not None and journal.phase_complete("PUBLISH") and request.output_directory.is_dir():
                journal.write_result(request.output_directory)
                return dict(journal.data)
            self._check_output_and_tags(stage_tags)
            if journal.phase_complete("PLAN") and request.resume_run is not None:
                pass
            current_phase = "JAR"
            production_root = frozen.context / "gateway/guacamole-extension/production"
            if journal.phase_complete("JAR"):
                jar_rows = [item for item in journal.data.get("artifacts", []) if item.get("kind") == "jar"]
                if not jar_rows or not Path(str(jar_rows[-1].get("path", ""))).is_file():
                    raise NativeBuildError("RESUME_JAR_INVALID", "completed JAR phase is no longer available")
                jar_path = Path(str(jar_rows[-1]["path"]))
                if sha256_file(jar_path) != str(jar_rows[-1].get("sha256", "")):
                    raise NativeBuildError("RESUME_JAR_INVALID", "completed JAR hash no longer matches its receipt")
            else:
                journal.record_phase("JAR", "RUNNING")
                jar_result = MavenBuilder(self.docker, journal).build(production_root, request.source_commit, self.run_id)
                journal.record_phase("JAR", "COMPLETE", artifact=jar_result)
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
                rebase_context = prepare_rebase_context(self.docker, frozen, api_baseline, gateway_baseline, request.source_commit)
                rebased = RebasedImageBuilder(self.docker, journal, request.source_commit, self.run_id)
                pending_results = (
                    ("api", lambda: rebased.build_component("api", api_baseline, rebase_context, stage_tags["api"])),
                    ("gateway", lambda: rebased.build_component("gateway", gateway_baseline, rebase_context, stage_tags["gateway"])),
                    ("frontend", lambda: FrontendImageBuilder(self.docker, journal, request.source_commit).build(frozen.context, stage_tags["frontend"])),
                )
                for component, build in pending_results:
                    result = build()
                    result = dict(result)
                    result["tag_suffix"] = request.image_tag
                    result["stage_tag"] = stage_tags[component]
                    result["kind"] = "image"
                    journal.record_artifact(**result)
                    self.stage_results[component] = result
                journal.record_phase("IMAGES", "COMPLETE", components=list(self.stage_results))
            current_phase = "EXPORT_VALIDATE"
            if journal.phase_complete("EXPORT_VALIDATE"):
                manifest_rows = [item for item in journal.data.get("artifacts", []) if item.get("kind") == "image-archive"]
                if len(manifest_rows) != 8 or self.stage_output is None:
                    raise NativeBuildError("RESUME_EXPORT_INVALID", "completed export phase is missing eight archive receipts")
                for row in manifest_rows:
                    archive = self.stage_output / str(row.get("archive", ""))
                    if not archive.is_file() or sha256_file(archive) != str(row.get("sha256", "")):
                        raise NativeBuildError("RESUME_EXPORT_INVALID", "completed archive hash no longer matches its receipt")
                manifest = manifest_rows
            else:
                journal.record_phase("EXPORT_VALIDATE", "RUNNING")
                if self.stage_output.exists():
                    raise NativeBuildError("OUTPUT_STAGE_COLLISION", "native staging output appeared before export")
                self.stage_output.mkdir(mode=0o755, parents=True, exist_ok=False)
                write_owner_marker(self.stage_output, self.run_id)
                manifest = export_archives(
                    self.docker,
                    request.repository,
                    self.stage_results,
                    official,
                    self.stage_output,
                    request.source_commit,
                    journal,
                )
                journal.record_phase("EXPORT_VALIDATE", "COMPLETE", manifest=manifest, output_stage=str(self.stage_output))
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
                self.tags_published = True
                publish_tags(self.docker, self.final_tags, journal)
                if self.stage_output is None:
                    raise NativeBuildError("OUTPUT_STAGE_MISSING", "native staging output is missing")
                verify_owner_marker(self.stage_output, self.run_id)
                rename_noreplace(self.stage_output, request.output_directory, owner_run_id=self.run_id)
                self.output_published = True
                journal.data["output_published"] = True
                marker = request.output_directory / ".native-build-owner"
                marker.unlink(missing_ok=False)
                journal.record_phase("PUBLISH", "COMPLETE", output=str(request.output_directory))
            failures = cleanup_stage_tags(self.docker, self.stage_results, journal)
            cleanup_failures.extend(failures)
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
            if not self.output_published:
                cleanup_failures.extend(self._rollback_published_tags())
                cleanup_failures.extend(cleanup_stage_tags(self.docker, self.stage_results, journal) if self.stage_results else [])
                cleanup_failures.extend(self._cleanup_owned_stage_tags())
                cleanup_failures.extend(self._remove_owned_stage_output())
            else:
                cleanup_failures.extend(cleanup_stage_tags(self.docker, self.stage_results, journal) if self.stage_results else [])
                cleanup_failures.extend(self._cleanup_owned_stage_tags())
                if not cleanup_failures:
                    cleanup_failures.append("PUBLISHED_OUTPUT_POSTCHECK_FAILED")
            if cleanup_failures:
                try:
                    journal.set_cleanup("PENDING", failures=cleanup_failures)
                    if self.output_published:
                        journal.write_result(request.output_directory)
                except BaseException:
                    pass
            raise
