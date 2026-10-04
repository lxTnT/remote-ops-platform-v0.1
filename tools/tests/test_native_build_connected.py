from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import traceback
import unittest
import uuid
import zipfile
from dataclasses import replace
from pathlib import Path
from pathlib import PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch


TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from native_build import images, pipeline, transaction  # noqa: E402
from native_build.contracts import (  # noqa: E402
    MAVEN_DIGEST_REFERENCE,
    OFFICIAL_IMAGES,
    BuildRequest,
    NativeBuildError,
    canonical_json,
    sha256_file,
)  # noqa: E402
from native_build.docker import DockerAdapter, DockerResult  # noqa: E402
from native_build.pipeline import NativeCandidateBuilder  # noqa: E402
from native_build.source import _controlled_files  # noqa: E402


ROOT = Path(__file__).parents[2]
SOURCE_COMPONENTS = {
    "api": {
        "root": "backend",
        "entrypoint": "deploy/p2-003/scripts/app-entrypoint.sh",
        "runtime": "deploy/p2-003/scripts/runtime-env.sh",
        "target": "/usr/local/bin/remote-ops-app-entrypoint",
        "runtime_target": "/usr/local/bin/remote-ops-runtime-env",
        "manifest": "/usr/local/share/remote-ops/backend-source-manifest.json",
        "distribution": "remote-ops-platform-backend",
    },
    "gateway": {
        "root": "gateway",
        "entrypoint": "deploy/p2-003/scripts/gateway-entrypoint.sh",
        "runtime": "",
        "target": "/usr/local/bin/remote-ops-gateway-entrypoint",
        "runtime_target": "",
        "manifest": "/usr/local/share/remote-ops/gateway-source-manifest.json",
        "distribution": "remote-ops-guacamole-gateway",
    },
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _image_id(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _materialize_clean_repo(source: Path, destination: Path) -> str:
    ignored = shutil.ignore_patterns(
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "dist",
        "target",
        "evidence",
    )
    shutil.copytree(source, destination, ignore=ignored)
    subprocess.run(["git", "-C", str(destination), "init", "--quiet"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(destination), "config", "user.name", "connected-fixture"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(destination), "config", "user.email", "connected@example.invalid"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(destination), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(destination), "commit", "-qm", "connected fixture"], check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(destination), "rev-parse", "HEAD"], text=True).strip()


def _git_mode(repository: Path, commit: str, relative: str) -> int:
    line = subprocess.check_output(["git", "-C", str(repository), "ls-tree", commit, "--", relative], text=True).strip()
    if not line:
        return 0o644
    return int(line.split()[0], 8) & 0o7777


def _source_manifest_hash(repository: Path, source_commit: str, component: str, entrypoint: str, runtime: str) -> str:
    root = repository / component
    payload: dict[str, object] = {
        "source_commit": source_commit,
        "component": component,
        "files": _controlled_files(root),
        "entrypoint_sha256": sha256_file(repository / entrypoint),
        "fe01221_preflight_sha256": sha256_file(repository / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh"),
    }
    if runtime:
        payload["runtime_env_sha256"] = sha256_file(repository / runtime)
    return _sha256(canonical_json(payload))


def _metadata_reference(repository: Path, source_commit: str, component: str) -> dict[str, dict[str, object]]:
    config = SOURCE_COMPONENTS[component]
    root_name = config["root"]
    files = _controlled_files(repository / root_name)
    result: dict[str, dict[str, object]] = {}
    for relative, digest in files.items():
        result[f"/workspace/{root_name}/{relative}"] = {
            "kind": "file",
            "mode": _git_mode(repository, source_commit, f"{root_name}/{relative}"),
            "uid": 0,
            "gid": 0,
            "sha256": digest,
        }
        parent = PurePosixPath(f"/workspace/{root_name}") / relative
        while str(parent) != f"/workspace/{root_name}":
            result.setdefault(str(parent), {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0})
            parent = parent.parent
    result.setdefault(f"/workspace/{root_name}", {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0})
    preflight = repository / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh"
    entrypoint = repository / config["entrypoint"]
    result["/usr/local/bin/fe012-21-contract-preflight"] = {
        "kind": "file", "mode": 0o555, "uid": 0, "gid": 0, "sha256": sha256_file(preflight)
    }
    result[config["target"]] = {
        "kind": "file", "mode": 0o555, "uid": 0, "gid": 0, "sha256": sha256_file(entrypoint)
    }
    if config["runtime"]:
        runtime = repository / config["runtime"]
        result[config["runtime_target"]] = {
            "kind": "file", "mode": 0o555, "uid": 0, "gid": 0, "sha256": sha256_file(runtime)
        }
    result[config["manifest"]] = {
        "kind": "file",
        "mode": 0o644,
        "uid": 0,
        "gid": 0,
        "sha256": _source_manifest_hash(repository, source_commit, root_name, config["entrypoint"], config["runtime"]),
    }
    verifier = repository / "deploy/p2-003/scripts/verify-offline-rebase.py"
    result["/usr/local/lib/remote-ops/verify-offline-rebase.py"] = {
        "kind": "file", "mode": 0o644, "uid": 0, "gid": 0, "sha256": sha256_file(verifier)
    }
    for file in (repository / root_name).rglob('*'):
        if file.is_file():
            relative = file.relative_to(repository / root_name).as_posix()
            target = f"/workspace/{root_name}/{relative}"
            result[target] = {"kind":"file","mode":0o755 if _git_mode(repository,source_commit,f'{root_name}/{relative}') & 0o111 else 0o644,
                              "uid":0,"gid":0,"sha256":sha256_file(file)}
            for parent in PurePosixPath(target).parents:
                if str(parent).startswith(f'/workspace/{root_name}'):
                    result[str(parent)]={"kind":"directory","mode":0o755,"uid":0,"gid":0}
    return result


def _reference_document(repository: Path, source_commit: str, baseline_ids: dict[str, str], reference_ids: dict[str, str]) -> dict[str, object]:
    api_files = _metadata_reference(repository, source_commit, "api")
    gateway_files = _metadata_reference(repository, source_commit, "gateway")
    frontend_files = {
        "/usr/share/nginx/html": {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0},
        "/usr/share/nginx/html/index.html": {"kind": "file", "mode": 0o644, "uid": 0, "gid": 0, "sha256": _sha256(b"connected frontend")},
    }
    return {
        "schema_version": 1,
        "source_commit": source_commit,
        "platform": "linux/amd64",
        "approval_id": "connected-reference",
        "status": "APPROVED",
        "baseline_image_ids": baseline_ids,
        "reference_image_ids": reference_ids,
        "components": {"api": api_files, "gateway": gateway_files, "frontend": frontend_files},
        "source_evidence_sha256": "f" * 64,
    }


def _jar_fixture(path: Path, source_commit: str) -> None:
    from native_build.jar import REQUIRED_CLASSES

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", f"Manifest-Version: 1.0\nRemoteOps-Source-Commit: {source_commit}\n")
        archive.writestr(
            "guac-manifest.json",
            "org.apache.guacamole.remoteops.ProductionAuthenticationProvider "
            "org.apache.guacamole.remoteops.ProductionTunnelEventListener",
        )
        for required in REQUIRED_CLASSES:
            archive.writestr(required, b"class")
    report = path.parent / "surefire-reports" / "TEST-connected.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text('<testsuite tests="125" failures="0" errors="0" skipped="0" />', encoding="utf-8")


class ConnectedRunner:
    """Strict Docker CLI runner; only external command results are substituted."""

    def __init__(self, repository: Path, source_commit: str, metadata: dict[str, dict[str, object]], frontend_metadata: dict[str, dict[str, object]], stage_ids: dict[str, str], baseline_ids: dict[str, str]) -> None:
        self.repository = repository
        self.source_commit = source_commit
        self.metadata = metadata
        self.frontend_metadata = frontend_metadata
        self.stage_ids = stage_ids
        self.baseline_ids = baseline_ids
        self.inspect: dict[str, dict[str, object]] = {}
        self.ids: dict[str, str] = {}
        self.logical_by_id: dict[str, str] = {}
        self.containers: dict[str, tuple[str, ...]] = {}
        self.container_outputs: dict[str, str] = {}
        self.last_output = ""
        self.next_container = 0
        self.fault = None
        self._build_initial_images()

    def _config(self, labels: dict[str, str], *, working: str = "/", entrypoint: list[str] | None = None, cmd: list[str] | None = None, rootfs: list[str] | None = None) -> dict[str, object]:
        return {
            "Env": [], "User": "", "ExposedPorts": None, "Volumes": None, "Healthcheck": None,
            "StopSignal": None, "Shell": None, "OnBuild": None, "WorkingDir": working,
            "Entrypoint": entrypoint, "Cmd": cmd, "Labels": labels,
        }

    def _make_inspect(self, name: str, labels: dict[str, str], *, working: str = "/", entrypoint: list[str] | None = None, cmd: list[str] | None = None, rootfs: list[str] | None = None, repo_digest: str | None = None, config_override=None) -> dict[str, object]:
        layer = "sha256:" + hashlib.sha256((name + "-layer").encode()).hexdigest()
        diff_ids = rootfs or [layer]
        config = self._config(labels, working=working, entrypoint=entrypoint, cmd=cmd)
        config.update(config_override or {})
        config_payload = json.dumps({"architecture": "amd64", "os": "linux", "config": config, "rootfs": {"type": "layers", "diff_ids": diff_ids}}, separators=(",", ":")).encode()
        config_digest = _sha256(config_payload)
        archive_layers = ["sha256:" + _sha256((value + "-layer").encode("utf-8")) for value in diff_ids]
        image_manifest = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": f"sha256:{config_digest}", "size": len(config_payload)},
            "layers": [
                {"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": value, "size": len((diff_ids[index] + "-layer").encode("utf-8"))}
                for index, value in enumerate(archive_layers)
            ],
        }
        descriptor = "sha256:" + _sha256(json.dumps(image_manifest, separators=(",", ":")).encode())
        result: dict[str, object] = {"Id": descriptor, "Architecture": "amd64", "Os": "linux", "Config": config, "RootFS": {"Type": "layers", "Layers": diff_ids}, "_config_payload": config_payload, "_image_manifest": image_manifest}
        if repo_digest:
            result["RepoDigests"] = [repo_digest]
        self.ids[name] = descriptor
        self.inspect[name] = result
        self.inspect[descriptor] = result
        self.logical_by_id[descriptor] = name
        return result

    def _build_initial_images(self) -> None:
        for component, baseline_id in self.baseline_ids.items():
            labels = {"org.opencontainers.image.revision": self.source_commit}
            self._make_inspect(f"remote-ops/{component}:baseline", labels, rootfs=["sha256:" + component + "0" * (63 - len(component))])
            self.ids[f"remote-ops/{component}:baseline"] = baseline_id
            baseline = dict(self.inspect[f"remote-ops/{component}:baseline"])
            baseline["Id"] = baseline_id
            self.inspect[f"remote-ops/{component}:baseline"] = baseline
            self.inspect[baseline_id] = baseline
        for image in OFFICIAL_IMAGES:
            self._make_inspect(image, {}, repo_digest=f"docker.io/{image}@sha256:" + "a" * 64)
        self._make_inspect(MAVEN_DIGEST_REFERENCE, {}, repo_digest=MAVEN_DIGEST_REFERENCE)

    def _write_wheel(self, output: Path, component: str) -> None:
        output.mkdir(parents=True, exist_ok=True)
        name = "remote_ops_platform_backend-0.0.0-py3-none-any.whl" if component == "api" else "remote_ops_guacamole_gateway-0.0.0-py3-none-any.whl"
        with zipfile.ZipFile(output / name, "w") as archive:
            archive.writestr("connected.txt", "connected")

    def _handle_create(self, args: tuple[str, ...]) -> str:
        self.next_container += 1
        identifier = f"{self.next_container:064x}"
        self.containers[identifier] = args
        command_text = " ".join(str(item) for item in args)
        script = next((str(item) for item in args if "paths = " in str(item)), "")
        if script:
            self.container_outputs[identifier] = self._metadata_rows(script)
            self.last_output = self.container_outputs[identifier]
        elif "find /usr/share/nginx/html" in command_text:
            base_id = self.inspect['nginx:1.27-alpine']['Id']
            self.container_outputs[identifier] = self._frontend_rows(baseline=base_id in args)
            self.last_output = self.container_outputs[identifier]
        for value in args:
            if value.startswith("type=bind,source=") and ",target=/workspace" in value:
                production = Path(value.split("source=", 1)[1].split(",target=", 1)[0])
                source_commit = next((arg.split("=", 1)[1] for arg in args if arg.startswith("-Dremoteops.sourceCommit=")), self.source_commit)
                _jar_fixture(production / "target" / "remote-ops-guacamole-extension-0.1.0.jar", source_commit)
            if value.startswith("type=bind,source=") and ",target=/out" in value:
                output = Path(value.split("source=", 1)[1].split(",target=", 1)[0])
                component = (
                    "api"
                    if any("/src/backend" in str(item) for item in args)
                    else "gateway"
                )
                self._write_wheel(output, component)
        return identifier

    def _metadata_rows(self, script: str) -> str:
        match = re.search(r"paths = (.+)\n", script)
        paths = ast.literal_eval(match.group(1)) if match else []
        rows = []
        for path in paths:
            value = self.metadata.get(
                path,
                {
                    "kind": "file",
                    "mode": 0o644,
                    "uid": 0,
                    "gid": 0,
                    "sha256": _sha256(path.encode()),
                },
            )
            semantic = value.get("semantic_sha256")
            if path in images.GENERATED_MANIFESTS:
                semantic = value.get("sha256")
            rows.append(
                {
                    "path": path,
                    "kind": value["kind"],
                    "mode": value["mode"],
                    "uid": value["uid"],
                    "gid": value["gid"],
                    "nlink": 2 if value["kind"] == "directory" else 1,
                    "sha256": value.get("sha256"),
                    "semantic_sha256": semantic,
                }
            )
        if self.fault and self.fault.startswith("source-"):
            source = next(
                row
                for row in rows
                if row["kind"] == "file" and row["path"].startswith("/workspace/")
            )
            if self.fault == "source-bytes":
                source["sha256"] = "f" * 64
            elif self.fault == "source-manifest":
                next(row for row in rows if row["path"] in images.GENERATED_MANIFESTS)[
                    "semantic_sha256"
                ] = "f" * 64
            elif self.fault == "source-mode":
                next(row for row in rows if row["kind"] == "directory")["mode"] = 0o700
            elif self.fault == "source-owner":
                source["uid"] = 1
            elif self.fault == "source-link":
                source["nlink"] = 2
            elif self.fault == "source-type":
                source["kind"] = "symlink"
            elif self.fault == "source-missing":
                rows.remove(source)
            elif self.fault == "source-extra":
                rows.append({**source, "path": "/workspace/backend/unknown"})
            elif self.fault == "source-entry":
                next(
                    row
                    for row in rows
                    if row["path"] == "/usr/local/bin/remote-ops-app-entrypoint"
                )["sha256"] = "f" * 64
            elif self.fault == "source-preflight":
                next(
                    row
                    for row in rows
                    if row["path"] == "/usr/local/bin/fe012-21-contract-preflight"
                )["sha256"] = "f" * 64
            elif self.fault == "source-verifier":
                next(
                    row
                    for row in rows
                    if row["path"]
                    == "/usr/local/lib/remote-ops/verify-offline-rebase.py"
                )["sha256"] = "f" * 64
        return json.dumps(rows, separators=(",", ":"))

    def _frontend_rows(self, baseline=False) -> str:
        values = dict(self.frontend_metadata)
        if baseline:
            values["/usr/share/nginx/html/index.html"] = {
                "kind": "file",
                "mode": 0o644,
                "uid": 0,
                "gid": 0,
                "sha256": _sha256(b"BASELINE INDEX"),
            }
        values["/etc/nginx/nginx.conf"] = {
            "kind": "file",
            "mode": 0o644,
            "uid": 0,
            "gid": 0,
            "sha256": _sha256(b"BASELINE NGINX CONFIG"),
        }
        values["/etc/nginx/conf.d/default.conf"] = {
            "kind": "file",
            "mode": 0o644,
            "uid": 0,
            "gid": 0,
            "sha256": _sha256(b"BASELINE DEFAULT")
            if baseline
            else sha256_file(self.repository / "frontend/nginx.conf"),
        }
        if not baseline:
            target = "/usr/share/nginx/html/index.html"
            if self.fault == "frontend-missing":
                values.pop(target)
            elif self.fault == "frontend-bytes":
                values[target] = {**values[target], "sha256": "f" * 64}
            elif self.fault == "frontend-baseline-mask":
                values[target] = {
                    **values[target],
                    "sha256": _sha256(b"BASELINE INDEX"),
                }
            elif self.fault == "frontend-extra":
                values[target + "/unknown"] = {**values[target]}
            elif self.fault == "frontend-config":
                values["/etc/nginx/conf.d/default.conf"]["sha256"] = "f" * 64
            elif self.fault == "frontend-main-config":
                values["/etc/nginx/nginx.conf"]["sha256"] = "f" * 64
        return "".join(
            f"{path}\t{value['kind']}\t{value['mode']:o}\t{value['uid']}:{value['gid']}\t{2 if value['kind'] == 'directory' else 1}\t{value.get('sha256', '') or ''}\n"
            for path, value in values.items()
        )

    def __call__(self, arguments, **kwargs):
        del kwargs
        command = tuple(arguments[1:])
        if command and command[0] == "version":
            return DockerResult(stdout="29.7.2\n")
        if command[:2] == ("volume", "inspect"):
            return DockerResult(stdout="[{}]\n")
        if command[:2] == ("image", "inspect"):
            reference = str(command[-1])
            if reference not in self.inspect:
                return DockerResult(stderr="No such image", returncode=1)
            return DockerResult(stdout=json.dumps([{key: value for key, value in self.inspect[reference].items() if not key.startswith("_")}]))
        if command and command[0] == "create":
            return DockerResult(stdout=self._handle_create(command[1:]) + "\n")
        if command and command[0] in {"start", "stop", "wait"}:
            return DockerResult(stdout="0\n" if command[0] == "wait" else "")
        if command and command[0] == "logs":
            return DockerResult(stdout=self.container_outputs.get(str(command[1]), self.last_output))
        if command[:2] == ("container", "inspect"):
            return DockerResult(stdout=json.dumps([{"Id": command[2], "State": {"Status": "exited", "Running": False, "ExitCode": 0}}]))
        if command[:3] == ("container", "rm", "-f"):
            self.containers.pop(command[-1], None)
            return DockerResult(stdout="")
        if command == ("ps", "-aq", "--no-trunc"):
            return DockerResult(stdout="\n".join(self.containers))
        if command and command[0] == "exec":
            script = next((str(item) for item in command if "paths = " in str(item)), "")
            if "paths = " in script:
                self.container_outputs[str(command[1])] = self._metadata_rows(script)
                self.last_output = self.container_outputs[str(command[1])]
                return DockerResult(stdout=self.container_outputs[str(command[1])])
            if "find /usr/share/nginx/html" in script:
                self.container_outputs[str(command[1])] = self._frontend_rows()
                self.last_output = self.container_outputs[str(command[1])]
                return DockerResult(stdout=self.container_outputs[str(command[1])])
            return DockerResult(stdout="")
        if command and command[0] == "cp":
            return DockerResult(stdout="")
        if command and command[0] == "commit":
            stage_tag = str(command[-1])
            component = "api" if "remote-ops/api" in stage_tag else "gateway"
            baseline = self.inspect[f"remote-ops/{component}:baseline"]
            labels = dict(baseline["Config"]["Labels"])
            labels.update({"org.opencontainers.image.revision": self.source_commit, "com.remoteops.build.mode": "offline-rebase", "com.remoteops.build.baseline.image-id": self.baseline_ids[component], "com.remoteops.build.baseline.revision": self.source_commit, "com.remoteops.build.baseline.reference": f"remote-ops/{component}:baseline"})
            entrypoint = "/usr/local/bin/remote-ops-app-entrypoint" if component == "api" else "/usr/local/bin/remote-ops-gateway-entrypoint"
            working = "/workspace/backend" if component == "api" else "/workspace/gateway"
            self._make_inspect(stage_tag, labels, working=working, entrypoint=[entrypoint], cmd=[], rootfs=list(baseline["RootFS"]["Layers"]) + ["sha256:" + component + "f" * (63 - len(component))])
            return DockerResult(stdout="")
        if command and command[0] == "buildx":
            stage_tag = str(command[command.index("--tag") + 1])
            base=self.inspect['nginx:1.27-alpine']
            self._make_inspect(
                stage_tag,
                {
                    "org.opencontainers.image.revision": self.source_commit,
                    "com.remoteops.build.mode": "online",
                    "org.opencontainers.image.title": "RemoteOps frontend",
                    "org.opencontainers.image.description": "Frozen Vue production frontend",
                },
                rootfs=list(base["RootFS"]["Layers"]) + ["sha256:" + "f" * 64],
                config_override={
                    "ExposedPorts": {"8080/tcp": {}},
                    "Healthcheck": {
                        "Test": [
                            "CMD-SHELL",
                            "wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1",
                        ],
                        "Interval": 10000000000,
                        "Timeout": 3000000000,
                        "Retries": 12,
                    },
                },
            )
            if self.fault == "frontend-default-config":
                self.inspect[stage_tag]["Config"]["User"] = "unexpected"
            elif self.fault == "frontend-health":
                self.inspect[stage_tag]["Config"]["Healthcheck"]["Retries"] = 1
            elif self.fault == "frontend-rootfs":
                self.inspect[stage_tag]["RootFS"]["Layers"][0] = "sha256:" + "e" * 64
            elif self.fault == "frontend-base-tag":
                self.inspect['nginx:1.27-alpine']['Id']='sha256:'+'d'*64
            return DockerResult(stdout="")
        if command[:2] == ("image", "tag"):
            source, target = str(command[-2]), str(command[-1])
            self.inspect[target] = self.inspect[source]
            self.ids[target] = self.ids[source]
            return DockerResult(stdout="")
        if command[:2] == ("image", "rm"):
            self.inspect.pop(str(command[-1]), None)
            self.ids.pop(str(command[-1]), None)
            return DockerResult(stdout="")
        if command[:3] == ("image", "save", "--output"):
            output = Path(command[3])
            reference = str(command[4])
            self._write_archive(reference, output)
            return DockerResult(stdout="")
        return DockerResult(stdout="")

    def _write_archive(self, reference: str, output: Path) -> None:
        inspect = self.inspect[reference]
        config_payload = inspect.get("_config_payload")
        image_manifest = inspect.get("_image_manifest")
        if not isinstance(config_payload, bytes) or not isinstance(image_manifest, dict):
            raise AssertionError(f"missing planned archive graph for {reference}")
        config_digest = _sha256(config_payload)
        layer_digests = list(inspect["RootFS"]["Layers"])
        blobs = {f"blobs/sha256/{config_digest}": config_payload}
        layers = []
        for digest in layer_digests:
            payload = (digest + "-layer").encode("utf-8")
            actual = "sha256:" + _sha256(payload)
            blobs[f"blobs/sha256/{actual[7:]}"] = payload
            layers.append({"digest": actual})
        image_manifest = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": f"sha256:{config_digest}", "size": len(config_payload)},
            "layers": [
                {"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": item["digest"], "size": len(blobs[f"blobs/sha256/{item['digest'][7:]}"])}
                for item in layers
            ],
        }
        manifest_payload = json.dumps(image_manifest, separators=(",", ":")).encode()
        descriptor = "sha256:" + _sha256(manifest_payload)
        blobs[f"blobs/sha256/{descriptor[7:]}"] = manifest_payload
        logical = self.logical_by_id.get(reference, reference)
        if logical.startswith("remote-ops/"):
            logical = logical.split(":", 1)[0] + ":connected"
        repository, tag = logical.rsplit(":", 1)
        custom = repository.startswith("remote-ops/")
        repo_tags = [reference] if not custom else []
        canonical_repository = repository if "/" in repository else f"library/{repository}"
        annotations = {} if custom else {"io.containerd.image.name": f"docker.io/{canonical_repository}:{tag}", "org.opencontainers.image.ref.name": tag}
        index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": descriptor, "size": len(manifest_payload), "annotations": annotations}]}
        legacy = [{"Config": f"blobs/sha256/{config_digest}", "RepoTags": repo_tags, "Layers": [f"blobs/sha256/{item['digest'][7:]}" for item in layers]}]
        output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(output, "w:") as stream:
            for name, payload in {**blobs, "manifest.json": json.dumps(legacy, separators=(",", ":")).encode(), "index.json": json.dumps(index, separators=(",", ":")).encode()}.items():
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                stream.addfile(info, io.BytesIO(payload))


class ConnectedNativeBuildTests(unittest.TestCase):
    def test_real_pipeline_connects_source_jar_rebase_frontend_reference_export_publish(self) -> None:
        self._exercise_connected_pipeline()

    def test_real_pipeline_resolves_published_parent_fsync_failure_without_rebuild(self) -> None:
        self._exercise_connected_pipeline(fail_publication_sync=True)

    def test_real_pipeline_native_without_reference_and_same_mode_resume(self) -> None:
        self._exercise_connected_pipeline(native=True)

    def test_real_native_stages_reject_independent_final_view_faults(self) -> None:
        self._exercise_connected_pipeline(native=True, faults=(
            'source-bytes','source-manifest','source-mode','source-owner','source-link','source-type',
            'source-missing','source-extra','source-entry','source-preflight','source-verifier',
            'frontend-missing','frontend-bytes','frontend-baseline-mask','frontend-extra',
            'frontend-config','frontend-main-config','frontend-default-config','frontend-health','frontend-rootfs'))

    def test_compare_uses_same_native_base_validation(self) -> None:
        self._exercise_connected_pipeline(faults=('source-bytes','frontend-bytes'))

    def test_changed_frontend_baseline_rejects_and_cleans_owned_candidate(self) -> None:
        self._exercise_connected_pipeline(native=True,faults=('frontend-base-tag',))

    def _exercise_connected_pipeline(self, *, fail_publication_sync: bool = False, native: bool = False, faults=()) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repository = root / "repo"
            source_commit = _materialize_clean_repo(ROOT, repository)
            baseline_ids = {"api": _image_id("baseline-api"), "gateway": _image_id("baseline-gateway")}
            stage_ids = {"api": _image_id("stage-api"), "gateway": _image_id("stage-gateway"), "frontend": _image_id("stage-frontend")}
            metadata = {}
            for component in ("api", "gateway"):
                metadata.update(_metadata_reference(repository, source_commit, component))
            frontend_reference = {
                "/usr/share/nginx/html": {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0},
                "/usr/share/nginx/html/index.html": {"kind": "file", "mode": 0o644, "uid": 0, "gid": 0, "sha256": _sha256(b"<html>connected</html>\n")},
            }
            reference_document = _reference_document(repository, source_commit, baseline_ids, stage_ids)
            reference_document['components']['frontend']=frontend_reference
            reference_path = root / "approved-reference.json"
            reference_path.write_bytes((json.dumps(reference_document, sort_keys=True, separators=(",", ":")) + "\n").encode())
            reference_sha = sha256_file(reference_path)
            runner = ConnectedRunner(repository, source_commit, metadata, frontend_reference, stage_ids, baseline_ids)
            adapter = DockerAdapter(binary="docker", runner=runner)
            output = root / "candidate"
            request = BuildRequest(
                source_commit=source_commit,
                image_tag="connected",
                output_directory=output,
                api_baseline_image="remote-ops/api:baseline",
                gateway_baseline_image="remote-ops/gateway:baseline",
                repository=repository,
                legacy_reference=None if native else reference_path,
                legacy_reference_sha256=None if native else reference_sha,
            )
            builder = NativeCandidateBuilder(request, docker=adapter)
            real_subprocess_run = images.subprocess.run

            def frontend_command(arguments, **kwargs):
                if arguments and Path(str(arguments[0])).name in {"node", "npm"}:
                    if "run" in arguments and "build" in arguments:
                        dist = Path(str(arguments[arguments.index("--prefix") + 1])) / "dist"
                        dist.mkdir(parents=True, exist_ok=True)
                        (dist / "index.html").write_bytes(b"<html>connected</html>\n")
                    return subprocess.CompletedProcess(arguments, 0, stdout="v20.0.0\n", stderr="")
                result = real_subprocess_run(arguments, **kwargs)
                if any("rewrite-docker-archive-tag.py" in str(item) for item in arguments) and result.returncode:
                    raise AssertionError(f"archive helper stderr: {result.stderr}")
                return result

            real_open = transaction.os.open
            real_stat = transaction.os.stat
            real_fstat = transaction.os.fstat
            real_fsync = transaction.os.fsync
            real_close = transaction.os.close
            fd_paths: dict[int, Path] = {}
            parent_fd_holder: dict[str, int] = {}

            def open_syscall(path, flags, *args):
                if Path(str(path)) == output.parent:
                    fd = 65001
                    fd_paths[fd] = Path(str(path))
                    parent_fd_holder["fd"] = fd
                    return fd
                return real_open(path, flags, *args)

            def stat_syscall(path, *args, **kwargs):
                if kwargs.get("dir_fd") in fd_paths:
                    kwargs = dict(kwargs)
                    kwargs.pop("dir_fd", None)
                    return real_stat(fd_paths[parent_fd_holder["fd"]] / os.fsdecode(path), *args, **kwargs)
                return real_stat(path, *args, **kwargs)

            def fstat_syscall(fd):
                if fd in fd_paths:
                    return real_stat(fd_paths[fd])
                return real_fstat(fd)

            def rename_syscall(parent_fd, source_name, target_fd, target_name, flags):
                assert target_fd == parent_fd and flags == transaction.RENAME_NOREPLACE
                source = fd_paths[parent_fd] / os.fsdecode(source_name)
                target = fd_paths[parent_fd] / os.fsdecode(target_name)
                if target.exists():
                    return -1
                source.rename(target)
                return 0

            publication_failure_injected = False

            def fsync_syscall(fd):
                nonlocal publication_failure_injected
                if fd in fd_paths:
                    if fail_publication_sync and output.exists() and not publication_failure_injected:
                        publication_failure_injected = True
                        raise OSError("synthetic publication durability failure")
                    return None
                return real_fsync(fd)

            def close_syscall(fd):
                if fd in fd_paths:
                    fd_paths.pop(fd, None)
                    return None
                return real_close(fd)

            with patch.object(pipeline.shutil, "which", side_effect=lambda name: "docker" if name == "docker" else None), patch.object(images.shutil, "which", side_effect=lambda name: str(root / name) if name in {"node", "npm"} else None), patch.object(images.subprocess, "run", side_effect=frontend_command), patch.object(transaction.os, "open", side_effect=open_syscall), patch.object(transaction.os, "stat", side_effect=stat_syscall), patch.object(transaction.os, "fstat", side_effect=fstat_syscall), patch.object(transaction.os, "fsync", side_effect=fsync_syscall), patch.object(transaction.os, "close", side_effect=close_syscall), patch.object(transaction, "_libc_renameat2", return_value=rename_syscall):
                for name in ("node", "npm"):
                    (root / name).write_text("fixture", encoding="ascii")
                plan = builder.plan()
                self.assertEqual(plan["status"], "PLAN")
                if native:
                    self.assertEqual(plan['checks']['legacy_reference']['status'],'NOT_REQUESTED')
                    self.assertFalse(any(row['name']=='legacy_reference' for row in plan['checks']['missing_or_invalid']))
                else:
                    self.assertEqual(plan["checks"]["legacy_reference"]["actual_sha256"], reference_sha)
                if faults:
                    failures=[]
                    for index, fault in enumerate(faults):
                        runner.fault=fault
                        candidate=NativeCandidateBuilder(replace(request,image_tag=f'fault-{index}',output_directory=root/f'fault-{index}'),
                            docker=DockerAdapter(binary='docker',runner=runner))
                        with self.assertRaises(NativeBuildError, msg=fault) as raised:
                            candidate.execute()
                        expected_code = ('FRONTEND_BASELINE_CHANGED' if fault=='frontend-base-tag' else
                            'FRONTEND_CONFIG_MISMATCH' if fault in {'frontend-default-config','frontend-health','frontend-rootfs'} else 'NATIVE_FINAL_VIEW_MISMATCH')
                        self.assertEqual(raised.exception.code,expected_code,fault)
                        self.assertFalse(runner.containers,fault)
                        if fault=='frontend-base-tag':
                            self.assertFalse(adapter.image_present(f'remote-ops/frontend:native-stage-{candidate.run_id}'))
                        failures.append({'fault':fault,'code':raised.exception.code,'owned_containers':0})
                    evidence=ROOT/'evidence/tool-build-t1-r2-local'
                    evidence.mkdir(parents=True,exist_ok=True)
                    filename='baseline-fault.json' if faults==('frontend-base-tag',) else 'native-faults.json' if native else 'compare-faults.json'
                    (evidence/filename).write_bytes(canonical_json(failures))
                    return
                try:
                    if fail_publication_sync:
                        with self.assertRaises(NativeBuildError) as raised:
                            builder.execute()
                        self.assertEqual(raised.exception.code, "OUTPUT_PARENT_FSYNC_FAILED")
                        self.assertTrue(publication_failure_injected)
                        result = dict(builder.journal.data)
                        self.assertEqual(result["status"], "UNKNOWN")
                    else:
                        result = builder.execute()
                    creates_before = runner.next_container
                    resumed = NativeCandidateBuilder(replace(request, resume_run=result["run_id"]),
                                                     docker=DockerAdapter(binary="docker", runner=runner))
                    resumed_result = resumed.execute()
                    self.assertEqual(resumed_result["status"], "COMPLETE")
                    self.assertEqual(runner.next_container, creates_before)
                    result = resumed_result
                    profile='native' if native else 'migration-compare'
                    self.assertEqual(result['validation_profile'],profile)
                    self.assertEqual(result['input_snapshot']['validation_profile'],profile)
                    self.assertEqual(result['legacy_comparison'],'NOT_REQUESTED' if native else 'PASS')
                    manifest_rows=json.loads((output/'MANIFEST.json').read_bytes())
                    self.assertEqual(len(manifest_rows),8)
                    self.assertTrue(all(len(row)==11 for row in manifest_rows))
                    evidence_rows=[row for row in result['artifacts'] if row['kind']=='validation-view']
                    self.assertEqual(len(evidence_rows),3)
                    for row in evidence_rows:
                        self.assertEqual(sha256_file(Path(row['path'])),row['sha256'])
                    switched=replace(request,resume_run=result['run_id'],legacy_reference=reference_path if native else None,
                                     legacy_reference_sha256=reference_sha if native else None)
                    journal_before=builder.journal.path.read_bytes()
                    with self.assertRaises(NativeBuildError) as cross:
                        NativeCandidateBuilder(switched,docker=DockerAdapter(binary='docker',runner=runner)).execute()
                    self.assertEqual(cross.exception.code,'RESUME_INPUT_CHANGED')
                    self.assertEqual(runner.next_container,creates_before)
                    self.assertEqual(builder.journal.path.read_bytes(),journal_before)
                    view_path=Path(evidence_rows[0]['path'])
                    view_before=view_path.read_bytes()
                    view_path.write_bytes(view_before+b' ')
                    with self.assertRaises(NativeBuildError) as tamper:
                        NativeCandidateBuilder(replace(request,resume_run=result['run_id']),
                            docker=DockerAdapter(binary='docker',runner=runner)).execute()
                    self.assertEqual(tamper.exception.code,'RESUME_VALIDATION_CHANGED')
                    view_path.write_bytes(view_before)
                except Exception:
                    evidence = ROOT / "evidence" / "tool-build-t1-r2-local" / "connected-failures"
                    evidence.mkdir(parents=True, exist_ok=True)
                    (evidence / ("failure-" + uuid.uuid4().hex + ".txt")).write_text(
                        traceback.format_exc()
                        + "\nJOURNAL:\n"
                        + json.dumps(builder.journal.data if builder.journal is not None else {}, default=str, sort_keys=True),
                        encoding="utf-8",
                    )
                    raise
            self.assertEqual(result["status"], "COMPLETE")
            self.assertTrue((output / "jar" / "remote-ops-guacamole-extension-0.1.0.jar").is_file())
            self.assertTrue((output / "MANIFEST.json").is_file())
            self.assertTrue((output / "result.json").is_file())
            receipts = [json.loads(line) for line in (builder.run_root / "docker-command-receipts.jsonl").read_text(encoding="utf-8").splitlines() if line]
            self.assertTrue(any(item.get("purpose") == "MAVEN_JAR" for item in receipts))


if __name__ == "__main__":
    unittest.main()
