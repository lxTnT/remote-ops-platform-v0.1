from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
from pathlib import Path


REPO = Path(__file__).parents[2]
VALIDATOR = REPO / "deploy" / "p2-003" / "scripts" / "validate-image-provenance.sh"
REWRITER = REPO / "tools" / "rewrite-docker-archive-tag.py"
GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")


def run_command(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        list(arguments),
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        detail = docker_oom_detail(result)
        if detail:
            print(f"BLOCKED Docker command resource failure: {detail}")
            raise AssertionError(f"BLOCKED Docker command resource failure: {detail}")
        raise AssertionError(
            f"command failed ({result.returncode}): {' '.join(arguments)}"
        )
    return result


def docker_inspect(image: str) -> dict[str, object]:
    result = run_command("docker", "image", "inspect", "-f", "{{json .}}", image)
    return json.loads(result.stdout)


def write_json(path: Path, document: object) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def mutate_archive(source: Path, destination: Path, member_name: str, transform) -> None:
    with tarfile.open(source, "r:") as source_tar, tarfile.open(destination, "w:") as destination_tar:
        for member in source_tar:
            payload = source_tar.extractfile(member) if member.isfile() else None
            if member.name == member_name:
                if payload is None:
                    raise AssertionError(f"cannot mutate non-file archive member: {member_name}")
                document = json.loads(payload.read().decode("utf-8"))
                document = transform(document)
                encoded = json.dumps(document, separators=(",", ":")).encode("utf-8")
                member.size = len(encoded)
                payload = io.BytesIO(encoded)
            destination_tar.addfile(member, payload)


def mutate_oci_graph(
    source: Path,
    destination: Path,
    *,
    nested_transform=None,
    image_manifest_transform=None,
) -> None:
    """Mutate an OCI index/image manifest while rebuilding its digest links."""
    records: list[tuple[tarfile.TarInfo, bytes | None]] = []
    with tarfile.open(source, "r:") as source_tar:
        for member in source_tar:
            payload = source_tar.extractfile(member).read() if member.isfile() else None
            records.append((member, payload))

    payloads = {member.name: payload for member, payload in records}
    root = json.loads(payloads["index.json"].decode("utf-8"))
    root_descriptor = root["manifests"][0]
    nested_name = f"blobs/sha256/{root_descriptor['digest'][7:]}"
    nested_or_manifest = json.loads(payloads[nested_name].decode("utf-8"))
    if "manifests" not in nested_or_manifest:
        # Docker commit commonly saves a direct image manifest under the root
        # descriptor instead of the nested OCI index emitted by the offline
        # builder. Normalize that disposable fixture into the same graph shape
        # before applying the negative mutations below.
        image_name = nested_name
        image_manifest = nested_or_manifest
        image_descriptor = {
            **root_descriptor,
            "platform": {"architecture": "amd64", "os": "linux"},
        }
        nested = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [image_descriptor],
        }
        initial_nested_payload = json.dumps(nested, separators=(",", ":")).encode("utf-8")
        initial_nested_digest = "sha256:" + hashlib.sha256(initial_nested_payload).hexdigest()
        nested_name = f"blobs/sha256/{initial_nested_digest[7:]}"
        if nested_name in payloads:
            raise AssertionError(f"synthetic OCI index collides with archive member: {nested_name}")
        image_member = next(member for member, _ in records if member.name == image_name)
        synthetic_nested_member = copy.copy(image_member)
        synthetic_nested_member.name = nested_name
        synthetic_nested_member.size = len(initial_nested_payload)
        records.append((synthetic_nested_member, initial_nested_payload))
        payloads[nested_name] = initial_nested_payload
        root_descriptor = {
            **root_descriptor,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "digest": initial_nested_digest,
            "size": len(initial_nested_payload),
        }
        root["manifests"][0] = root_descriptor
    else:
        nested = nested_or_manifest
        image_index = next(
            index
            for index, descriptor in enumerate(nested["manifests"])
            if descriptor.get("platform", {}).get("architecture") == "amd64"
            and descriptor.get("platform", {}).get("os") == "linux"
        )
        image_descriptor = nested["manifests"][image_index]
        image_name = f"blobs/sha256/{image_descriptor['digest'][7:]}"
        image_manifest = json.loads(payloads[image_name].decode("utf-8"))

    image_index = next(
        index
        for index, descriptor in enumerate(nested["manifests"])
        if descriptor.get("platform", {}).get("architecture") == "amd64"
        and descriptor.get("platform", {}).get("os") == "linux"
    )
    image_descriptor = nested["manifests"][image_index]

    if image_manifest_transform is not None:
        image_manifest = image_manifest_transform(image_manifest)
        image_payload = json.dumps(image_manifest, separators=(",", ":")).encode("utf-8")
        image_digest = "sha256:" + hashlib.sha256(image_payload).hexdigest()
        image_name_rewritten = f"blobs/sha256/{image_digest[7:]}"
        image_member = next(member for member, _ in records if member.name == image_name)
        records = [record for record in records if record[0].name != image_name]
        rewritten_member = copy.copy(image_member)
        rewritten_member.name = image_name_rewritten
        rewritten_member.size = len(image_payload)
        records.append((rewritten_member, image_payload))
        payloads.pop(image_name)
        payloads[image_name_rewritten] = image_payload
        nested["manifests"][image_index] = {
            **image_descriptor,
            "digest": image_digest,
            "size": len(image_payload),
        }

    if nested_transform is not None:
        nested = nested_transform(nested)
    nested_payload = json.dumps(nested, separators=(",", ":")).encode("utf-8")
    nested_digest = "sha256:" + hashlib.sha256(nested_payload).hexdigest()
    nested_name_rewritten = f"blobs/sha256/{nested_digest[7:]}"
    nested_member = next(member for member, _ in records if member.name == nested_name)
    records = [record for record in records if record[0].name != nested_name]
    rewritten_nested_member = copy.copy(nested_member)
    rewritten_nested_member.name = nested_name_rewritten
    rewritten_nested_member.size = len(nested_payload)
    records.append((rewritten_nested_member, nested_payload))
    payloads.pop(nested_name)
    payloads[nested_name_rewritten] = nested_payload
    root["manifests"][0] = {
        **root_descriptor,
        "digest": nested_digest,
        "size": len(nested_payload),
    }
    payloads["index.json"] = json.dumps(root, separators=(",", ":")).encode("utf-8")

    with tarfile.open(destination, "w:") as destination_tar:
        for member, original_payload in records:
            payload = payloads[member.name]
            member_to_write = copy.copy(member)
            if payload is not None:
                member_to_write.size = len(payload)
            destination_tar.addfile(
                member_to_write, io.BytesIO(payload) if payload is not None else None
            )


def replace_archive_member(source: Path, destination: Path, member_name: str, payload: bytes) -> None:
    with tarfile.open(source, "r:") as source_tar, tarfile.open(destination, "w:") as destination_tar:
        for member in source_tar:
            member_payload = source_tar.extractfile(member) if member.isfile() else None
            if member.name == member_name:
                member.size = len(payload)
                member_payload = io.BytesIO(payload)
            destination_tar.addfile(member, member_payload)


def archive_root_digest(archive: Path) -> str:
    with tarfile.open(archive, "r:") as source_tar:
        index = json.loads(source_tar.extractfile("index.json").read().decode("utf-8"))
    return str(index["manifests"][0]["digest"])


def docker_oom_detail(result: subprocess.CompletedProcess[str]) -> str:
    output = result.stdout + result.stderr
    for line in output.replace("\r", "").splitlines():
        lowered = line.lower()
        if any(
            marker in lowered
            for marker in (
                "out of memory",
                "pagealloc",
                "cannot allocate memory",
                "paging file is too small",
                "resource temporarily unavailable",
                "no space left on device",
            )
        ):
            return line.strip()[:240]
    return ""


class LoadedImageProvenanceTests(unittest.TestCase):
    """Exercise loaded-mode against real Docker 29 archives and native loads.

    F16-07 covers the default eight-image FE-012 packaging contract. Set
    ``REMOTE_OPS_TEST_INCLUDE_FRONTEND=0`` only when exercising the historical
    six-image compatibility path, and set ``REMOTE_OPS_TEST_NATIVE_LOAD_OFFICIAL=1``
    to attempt a clean native load for every official archive. That opt-in path
    removes each target tag only after preserving its source under a disposable
    alias, then requires the loaded target tag and immutable ID to match. A
    Docker OOM or cleanup/replacement anomaly is reported as BLOCKED, never as
    a passing regression.
    """

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("docker") is None:
            print("BLOCKED Docker CLI is unavailable")
            raise RuntimeError("BLOCKED Docker CLI is unavailable")
        if not GIT_BASH.is_file():
            print("BLOCKED Git Bash is required for the Ubuntu validator")
            raise RuntimeError("BLOCKED Git Bash is required for the Ubuntu validator")
        cls.temp = tempfile.TemporaryDirectory(prefix="remote-ops-loaded-provenance-")
        cls.root = Path(cls.temp.name)
        cls.owned_tags: list[tuple[str, str]] = []
        cls.official_owned_tags: list[tuple[str, str]] = []
        cls.official_restore_tags: list[tuple[str, str, str]] = []
        cls.owned_image_ids: list[str] = []

    @staticmethod
    def _remove_owned_tag(tag: str, expected_id: str, label: str) -> bool:
        """Remove a disposable tag only after two exact immutable-ID checks."""
        expected = expected_id.lower()

        def inspect() -> subprocess.CompletedProcess[str]:
            return run_command(
                "docker",
                "image",
                "inspect",
                "-f",
                "{{.Id}}",
                tag,
                check=False,
            )

        first = inspect()
        first_output = (first.stdout + first.stderr).lower()
        if first.returncode != 0:
            detail = "missing" if "no such image" in first_output or "no such object" in first_output else "inspect"
            print(f"BLOCKED owned tag cleanup {label}: {detail}")
            return False
        if first.stdout.strip().lower() != expected:
            print(f"BLOCKED owned tag cleanup {label}: external-replacement")
            return False

        # Docker has no compare-and-swap for tags. Re-inspect immediately
        # before removal so a concurrent replacement is never deleted.
        second = inspect()
        second_output = (second.stdout + second.stderr).lower()
        if second.returncode != 0:
            detail = "missing" if "no such image" in second_output or "no such object" in second_output else "confirm-inspect"
            print(f"BLOCKED owned tag cleanup {label}: {detail}")
            return False
        if second.stdout.strip().lower() != expected:
            print(f"BLOCKED owned tag cleanup {label}: external-replacement")
            return False

        removed = run_command("docker", "image", "rm", tag, check=False)
        if removed.returncode != 0:
            print(f"BLOCKED owned tag cleanup {label}: rm")
            return False
        after = inspect()
        after_output = (after.stdout + after.stderr).lower()
        if after.returncode == 0:
            print(f"BLOCKED owned tag cleanup {label}: not-removed")
            return False
        if "no such image" not in after_output and "no such object" not in after_output:
            print(f"BLOCKED owned tag cleanup {label}: verify-absent")
            return False
        return True

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_failures = []
        # Restore every official target tag from its disposable alias before
        # removing the alias. The test may fail after removing the target tag
        # but before docker load completes, so restoration is attempted for
        # every registered target, not only for completed loads.
        for target, source_alias, expected_id in reversed(
            getattr(cls, "official_restore_tags", [])
        ):
            alias_inspect = run_command(
                "docker",
                "image",
                "inspect",
                "-f",
                "{{.Id}}",
                source_alias,
                check=False,
            )
            alias_output = (alias_inspect.stdout + alias_inspect.stderr).lower()
            if alias_inspect.returncode != 0:
                if "no such image" not in alias_output and "no such object" not in alias_output:
                    cleanup_failures.append(f"{source_alias}:inspect")
                else:
                    cleanup_failures.append(f"{target}:restore-source-missing")
                continue
            if alias_inspect.stdout.strip().lower() != expected_id.lower():
                cleanup_failures.append(f"{source_alias}:external-replacement")
                continue
            alias_confirm = run_command(
                "docker",
                "image",
                "inspect",
                "-f",
                "{{.Id}}",
                source_alias,
                check=False,
            )
            alias_confirm_output = (
                alias_confirm.stdout + alias_confirm.stderr
            ).lower()
            if alias_confirm.returncode != 0:
                if "no such image" in alias_confirm_output or "no such object" in alias_confirm_output:
                    cleanup_failures.append(f"{source_alias}:restore-source-missing")
                else:
                    cleanup_failures.append(f"{source_alias}:confirm-inspect")
                continue
            if alias_confirm.stdout.strip().lower() != expected_id.lower():
                cleanup_failures.append(f"{source_alias}:external-replacement")
                continue

            target_inspect = run_command(
                "docker",
                "image",
                "inspect",
                "-f",
                "{{.Id}}",
                target,
                check=False,
            )
            target_output = (target_inspect.stdout + target_inspect.stderr).lower()
            target_present = target_inspect.returncode == 0
            if not target_present and "no such image" not in target_output and "no such object" not in target_output:
                cleanup_failures.append(f"{target}:inspect")
                continue
            if target_present:
                target_id = target_inspect.stdout.strip().lower()
                if target_id != expected_id.lower():
                    # Never remove or overwrite a tag that another process has
                    # replaced while the test was running.
                    cleanup_failures.append(f"{target}:external-replacement")
                    continue
                target_confirm = run_command(
                    "docker",
                    "image",
                    "inspect",
                    "-f",
                    "{{.Id}}",
                    target,
                    check=False,
                )
                target_confirm_output = (
                    target_confirm.stdout + target_confirm.stderr
                ).lower()
                if target_confirm.returncode != 0:
                    if "no such image" in target_confirm_output or "no such object" in target_confirm_output:
                        target_present = False
                    else:
                        cleanup_failures.append(f"{target}:confirm-inspect")
                        continue
                elif target_confirm.stdout.strip().lower() != expected_id.lower():
                    cleanup_failures.append(f"{target}:external-replacement")
                    continue
                if target_present:
                    removed = run_command("docker", "image", "rm", target, check=False)
                    if removed.returncode != 0:
                        cleanup_failures.append(f"{target}:rm")
                        continue
            target_absent_before_restore = run_command(
                "docker", "image", "inspect", target, check=False
            )
            target_absent_output = (
                target_absent_before_restore.stdout
                + target_absent_before_restore.stderr
            ).lower()
            if target_absent_before_restore.returncode == 0:
                # The target must remain absent until the restore tag operation;
                # never overwrite a tag that reappeared with another image.
                cleanup_failures.append(f"{target}:external-replacement")
                continue
            if "no such image" not in target_absent_output and "no such object" not in target_absent_output:
                cleanup_failures.append(f"{target}:confirm-absent")
                continue
            alias_restore_confirm = run_command(
                "docker",
                "image",
                "inspect",
                "-f",
                "{{.Id}}",
                source_alias,
                check=False,
            )
            alias_restore_output = (
                alias_restore_confirm.stdout + alias_restore_confirm.stderr
            ).lower()
            if alias_restore_confirm.returncode != 0:
                if "no such image" in alias_restore_output or "no such object" in alias_restore_output:
                    cleanup_failures.append(f"{source_alias}:restore-source-missing")
                else:
                    cleanup_failures.append(f"{source_alias}:restore-source-recheck")
                continue
            if alias_restore_confirm.stdout.strip().lower() != expected_id.lower():
                cleanup_failures.append(f"{source_alias}:external-replacement")
                continue
            restored = run_command(
                "docker", "image", "tag", source_alias, target, check=False
            )
            if restored.returncode != 0:
                cleanup_failures.append(f"{target}:restore")
                continue
            restored_inspect = run_command(
                "docker",
                "image",
                "inspect",
                "-f",
                "{{.Id}}",
                target,
                check=False,
            )
            if restored_inspect.returncode != 0 or restored_inspect.stdout.strip().lower() != expected_id.lower():
                cleanup_failures.append(f"{target}:restore-id")

        for image, expected_id in getattr(cls, "official_owned_tags", []):
            if not cls._remove_owned_tag(image, expected_id, f"official:{image}"):
                cleanup_failures.append(f"{image}:owned-tag")
        for image, expected_id in getattr(cls, "owned_tags", []):
            if not cls._remove_owned_tag(image, expected_id, f"business:{image}"):
                cleanup_failures.append(f"{image}:owned-tag")
        for image_id in getattr(cls, "owned_image_ids", []):
            inspect = run_command(
                "docker", "image", "inspect", "-f", "{{json .}}", image_id, check=False
            )
            inspect_output = (inspect.stdout + inspect.stderr).lower()
            if inspect.returncode == 0:
                try:
                    inspect_document = json.loads(inspect.stdout)
                except json.JSONDecodeError:
                    cleanup_failures.append(f"{image_id}:inspect-json")
                    continue
                remaining_tags = list(inspect_document.get("RepoTags") or [])
                if remaining_tags:
                    # Removing by image ID can untag every reference to that
                    # ID, so never do it while any tag remains observable.
                    cleanup_failures.append(f"{image_id}:unexpected-repotags")
                    continue
                result = run_command("docker", "image", "rm", image_id, check=False)
                if result.returncode != 0:
                    cleanup_failures.append(f"{image_id}:rm")
                    continue
                after = run_command("docker", "image", "inspect", image_id, check=False)
                after_output = (after.stdout + after.stderr).lower()
                if after.returncode == 0:
                    cleanup_failures.append(f"{image_id}:not-removed")
                elif "no such image" not in after_output and "no such object" not in after_output:
                    cleanup_failures.append(f"{image_id}:verify-absent")
            elif "no such image" not in inspect_output and "no such object" not in inspect_output:
                cleanup_failures.append(f"{image_id}:inspect")
        if hasattr(cls, "temp"):
            cls.temp.cleanup()
        if cleanup_failures:
            print(f"BLOCKED owned Docker tag cleanup failed: {','.join(cleanup_failures)}")
            raise AssertionError("BLOCKED owned Docker tag cleanup failed")

    def _assert_tag_absent(self, image: str) -> None:
        result = run_command("docker", "image", "inspect", image, check=False)
        if result.returncode == 0:
            self.fail(f"temporary business tag already exists: {image}")
        output = (result.stdout + result.stderr).lower()
        if "no such image" not in output and "no such object" not in output:
            detail = docker_oom_detail(result)
            if detail:
                self.fail(f"BLOCKED Docker tag preflight: {detail}")
            self.fail(f"Docker tag preflight unavailable: {image}")

    def _mark_owned_if_expected(self, image: str, expected_id: str) -> bool:
        result = run_command(
            "docker",
            "image",
            "inspect",
            "-f",
            "{{.Id}}",
            image,
            check=False,
        )
        inspect_output = (result.stdout + result.stderr).lower()
        if result.returncode != 0:
            if "no such image" in inspect_output or "no such object" in inspect_output:
                return False
            detail = docker_oom_detail(result)
            if detail:
                self.fail(f"BLOCKED Docker image ownership inspect: {detail}")
            self.fail(f"BLOCKED Docker image ownership inspect unavailable: {image}")
        observed_id = result.stdout.strip().lower()
        if result.returncode == 0 and observed_id == expected_id.lower():
            record = (image, expected_id.lower())
            if record not in self.owned_tags:
                self.owned_tags.append(record)
            return True
        return False

    def _record_official_owned_tag(self, image: str, expected_id: str) -> None:
        record = (image, expected_id.lower())
        if record not in self.official_owned_tags:
            self.official_owned_tags.append(record)

    def _load_official_archive_clean(
        self, image: str, source_inspect: dict[str, object], archive: Path
    ) -> None:
        """Reload one official archive only after proving its target tag is absent."""
        source_id = str(source_inspect.get("Id", "")).lower()
        if not source_id.startswith("sha256:") or len(source_id) != len("sha256:") + 64:
            self.fail(f"BLOCKED official source image has no full immutable ID: {image}")

        source_alias = f"remote-ops/official-native-source-{uuid.uuid4().hex}"
        self._assert_tag_absent(source_alias)
        tagged = run_command("docker", "image", "tag", image, source_alias, check=False)
        if tagged.returncode != 0:
            detail = docker_oom_detail(tagged)
            if detail:
                self.fail(f"BLOCKED official source alias creation: {detail}")
            self.fail(f"BLOCKED unable to create official source alias: {source_alias}")
        self._record_official_owned_tag(source_alias, source_id)

        alias_inspect = run_command(
            "docker",
            "image",
            "inspect",
            "-f",
            "{{.Id}}",
            source_alias,
            check=False,
        )
        if alias_inspect.returncode != 0:
            detail = docker_oom_detail(alias_inspect)
            if detail:
                self.fail(f"BLOCKED official source alias inspect: {detail}")
            self.fail(f"BLOCKED official source alias cannot be inspected: {source_alias}")
        if alias_inspect.stdout.strip().lower() != source_id:
            self.fail(f"BLOCKED official source alias ID changed: {source_alias}")
        self.official_restore_tags.append((image, source_alias, source_id))

        target_before_remove = run_command(
            "docker",
            "image",
            "inspect",
            "-f",
            "{{.Id}}",
            image,
            check=False,
        )
        if target_before_remove.returncode != 0:
            detail = docker_oom_detail(target_before_remove)
            if detail:
                self.fail(f"BLOCKED official target-tag preflight: {detail}")
            self.fail(f"BLOCKED official target tag disappeared before removal: {image}")
        if target_before_remove.stdout.strip().lower() != source_id:
            self.fail(f"BLOCKED official target tag was replaced before removal: {image}")
        target_confirm = run_command(
            "docker",
            "image",
            "inspect",
            "-f",
            "{{.Id}}",
            image,
            check=False,
        )
        if target_confirm.returncode != 0 or target_confirm.stdout.strip().lower() != source_id:
            self.fail(f"BLOCKED official target tag changed before removal: {image}")

        removed = run_command("docker", "image", "rm", image, check=False)
        if removed.returncode != 0:
            detail = docker_oom_detail(removed)
            if detail:
                self.fail(f"BLOCKED official target-tag removal: {detail}")
            self.fail(f"BLOCKED unable to remove official target tag: {image}")
        try:
            self._assert_tag_absent(image)
        except AssertionError as error:
            self.fail(f"BLOCKED official target tag was not absent before load: {error}")
        print(f"NATIVE_LOAD_OFFICIAL_PRELOAD_{image}=PASS target_absent=1 source_id_captured=1")

        loaded = run_command("docker", "load", "--input", str(archive), check=False)
        if loaded.returncode != 0:
            detail = docker_oom_detail(loaded)
            if detail:
                self.fail(f"BLOCKED official native Docker load: {detail}")
            self.fail(f"BLOCKED official native Docker load failed for official image: {image}")

        loaded_result = run_command(
            "docker",
            "image",
            "inspect",
            "-f",
            "{{json .}}",
            image,
            check=False,
        )
        if loaded_result.returncode != 0:
            detail = docker_oom_detail(loaded_result)
            if detail:
                self.fail(f"BLOCKED official loaded target inspect: {detail}")
            self.fail(f"BLOCKED official native Docker load did not recreate target tag: {image}")
        try:
            loaded_inspect = json.loads(loaded_result.stdout)
        except json.JSONDecodeError as error:
            self.fail(f"BLOCKED official loaded target inspect was not JSON: {error}")
        loaded_id = str(loaded_inspect.get("Id", "")).lower()
        if loaded_id != source_id:
            self.fail(
                f"BLOCKED official native Docker load produced wrong image ID for {image}: "
                f"expected {source_id}, got {loaded_id}"
            )
        repo_tags = {str(tag) for tag in list(loaded_inspect.get("RepoTags") or [])}
        if image not in repo_tags:
            self.fail(f"BLOCKED official native Docker load did not retain target RepoTag: {image}")
        print(f"NATIVE_LOAD_OFFICIAL_{image}=PASS target_id={source_id} repo_tag=1")

    def _business_image(
        self, repository: str, required_revision: str | None = None
    ) -> tuple[str, dict[str, object]]:
        listing = run_command(
            "docker",
            "image",
            "ls",
            "--no-trunc",
            "--format",
            "{{.Repository}}:{{.Tag}}|{{.ID}}",
        )
        candidates: list[str] = []
        for line in listing.stdout.splitlines():
            reference, image_id = line.split("|", 1)
            if reference.startswith(f"{repository}:") and image_id not in candidates:
                candidates.append(image_id)
        for image_id in candidates:
            inspect = docker_inspect(image_id)
            labels = (inspect.get("Config") or {}).get("Labels") or {}
            revision = str(labels.get("org.opencontainers.image.revision", ""))
            mode = str(labels.get("com.remoteops.build.mode", ""))
            if (
                inspect.get("Architecture") == "amd64"
                and inspect.get("Os") == "linux"
                and len(revision) == 40
                and mode in {"online", "offline-rebase"}
                and (required_revision is None or revision == required_revision)
            ):
                return image_id, inspect
        revision_detail = (
            f" for revision {required_revision}" if required_revision is not None else ""
        )
        print(f"BLOCKED no local linux/amd64 business image found for {repository}{revision_detail}")
        raise RuntimeError(
            f"BLOCKED no local linux/amd64 business image found for {repository}{revision_detail}"
        )

    def _clone_business_image(
        self, component: str, source_id: str, source_commit: str
    ) -> tuple[str, dict[str, object]]:
        """Create a disposable image with only the contract source alias.

        Existing developer release tags are intentionally not removed from the
        source image. A Docker load preserves tags for an existing image ID, so
        using the source ID directly would make the positive case fail closed
        for the same residual tags that the validator must reject. A paused
        container commit gives the test a new image ID and an auditable,
        component-scoped source alias without mutating the source image.
        """
        source_alias = f"remote-ops/{component}:source-{source_commit}"
        self._assert_tag_absent(source_alias)
        container = f"remote-ops-loaded-source-{component}-{uuid.uuid4().hex}"
        created = run_command(
            "docker", "container", "create", "--name", container, source_id, check=False
        )
        if created.returncode != 0:
            self.fail(f"unable to create disposable source container for {component}")
        container_id = created.stdout.strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", container_id) is None:
            self.fail(f"BLOCKED disposable source container has no full immutable ID: {component}")
        try:
            committed = run_command(
                "docker",
                "container",
                "commit",
                "--pause=true",
                "--change",
                f"LABEL org.opencontainers.image.revision={source_commit}",
                "--change",
                "LABEL com.remoteops.build.mode=online",
                container_id,
                source_alias,
                check=False,
            )
            if committed.returncode != 0:
                self.fail(f"unable to create disposable source image for {component}")
        finally:
            removed = run_command("docker", "container", "rm", container_id, check=False)
            if removed.returncode != 0:
                print(f"BLOCKED disposable source-container cleanup failed: {container}")
                self.fail("BLOCKED disposable source-container cleanup failed")
        inspect = docker_inspect(source_alias)
        image_id = str(inspect["Id"]).lower()
        if not image_id.startswith("sha256:") or len(image_id) != len("sha256:") + 64:
            self.fail(f"disposable source image has no full immutable ID: {component}")
        # Record the alias only after Docker has returned its immutable ID. Any
        # later validation failure can then clean only this exact image tag.
        self.owned_tags.append((source_alias, image_id))
        if len(list(inspect.get("RepoTags") or [])) != 1:
            self.fail(f"disposable source image retained an unexpected tag: {source_alias}")
        if image_id == source_id.lower():
            self.fail(f"disposable source image reused the source image ID: {component}")
        self.owned_image_ids.append(image_id)
        return image_id, inspect

    def _save(self, source: str, name: str) -> Path:
        archive = self.root / name
        run_command("docker", "save", "--output", str(archive), source)
        self.assertTrue(archive.is_file())
        return archive

    def _rewrite(self, archive: Path, tag: str) -> None:
        run_command(sys.executable, str(REWRITER), "--archive", str(archive), "--tag", tag)

    def _manifest_entry(
        self,
        image: str,
        inspect: dict[str, object],
        archive: Path,
        source_commit: str,
        build_mode: str,
        repo_digest: str = "",
    ) -> dict[str, str]:
        return {
            "image": image,
            "image_id": str(inspect["Id"]),
            "platform": "linux/amd64",
            "source_commit": source_commit,
            "repo_digest": repo_digest,
            "build_mode": build_mode,
            "baseline_image_id": "",
            "baseline_original_revision": "",
            "baseline_reference": "",
            "archive": archive.name,
            "sha256": sha256_file(archive),
        }

    def _run_validator(self, manifest: Path, source_commit: str) -> subprocess.CompletedProcess[str]:
        return run_command(
            str(GIT_BASH),
            str(VALIDATOR).replace("\\", "/"),
            "loaded",
            str(manifest).replace("\\", "/"),
            source_commit,
            check=False,
        )

    def _assert_loaded_failure(
        self,
        entries: list[dict[str, str]],
        source_commit: str,
        expected: str,
        name: str,
    ) -> None:
        manifest = self.root / f"negative-{name}.json"
        write_json(manifest, entries)
        result = self._run_validator(manifest, source_commit)
        self.assertNotEqual(result.returncode, 0, name)
        output = result.stdout + result.stderr
        self.assertIn(expected, output, name)
        self.assertNotIn(str(self.root), output, name)
        print(f"LOADED_NEGATIVE_{name}=PASS")

    def test_real_docker_archive_and_loaded_mode_negative_matrix(self) -> None:
        gateway_source_id, gateway_source_inspect = self._business_image("remote-ops/gateway")
        source_commit = str(
            (gateway_source_inspect.get("Config") or {})
            .get("Labels", {})
            .get("org.opencontainers.image.revision")
        )
        self.assertRegex(source_commit, r"^[0-9a-f]{40}$")
        api_source_id, _api_source_inspect = self._business_image("remote-ops/api", source_commit)
        gateway_id, gateway_inspect = self._clone_business_image(
            "gateway", gateway_source_id, source_commit
        )
        api_id, api_inspect = self._clone_business_image("api", api_source_id, source_commit)

        api_tag_suffix = "fe012-16c-loaded-" + uuid.uuid4().hex
        api_tag = f"remote-ops/api:{api_tag_suffix}"
        gateway_tag = f"remote-ops/gateway:{api_tag_suffix}"
        api_archive = self._save(api_id, "api-linux-amd64.tar")
        gateway_archive = self._save(gateway_id, "gateway-linux-amd64.tar")

        # Docker 29 loads a legacy manifest-only tag declaration but does not
        # create that tag because the OCI index still points at the source ref.
        # This is the RED regression that motivated the complete graph rewrite.
        legacy_tag = f"remote-ops/api:fe012-16c-legacy-red-{uuid.uuid4().hex}"
        legacy_archive = self.root / "api-legacy-manifest-only.tar"
        mutate_archive(
            api_archive,
            legacy_archive,
            "manifest.json",
            lambda document: [{**document[0], "RepoTags": [legacy_tag]}],
        )
        self._assert_tag_absent(legacy_tag)
        legacy_loaded = run_command("docker", "load", "--input", str(legacy_archive), check=False)
        if legacy_loaded.returncode != 0:
            detail = docker_oom_detail(legacy_loaded)
            if detail:
                print(f"BLOCKED old-flow Docker load: {detail}")
                self.fail(f"BLOCKED old-flow Docker load: {detail}")
            self.fail(f"BLOCKED old-flow Docker load failed for {legacy_tag}")
        self._mark_owned_if_expected(legacy_tag, api_id)
        legacy_inspect = run_command("docker", "image", "inspect", legacy_tag, check=False)
        legacy_inspect_output = (legacy_inspect.stdout + legacy_inspect.stderr).lower()
        if legacy_inspect.returncode == 0:
            self.fail(f"legacy manifest-only load unexpectedly created target tag: {legacy_tag}")
        # The legacy tag absence check is PASS only for Docker's explicit
        # absent-tag response. Any other inspect/CLI failure is BLOCKED and
        # must not be mistaken for the historical missing-tag regression.
        if "no such image" not in legacy_inspect_output and "no such object" not in legacy_inspect_output:
            detail = docker_oom_detail(legacy_inspect)
            if detail:
                self.fail(f"BLOCKED legacy tag absence check: {detail}")
            self.fail(f"BLOCKED legacy tag absence check unavailable: {legacy_tag}")
        print("RED_OLD_MANIFEST_ONLY_LOAD=PASS image-id-loaded-target-tag-missing")

        self._assert_tag_absent(api_tag)
        self._assert_tag_absent(gateway_tag)
        self._rewrite(api_archive, api_tag)
        self._rewrite(gateway_archive, gateway_tag)

        include_frontend = os.environ.get("REMOTE_OPS_TEST_INCLUDE_FRONTEND", "1") != "0"
        frontend_id = frontend_inspect = frontend_tag = frontend_archive = None
        if include_frontend:
            frontend_source_id, _frontend_source_inspect = self._business_image(
                "remote-ops/frontend", source_commit
            )
            frontend_id, frontend_inspect = self._clone_business_image(
                "frontend", frontend_source_id, source_commit
            )
            frontend_revision = str(
                (frontend_inspect.get("Config") or {}).get("Labels", {}).get(
                    "org.opencontainers.image.revision"
                )
            )
            self.assertEqual(frontend_revision, source_commit)
            frontend_mode = str(
                (frontend_inspect.get("Config") or {}).get("Labels", {}).get("com.remoteops.build.mode")
            )
            self.assertIn(frontend_mode, {"online", "offline-rebase"})
            frontend_tag = f"remote-ops/frontend:{api_tag_suffix}"
            self._assert_tag_absent(frontend_tag)
            frontend_archive = self._save(frontend_id, "frontend-linux-amd64.tar")
            self._rewrite(frontend_archive, frontend_tag)

        official_specs = [
            ("mysql:8.4", "mysql-8.4-linux-amd64.tar"),
            ("mysql:8.0", "mysql-8.0-linux-amd64.tar"),
            ("guacamole/guacamole:1.6.0", "guacamole-linux-amd64.tar"),
            ("guacamole/guacd:1.6.0", "guacd-linux-amd64.tar"),
        ]
        if include_frontend:
            official_specs.append(("nginx:1.27-alpine", "nginx-linux-amd64.tar"))
        official: list[tuple[str, dict[str, object], Path]] = []
        for image, archive_name in official_specs:
            inspect = docker_inspect(image)
            self.assertEqual(inspect.get("Architecture"), "amd64")
            self.assertEqual(inspect.get("Os"), "linux")
            digests = list(inspect.get("RepoDigests") or [])
            self.assertTrue(digests)
            archive = self._save(image, archive_name)
            official.append((image, inspect, archive))

        business_archives = {api_tag: api_archive, gateway_tag: gateway_archive}
        business_ids = {api_tag: api_id, gateway_tag: gateway_id}
        native_load_blocked_reason = ""
        business_entries = [
            self._manifest_entry(api_tag, api_inspect, api_archive, source_commit, "online"),
            self._manifest_entry(gateway_tag, gateway_inspect, gateway_archive, source_commit, "online"),
        ]
        if include_frontend:
            assert frontend_tag is not None and frontend_archive is not None and frontend_inspect is not None
            business_archives[frontend_tag] = frontend_archive
            business_ids[frontend_tag] = frontend_id
            business_entries.append(
                self._manifest_entry(
                    frontend_tag,
                    frontend_inspect,
                    frontend_archive,
                    source_commit,
                    str((frontend_inspect.get("Config") or {}).get("Labels", {}).get("com.remoteops.build.mode")),
                )
            )

        # Each newly rewritten business archive is loaded in its own Docker
        # invocation. Official archives are always graph-validated below; the
        # expensive native official-image reload is opt-in so an OOM is a
        # visible BLOCKED result instead of a false all-green claim.
        for image, archive in business_archives.items():
            self._assert_tag_absent(image)
            loaded = run_command("docker", "load", "--input", str(archive), check=False)
            self._mark_owned_if_expected(image, business_ids[image])
            if loaded.returncode != 0:
                detail = docker_oom_detail(loaded)
                if detail:
                    native_load_blocked_reason = f"image={image} reason={detail}"
                    print(f"NATIVE_LOAD_BLOCKED {native_load_blocked_reason}")
                    break
                self.fail(f"BLOCKED native Docker load failed for {image}")
            if not any(owned_tag == image for owned_tag, _expected_id in self.owned_tags):
                self.fail(f"BLOCKED native Docker load did not create expected owned tag: {image}")
            print(f"NATIVE_LOAD_BUSINESS_{image}=PASS")

        official_native_load_completed = False
        if os.environ.get("REMOTE_OPS_TEST_NATIVE_LOAD_OFFICIAL") == "1":
            for image, inspect, archive in official:
                self._load_official_archive_clean(image, inspect, archive)
            else:
                official_native_load_completed = True
        else:
            print("NATIVE_LOAD_OFFICIAL=SKIPPED_EXISTING_DAEMON_TAGS")
            print("PACKAGE_PENDING=NATIVE_LOAD_OFFICIAL_NOT_EXECUTED")
            print("COMPANY_PENDING=DOCKER_29_NATIVE_OFFICIAL_LOAD_NOT_EXECUTED")

        entries = list(business_entries)
        for image, inspect, archive in official:
            entries.append(
                self._manifest_entry(
                    image,
                    inspect,
                    archive,
                    source_commit,
                    "official",
                    str(list(inspect.get("RepoDigests") or [])[0]),
                )
            )

        print(f"F16_07_INCLUDE_FRONTEND={'1' if include_frontend else '0'}")
        print(f"F16_07_IMAGE_COUNT={len(entries)}")
        print(f"F16_07_ARCHIVE_GRAPH_COUNT={len(entries)}")

        positive_manifest = self.root / "positive.json"
        write_json(positive_manifest, entries)
        positive = self._run_validator(positive_manifest, source_commit)
        if positive.returncode != 0:
            detail = docker_oom_detail(positive)
            if detail:
                native_load_blocked_reason = native_load_blocked_reason or detail
                print(f"NATIVE_LOAD_BLOCKED validator={detail}")
            elif native_load_blocked_reason:
                print(f"NATIVE_LOAD_BLOCKED validator={native_load_blocked_reason}")
            else:
                self.fail(positive.stdout + positive.stderr)
        else:
            self.assertIn("archive metadata: PASS", positive.stdout)
            self.assertIn("CHECK: image-provenance-loaded", positive.stdout)
            if official_native_load_completed:
                print("GREEN_COMPLETE_GRAPH_REWRITER_LOAD=PASS final-tag-id-arch-os-revision-mode")

        cross_component_tag = (
            f"remote-ops/gateway:fe012-16c-cross-{uuid.uuid4().hex}-{source_commit[:7]}"
        )
        self._assert_tag_absent(cross_component_tag)
        cross_tagged = run_command(
            "docker", "image", "tag", api_tag, cross_component_tag, check=False
        )
        if cross_tagged.returncode != 0:
            self.fail("unable to create cross-component source-alias negative case")
        try:
            self._assert_loaded_failure(
                entries,
                source_commit,
                "loaded image has a residual RepoTag",
                "cross-component-source-alias",
            )
        finally:
            if not self._remove_owned_tag(
                cross_component_tag, api_id, "cross-component-source-alias"
            ):
                print(f"BLOCKED cross-component source-alias cleanup failed: {cross_component_tag}")
                self.fail("BLOCKED cross-component source-alias cleanup failed")

        wrong_prefix_tag = f"remote-ops/api:wrong-prefix-{source_commit}"
        self._assert_tag_absent(wrong_prefix_tag)
        wrong_prefix_tagged = run_command(
            "docker", "image", "tag", api_tag, wrong_prefix_tag, check=False
        )
        if wrong_prefix_tagged.returncode != 0:
            self.fail("unable to create same-component wrong-prefix source-alias negative case")
        try:
            self._assert_loaded_failure(
                entries,
                source_commit,
                "loaded image has a residual RepoTag",
                "same-component-wrong-prefix-source-alias",
            )
        finally:
            if not self._remove_owned_tag(
                wrong_prefix_tag, api_id, "same-component-wrong-prefix-source-alias"
            ):
                print(f"BLOCKED same-component wrong-prefix source-alias cleanup failed: {wrong_prefix_tag}")
                self.fail("BLOCKED same-component wrong-prefix source-alias cleanup failed")

        wrong_id = copy.deepcopy(entries)
        wrong_id[0]["image_id"] = "sha256:" + "0" * 64
        self._assert_loaded_failure(
            wrong_id,
            source_commit,
            "root descriptor does not match Manifest image ID",
            "wrong-id",
        )

        tampered_archive = self.root / "api-tampered.tar"
        shutil.copyfile(api_archive, tampered_archive)
        with tampered_archive.open("ab") as stream:
            stream.write(b"tampered")
        tampered = copy.deepcopy(entries)
        tampered[0]["archive"] = tampered_archive.name
        self._assert_loaded_failure(
            tampered,
            source_commit,
            "archive SHA-256 differs from Manifest",
            "tampered-archive",
        )

        wrong_revision = copy.deepcopy(entries)
        forged_revision = "f" * 40
        for entry in wrong_revision:
            entry["source_commit"] = forged_revision
        self._assert_loaded_failure(
            wrong_revision,
            forged_revision,
            "config revision does not match Manifest source commit",
            "wrong-revision",
        )

        wrong_architecture = copy.deepcopy(entries)
        wrong_architecture[0]["platform"] = "linux/arm64"
        self._assert_loaded_failure(
            wrong_architecture,
            source_commit,
            "platform mismatch",
            "wrong-architecture",
        )

        def set_arm64(document: dict[str, object]) -> dict[str, object]:
            manifests = []
            for descriptor in document["manifests"]:
                if (
                    descriptor.get("platform", {}).get("architecture") == "amd64"
                    and descriptor.get("platform", {}).get("os") == "linux"
                ):
                    descriptor = {
                        **descriptor,
                        "platform": {**descriptor["platform"], "architecture": "arm64"},
                    }
                manifests.append(descriptor)
            return {**document, "manifests": manifests}

        wrong_archive_architecture_archive = self.root / "api-wrong-archive-architecture.tar"
        mutate_oci_graph(
            api_archive,
            wrong_archive_architecture_archive,
            nested_transform=set_arm64,
        )
        wrong_archive_architecture = copy.deepcopy(entries)
        wrong_archive_architecture[0]["archive"] = wrong_archive_architecture_archive.name
        wrong_archive_architecture[0]["sha256"] = sha256_file(wrong_archive_architecture_archive)
        wrong_archive_architecture[0]["image_id"] = archive_root_digest(wrong_archive_architecture_archive)
        self._assert_loaded_failure(
            wrong_archive_architecture,
            source_commit,
            "OCI index does not contain exactly one linux/amd64 image manifest",
            "wrong-archive-architecture",
        )

        def image_descriptor_media(document: dict[str, object]) -> dict[str, object]:
            descriptors = []
            for descriptor in document["manifests"]:
                if (
                    descriptor.get("platform", {}).get("architecture") == "amd64"
                    and descriptor.get("platform", {}).get("os") == "linux"
                ):
                    descriptor = {**descriptor, "mediaType": "application/octet-stream"}
                descriptors.append(descriptor)
            return {**document, "manifests": descriptors}

        wrong_image_descriptor_media_archive = self.root / "api-wrong-image-descriptor-media.tar"
        mutate_oci_graph(
            api_archive,
            wrong_image_descriptor_media_archive,
            nested_transform=image_descriptor_media,
        )
        wrong_image_descriptor_media = copy.deepcopy(entries)
        wrong_image_descriptor_media[0]["archive"] = wrong_image_descriptor_media_archive.name
        wrong_image_descriptor_media[0]["sha256"] = sha256_file(wrong_image_descriptor_media_archive)
        wrong_image_descriptor_media[0]["image_id"] = archive_root_digest(wrong_image_descriptor_media_archive)
        self._assert_loaded_failure(
            wrong_image_descriptor_media,
            source_commit,
            "linux/amd64 image manifest descriptor media type is invalid",
            "wrong-image-descriptor-media",
        )

        def image_descriptor_size(document: dict[str, object]) -> dict[str, object]:
            descriptors = []
            for descriptor in document["manifests"]:
                if (
                    descriptor.get("platform", {}).get("architecture") == "amd64"
                    and descriptor.get("platform", {}).get("os") == "linux"
                ):
                    descriptor = {**descriptor, "size": descriptor["size"] + 1}
                descriptors.append(descriptor)
            return {**document, "manifests": descriptors}

        wrong_image_descriptor_size_archive = self.root / "api-wrong-image-descriptor-size.tar"
        mutate_oci_graph(
            api_archive,
            wrong_image_descriptor_size_archive,
            nested_transform=image_descriptor_size,
        )
        wrong_image_descriptor_size = copy.deepcopy(entries)
        wrong_image_descriptor_size[0]["archive"] = wrong_image_descriptor_size_archive.name
        wrong_image_descriptor_size[0]["sha256"] = sha256_file(wrong_image_descriptor_size_archive)
        wrong_image_descriptor_size[0]["image_id"] = archive_root_digest(wrong_image_descriptor_size_archive)
        self._assert_loaded_failure(
            wrong_image_descriptor_size,
            source_commit,
            "linux/amd64 image manifest descriptor size does not match its blob",
            "wrong-image-descriptor-size",
        )

        wrong_image_schema_archive = self.root / "api-wrong-image-schema.tar"
        mutate_oci_graph(
            api_archive,
            wrong_image_schema_archive,
            image_manifest_transform=lambda document: {**document, "schemaVersion": 1},
        )
        wrong_image_schema = copy.deepcopy(entries)
        wrong_image_schema[0]["archive"] = wrong_image_schema_archive.name
        wrong_image_schema[0]["sha256"] = sha256_file(wrong_image_schema_archive)
        wrong_image_schema[0]["image_id"] = archive_root_digest(wrong_image_schema_archive)
        self._assert_loaded_failure(
            wrong_image_schema,
            source_commit,
            "image manifest blob is not an OCI image manifest",
            "wrong-image-schema",
        )

        wrong_image_media_archive = self.root / "api-wrong-image-media.tar"
        mutate_oci_graph(
            api_archive,
            wrong_image_media_archive,
            image_manifest_transform=lambda document: {
                **document,
                "mediaType": "application/octet-stream",
            },
        )
        wrong_image_media = copy.deepcopy(entries)
        wrong_image_media[0]["archive"] = wrong_image_media_archive.name
        wrong_image_media[0]["sha256"] = sha256_file(wrong_image_media_archive)
        wrong_image_media[0]["image_id"] = archive_root_digest(wrong_image_media_archive)
        self._assert_loaded_failure(
            wrong_image_media,
            source_commit,
            "image manifest blob is not an OCI image manifest",
            "wrong-image-media",
        )

        wrong_config_media_archive = self.root / "api-wrong-config-media.tar"
        mutate_oci_graph(
            api_archive,
            wrong_config_media_archive,
            image_manifest_transform=lambda document: {
                **document,
                "config": {**document["config"], "mediaType": "application/octet-stream"},
            },
        )
        wrong_config_media = copy.deepcopy(entries)
        wrong_config_media[0]["archive"] = wrong_config_media_archive.name
        wrong_config_media[0]["sha256"] = sha256_file(wrong_config_media_archive)
        wrong_config_media[0]["image_id"] = archive_root_digest(wrong_config_media_archive)
        self._assert_loaded_failure(
            wrong_config_media,
            source_commit,
            "OCI config descriptor media type is invalid",
            "wrong-config-media",
        )

        wrong_config_size_archive = self.root / "api-wrong-config-size.tar"
        mutate_oci_graph(
            api_archive,
            wrong_config_size_archive,
            image_manifest_transform=lambda document: {
                **document,
                "config": {**document["config"], "size": document["config"]["size"] + 1},
            },
        )
        wrong_config_size = copy.deepcopy(entries)
        wrong_config_size[0]["archive"] = wrong_config_size_archive.name
        wrong_config_size[0]["sha256"] = sha256_file(wrong_config_size_archive)
        wrong_config_size[0]["image_id"] = archive_root_digest(wrong_config_size_archive)
        self._assert_loaded_failure(
            wrong_config_size,
            source_commit,
            "OCI config descriptor size does not match its blob",
            "wrong-config-size",
        )

        def wrong_layer_media(document: dict[str, object]) -> dict[str, object]:
            layers = list(document["layers"])
            layers[0] = {**layers[0], "mediaType": "application/octet-stream"}
            return {**document, "layers": layers}

        wrong_layer_media_archive = self.root / "api-wrong-layer-media.tar"
        mutate_oci_graph(
            api_archive,
            wrong_layer_media_archive,
            image_manifest_transform=wrong_layer_media,
        )
        wrong_layer_media = copy.deepcopy(entries)
        wrong_layer_media[0]["archive"] = wrong_layer_media_archive.name
        wrong_layer_media[0]["sha256"] = sha256_file(wrong_layer_media_archive)
        wrong_layer_media[0]["image_id"] = archive_root_digest(wrong_layer_media_archive)
        self._assert_loaded_failure(
            wrong_layer_media,
            source_commit,
            "OCI layer 0 descriptor media type is invalid",
            "wrong-layer-media",
        )

        wrong_layer_size_archive = self.root / "api-wrong-layer-size.tar"
        mutate_oci_graph(
            api_archive,
            wrong_layer_size_archive,
            image_manifest_transform=lambda document: {
                **document,
                "layers": [
                    {**document["layers"][0], "size": document["layers"][0]["size"] + 1},
                    *document["layers"][1:],
                ],
            },
        )
        wrong_layer_size = copy.deepcopy(entries)
        wrong_layer_size[0]["archive"] = wrong_layer_size_archive.name
        wrong_layer_size[0]["sha256"] = sha256_file(wrong_layer_size_archive)
        wrong_layer_size[0]["image_id"] = archive_root_digest(wrong_layer_size_archive)
        self._assert_loaded_failure(
            wrong_layer_size,
            source_commit,
            "OCI layer 0 descriptor size does not match its blob",
            "wrong-layer-size",
        )

        corrupt_json_archive = self.root / "api-corrupt-json.tar"
        replace_archive_member(api_archive, corrupt_json_archive, "manifest.json", b"{not-json")
        corrupt_json = copy.deepcopy(entries)
        corrupt_json[0]["archive"] = corrupt_json_archive.name
        corrupt_json[0]["sha256"] = sha256_file(corrupt_json_archive)
        self._assert_loaded_failure(
            corrupt_json,
            source_commit,
            "manifest.json is invalid JSON",
            "corrupt-json",
        )

        corrupt_tar_archive = self.root / "api-corrupt-tar.tar"
        corrupt_tar_archive.write_bytes(b"not a Docker archive")
        corrupt_tar = copy.deepcopy(entries)
        corrupt_tar[0]["archive"] = corrupt_tar_archive.name
        corrupt_tar[0]["sha256"] = sha256_file(corrupt_tar_archive)
        self._assert_loaded_failure(
            corrupt_tar,
            source_commit,
            "archive is corrupt or metadata is invalid",
            "corrupt-tar",
        )

        old_tag_archive = self.root / "api-old-tag.tar"
        mutate_archive(
            api_archive,
            old_tag_archive,
            "manifest.json",
            lambda document: [{**document[0], "RepoTags": [api_tag, "remote-ops/api:old"]}],
        )
        old_tag = copy.deepcopy(entries)
        old_tag[0]["archive"] = old_tag_archive.name
        old_tag[0]["sha256"] = sha256_file(old_tag_archive)
        self._assert_loaded_failure(
            old_tag,
            source_commit,
            "RepoTags do not contain exactly the final image tag",
            "old-repotag",
        )

        missing_tag_archive = self.root / "api-missing-tag.tar"
        mutate_archive(
            api_archive,
            missing_tag_archive,
            "manifest.json",
            lambda document: [{**document[0], "RepoTags": []}],
        )
        missing_tag = copy.deepcopy(entries)
        missing_tag[0]["archive"] = missing_tag_archive.name
        missing_tag[0]["sha256"] = sha256_file(missing_tag_archive)
        self._assert_loaded_failure(
            missing_tag,
            source_commit,
            "RepoTags do not contain exactly the final image tag",
            "missing-repotag",
        )

        empty_tag_archive = self.root / "api-empty-tag.tar"
        mutate_archive(
            api_archive,
            empty_tag_archive,
            "manifest.json",
            lambda document: [{**document[0], "RepoTags": [""]}],
        )
        empty_tag = copy.deepcopy(entries)
        empty_tag[0]["archive"] = empty_tag_archive.name
        empty_tag[0]["sha256"] = sha256_file(empty_tag_archive)
        self._assert_loaded_failure(
            empty_tag,
            source_commit,
            "RepoTags do not contain exactly the final image tag",
            "empty-repotag",
        )

        daemon_old_tag = f"remote-ops/api:fe012-16c-daemon-old-{uuid.uuid4().hex}"
        self._assert_tag_absent(daemon_old_tag)
        daemon_tagged = run_command("docker", "image", "tag", api_tag, daemon_old_tag, check=False)
        if daemon_tagged.returncode != 0:
            self.fail("unable to create daemon residual-tag negative case")
        try:
            self._assert_loaded_failure(
                entries,
                source_commit,
                "loaded image has a residual RepoTag",
                "daemon-old-repotag",
            )
        finally:
            if not self._remove_owned_tag(
                daemon_old_tag, api_id, "daemon-residual-source-alias"
            ):
                print(f"BLOCKED daemon residual tag cleanup failed: {daemon_old_tag}")
                self.fail("BLOCKED daemon residual tag cleanup failed")

        old_ref_archive = self.root / "api-old-ref.tar"

        def add_old_ref(document: dict[str, object]) -> dict[str, object]:
            descriptor = document["manifests"][0]
            annotations = dict(descriptor.get("annotations") or {})
            annotations["com.example.old.ref.name"] = "old"
            descriptor = {**descriptor, "annotations": annotations}
            return {**document, "manifests": [descriptor]}

        mutate_archive(api_archive, old_ref_archive, "index.json", add_old_ref)
        old_ref = copy.deepcopy(entries)
        old_ref[0]["archive"] = old_ref_archive.name
        old_ref[0]["sha256"] = sha256_file(old_ref_archive)
        self._assert_loaded_failure(
            old_ref,
            source_commit,
            "extra OCI image reference",
            "old-oci-ref",
        )

        if native_load_blocked_reason:
            print(f"BLOCKED {native_load_blocked_reason}")
            self.fail(f"BLOCKED {native_load_blocked_reason}")


if __name__ == "__main__":
    unittest.main()
