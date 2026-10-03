from __future__ import annotations

import re
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .contracts import (
    MAVEN_CACHE_VOLUME,
    MAVEN_DIGEST_REFERENCE,
    MAVEN_OFFLINE_IMAGE_ID,
    MAVEN_OFFLINE_REFERENCE,
    NativeBuildError,
    require_full_image_id,
    serialize_error,
    sha256_file,
)
from .docker import DockerAdapter, assert_linux_amd64
from .receipt import ReceiptJournal


MINIMUM_SUREFIRE_TESTS = 125
REQUIRED_CLASSES = (
    "org/apache/guacamole/remoteops/ProductionAuthenticationProvider.class",
    "org/apache/guacamole/remoteops/ProductionTunnelEventListener.class",
    "org/apache/guacamole/remoteops/LeaseTransferStatusMonitor.class",
    "org/apache/guacamole/remoteops/LeaseTransferRegistry.class",
    "org/apache/guacamole/remoteops/LeaseTransferPathResolver.class",
    "org/apache/guacamole/remoteops/LeaseTransferProtocol.class",
    "org/apache/guacamole/remoteops/LeaseTransferInterpreter.class",
)
FORBIDDEN_ENTRY_PATTERNS = (
    re.compile(r"^org/apache/guacamole/remoteops/poc/"),
    re.compile(r"Fe01204AuditStartFault", re.IGNORECASE),
    re.compile(r"Companion", re.IGNORECASE),
    re.compile(r"SyntheticLease", re.IGNORECASE),
    re.compile(r"GenerationMarker", re.IGNORECASE),
    re.compile(r"guac-manifest-fe012-04-poc\.json", re.IGNORECASE),
    re.compile(r"remoteops-fe012-04-poc", re.IGNORECASE),
)


def _fail(message: str) -> None:
    raise NativeBuildError("PRODUCTION_JAR_INVALID", message, phase="JAR")


def validate_production_jar(jar_path: Path, source_commit: str, production_root: Path) -> dict[str, Any]:
    try:
        resolved_jar = jar_path.resolve(strict=True)
        resolved_root = production_root.resolve(strict=True)
        target_root = (resolved_root / "target").resolve(strict=True)
    except OSError as exc:
        _fail("JAR or production target is missing")
        raise AssertionError from exc
    try:
        resolved_jar.relative_to(target_root)
    except ValueError:
        _fail("JAR must be produced below the current production target directory")
    if resolved_jar.is_symlink() or not resolved_jar.is_file():
        _fail("JAR is not a regular file")
    try:
        with zipfile.ZipFile(resolved_jar, "r") as archive:
            names = archive.namelist()
            manifest_names = [name for name in names if name.lower() == "meta-inf/manifest.mf"]
            if len(manifest_names) != 1:
                _fail("JAR must contain exactly one META-INF/MANIFEST.MF")
            try:
                manifest = archive.read(manifest_names[0]).decode("utf-8")
            except UnicodeDecodeError:
                _fail("Manifest is not strict UTF-8")
            matches = re.findall(
                r"(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$", manifest
            )
            if len(matches) != 1 or matches[0] != source_commit:
                _fail("Manifest RemoteOps-Source-Commit does not match frozen HEAD")
            guac_names = [name for name in names if name.lower() == "guac-manifest.json"]
            if len(guac_names) != 1:
                _fail("production guac-manifest.json is missing or duplicated")
            try:
                guac_manifest = archive.read(guac_names[0]).decode("utf-8")
            except UnicodeDecodeError:
                _fail("production guac-manifest.json is not strict UTF-8")
            for required in (
                "org.apache.guacamole.remoteops.ProductionAuthenticationProvider",
                "org.apache.guacamole.remoteops.ProductionTunnelEventListener",
            ):
                if required not in guac_manifest:
                    _fail(f"production manifest is missing {required}")
            if re.search(r"remoteops\.poc|fe012-04-poc|synthetic|companion", guac_manifest, re.IGNORECASE):
                _fail("production manifest contains POC-only content")
            for required_class in REQUIRED_CLASSES:
                if names.count(required_class) != 1:
                    _fail(f"required production class is missing: {required_class}")
            for name in names:
                if any(pattern.search(name) for pattern in FORBIDDEN_ENTRY_PATTERNS):
                    _fail(f"POC-only entry is present: {name}")
    except zipfile.BadZipFile:
        _fail("JAR is not a readable ZIP archive")

    report_root = target_root / "surefire-reports"
    reports = sorted(path for path in report_root.glob("*.xml") if path.is_file() and not path.is_symlink())
    if not reports:
        _fail("Surefire reports are missing from the current clean build")
    test_count = failure_count = error_count = skipped_count = 0
    for report in reports:
        try:
            suite = ET.parse(report).getroot()
            if suite.tag.rsplit("}", 1)[-1] != "testsuite":
                continue
            test_count += int(suite.attrib.get("tests", "0"))
            failure_count += int(suite.attrib.get("failures", "0"))
            error_count += int(suite.attrib.get("errors", "0"))
            skipped_count += int(suite.attrib.get("skipped", "0"))
        except (OSError, ET.ParseError, ValueError):
            _fail(f"Surefire report is malformed: {report.name}")
    if test_count < MINIMUM_SUREFIRE_TESTS or failure_count != 0 or error_count != 0:
        _fail(
            f"Surefire gate failed: tests={test_count} minimum={MINIMUM_SUREFIRE_TESTS} "
            f"failures={failure_count} errors={error_count}"
        )
    return {
        "path": str(resolved_jar),
        "sha256": sha256_file(resolved_jar),
        "surefire_tests": test_count,
        "surefire_skipped": skipped_count,
        "reports": len(reports),
    }


class MavenBuilder:
    def __init__(self, docker: DockerAdapter, journal: ReceiptJournal) -> None:
        self.docker = docker
        self.journal = journal

    def resolve_image(self) -> tuple[str, str]:
        if self.docker.image_present(MAVEN_DIGEST_REFERENCE):
            inspect = self.docker.image_inspect(MAVEN_DIGEST_REFERENCE)
            image_id = require_full_image_id(str(inspect.get("Id", "")))
            digests = inspect.get("RepoDigests") or []
            if MAVEN_DIGEST_REFERENCE not in digests:
                raise NativeBuildError("MAVEN_IMAGE_DIGEST_INVALID", "fixed Maven digest reference is not present")
            assert_linux_amd64(inspect)
            return MAVEN_DIGEST_REFERENCE, image_id
        if not self.docker.image_present(MAVEN_OFFLINE_REFERENCE):
            raise NativeBuildError("MAVEN_IMAGE_UNAVAILABLE", "fixed offline Maven image is not present locally")
        inspect = self.docker.image_inspect(MAVEN_OFFLINE_REFERENCE)
        image_id = require_full_image_id(str(inspect.get("Id", "")))
        if image_id != MAVEN_OFFLINE_IMAGE_ID:
            raise NativeBuildError("MAVEN_IMAGE_ID_INVALID", "offline Maven image ID differs from the approved identity")
        assert_linux_amd64(inspect)
        return MAVEN_OFFLINE_REFERENCE, image_id

    def build(self, production_root: Path, source_commit: str, run_id: str) -> dict[str, Any]:
        image, image_id = self.resolve_image()
        if not self.docker.volume_present(MAVEN_CACHE_VOLUME):
            self.docker.volume_create(MAVEN_CACHE_VOLUME)
        name = f"remote-ops-native-jar-{run_id}"
        arguments = (
            "--platform",
            "linux/amd64",
            "--network",
            "none",
            "--name",
            name,
            "--mount",
            f"type=bind,source={production_root.as_posix()},target=/workspace",
            "--mount",
            f"type=volume,source={MAVEN_CACHE_VOLUME},target=/root/.m2",
            "--workdir",
            "/workspace",
            image,
            "mvn",
            "-o",
            "-B",
            "-q",
            f"-Dremoteops.sourceCommit={source_commit}",
            "-Djar.forceCreation=true",
            "clean",
            "test",
            "package",
        )
        run_owned = getattr(self.docker, "run_owned", None)
        if callable(run_owned):
            result = run_owned(arguments, purpose="MAVEN_JAR", timeout=1800)
            if result.returncode != 0:
                raise NativeBuildError("JAR_BUILD_FAILED", "Maven production build failed", phase="JAR")
        else:
            container_id = self.docker.container_create(arguments)
            self.journal.record_owned("container", container_id, name=name, phase="JAR")
            unknown = False
            try:
                self.docker.container_start(container_id)
                exit_code = self.docker.container_wait(container_id)
                inspect = self.docker.container_inspect(container_id)
                self.journal.record_owned(
                    "container-result",
                    container_id,
                    exit_code=exit_code,
                    status=(inspect.get("State") or {}).get("Status") if isinstance(inspect.get("State"), dict) else None,
                )
                if exit_code != 0:
                    raise NativeBuildError("JAR_BUILD_FAILED", "Maven production build failed", phase="JAR")
            except NativeBuildError as exc:
                unknown = exc.code in {"COMMAND_TIMEOUT", "CONTAINER_WAIT_INVALID", "DOCKER_JSON_INVALID"}
                if unknown:
                    self.journal.record_phase("JAR", "UNKNOWN", primary_failure=serialize_error(exc))
                raise
            finally:
                if not unknown:
                    cleanup = self.docker.container_remove(container_id, force=True, check=False)
                    if cleanup.returncode != 0:
                        raise NativeBuildError("JAR_CONTAINER_CLEANUP_FAILED", "Maven container cleanup failed", phase="JAR")
        jar_path = production_root / "target" / "remote-ops-guacamole-extension-0.1.0.jar"
        result = validate_production_jar(jar_path, source_commit, production_root)
        validation_path = jar_path.parent / "validation.json"
        validation_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        validation_path.chmod(0o644)
        sha_path = jar_path.parent / "JAR.sha256"
        sha_path.write_text(f"{result['sha256']}  {jar_path.name}\n", encoding="ascii")
        sha_path.chmod(0o644)
        result.update({"validation_path": str(validation_path), "jar_sha256_path": str(sha_path)})
        result.update({"image": image, "image_id": image_id})
        self.journal.record_artifact(kind="jar", **result)
        return result
