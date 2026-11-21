from __future__ import annotations

import json
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from .contracts import (
    canonical_json,
    GUACD_PATCH_MODE,
    GUACD_UPSTREAM_COMMIT,
    OFFICIAL_IMAGES,
    STOCK_GUACD_IMAGE,
    NativeBuildError,
    require_full_image_id,
    serialize_error,
    sha256_file,
)
from .docker import DockerAdapter, _subprocess_runner, assert_linux_amd64, image_config, image_labels
from .receipt import ReceiptJournal
from .source import FrozenSource, archive_file_modes, write_source_manifest
from .expected import source_expected, frontend_expected, validate_view, validate_frontend_config
from .transaction import validate_final_view
from .ldap_dependencies import validate_ldap_inputs


@dataclass(frozen=True)
class Baseline:
    reference: str
    image_id: str
    original_revision: str


@dataclass(frozen=True)
class LegacyReference:
    path: Path
    approval_id: str
    platform: str
    source_commit: str
    baseline_image_ids: Mapping[str, str]
    reference_image_ids: Mapping[str, str]
    components: Mapping[str, Mapping[str, Mapping[str, Any]]]
    source_evidence_sha256: str
    descriptor_sha256: str


@dataclass(frozen=True)
class RebaseContext:
    frozen: FrozenSource
    generated: Path
    wheels: Mapping[str, Path]
    manifests: Mapping[str, Path]


COMPONENTS: Mapping[str, Mapping[str, str]] = {
    "api": {
        "component": "backend",
        "wheel_pattern": "remote_ops_platform_backend-*.whl",
        "entrypoint_source": "deploy/p2-003/scripts/app-entrypoint.sh",
        "entrypoint_target": "/usr/local/bin/remote-ops-app-entrypoint",
        "runtime_env_source": "deploy/p2-003/scripts/runtime-env.sh",
        "runtime_env_target": "/usr/local/bin/remote-ops-runtime-env",
        "distribution": "remote-ops-platform-backend",
        "manifest": "backend-source-manifest.json",
    },
    "gateway": {
        "component": "gateway",
        "wheel_pattern": "remote_ops_guacamole_gateway-*.whl",
        "entrypoint_source": "deploy/p2-003/scripts/gateway-entrypoint.sh",
        "entrypoint_target": "/usr/local/bin/remote-ops-gateway-entrypoint",
        "runtime_env_source": "",
        "runtime_env_target": "",
        "distribution": "remote-ops-guacamole-gateway",
        "manifest": "gateway-source-manifest.json",
    },
}


def _run_local(arguments: Iterable[str], *, timeout: float = 1800.0) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            list(arguments),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise NativeBuildError("FRONTEND_TOOLCHAIN_UNAVAILABLE", "required frontend tool is unavailable") from exc
    except subprocess.TimeoutExpired as exc:
        raise NativeBuildError("COMMAND_TIMEOUT", "frontend command exceeded its bounded timeout") from exc
    if result.returncode != 0:
        raise NativeBuildError("FRONTEND_BUILD_FAILED", "frontend command failed")
    return result


def _assert_no_reparse(path: Path) -> None:
    current = path
    while True:
        try:
            if current.exists() and current.is_symlink():
                raise NativeBuildError("OUTPUT_PATH_UNSAFE", f"path contains a symlink: {current}")
        except OSError as exc:
            raise NativeBuildError("OUTPUT_PATH_UNSAFE", f"unable to inspect path: {current}") from exc
        if current.parent == current:
            return
        current = current.parent


def resolve_baseline(
    docker: DockerAdapter,
    reference: str,
    target: str,
    repository: Path,
) -> Baseline:
    if reference == target:
        raise NativeBuildError("BASELINE_USES_OUTPUT_TAG", "baseline image may not use an output tag")
    if not docker.image_present(reference):
        raise NativeBuildError("BASELINE_IMAGE_UNAVAILABLE", f"offline baseline image is not present: {reference}")
    inspect = docker.image_inspect(reference)
    assert_linux_amd64(inspect, code="BASELINE_PLATFORM_INVALID")
    image_id = require_full_image_id(str(inspect.get("Id", "")), code="BASELINE_IMAGE_ID_INVALID")
    labels = image_labels(inspect)
    revision = labels.get("org.opencontainers.image.revision", "").lower()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise NativeBuildError("BASELINE_REVISION_MISSING", "offline baseline has no traceable full source revision")
    try:
        check = subprocess.run(
            ["git", "-C", str(repository), "cat-file", "-e", f"{revision}^{{commit}}"],
            check=False,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NativeBuildError("BASELINE_REVISION_INVALID", "unable to verify baseline source revision") from exc
    if check.returncode != 0:
        raise NativeBuildError("BASELINE_REVISION_INVALID", "baseline source revision is not in this repository")
    return Baseline(reference=reference, image_id=image_id, original_revision=revision)


def _wheel_for(generated: Path, pattern: str) -> Path:
    matches = sorted(path for path in generated.glob(pattern) if path.is_file() and not path.is_symlink())
    if len(matches) != 1:
        raise NativeBuildError("WHEEL_OUTPUT_INVALID", f"expected exactly one wheel matching {pattern}")
    return matches[0]


def prepare_rebase_context(
    docker: DockerAdapter,
    frozen: FrozenSource,
    api_baseline: Baseline,
    gateway_baseline: Baseline,
    source_commit: str,
) -> RebaseContext:
    try:
        validate_ldap_inputs(frozen.context / 'backend')
    except (OSError, ValueError):
        raise NativeBuildError('LDAP_DEPENDENCY_INPUT_INVALID', 'Fixed LDAP dependency inputs are invalid') from None
    generated = frozen.root / ".native-build"
    wheel_root = frozen.root / "wheels"
    generated.mkdir(mode=0o700, exist_ok=True)
    wheel_root.mkdir(mode=0o700, exist_ok=True)
    manifests: dict[str, Path] = {}
    manifests["api"] = generated / "backend-source-manifest.json"
    manifests["gateway"] = generated / "gateway-source-manifest.json"
    write_source_manifest(
        frozen.context,
        source_commit=source_commit,
        component="backend",
        entrypoint=COMPONENTS["api"]["entrypoint_source"],
        runtime_env=COMPONENTS["api"]["runtime_env_source"],
        destination=manifests["api"],
    )
    write_source_manifest(
        frozen.context,
        source_commit=source_commit,
        component="gateway",
        entrypoint=COMPONENTS["gateway"]["entrypoint_source"],
        destination=manifests["gateway"],
    )
    mount_source = f"type=bind,source={frozen.context.as_posix()},target=/src,readonly"
    mount_output = f"type=bind,source={wheel_root.as_posix()},target=/out"
    for baseline, component, project in (
        (api_baseline, "api", "backend"),
        (gateway_baseline, "gateway", "gateway"),
    ):
        wheel_result = docker.run_owned(
            (
                "--platform",
                "linux/amd64",
                "--network",
                "none",
                "--entrypoint",
                "python",
                "--mount",
                mount_source,
                "--mount",
                mount_output,
                baseline.image_id,
                "/src/tools/build-pure-python-wheel.py",
                "--project-root",
                f"/src/{project}",
                "--output-directory",
                "/out",
            ),
            purpose=f"BUILD_WHEEL_{component.upper()}",
            timeout=1800,
        )
        if wheel_result.returncode != 0:
            raise NativeBuildError("WHEEL_BUILD_FAILED", f"offline wheel build failed: {component}")
    wheels = {
        "api": _wheel_for(wheel_root, COMPONENTS["api"]["wheel_pattern"]),
        "gateway": _wheel_for(wheel_root, COMPONENTS["gateway"]["wheel_pattern"]),
    }
    for path in wheels.values():
        destination = generated / path.name
        shutil.copy2(path, destination)
    return RebaseContext(frozen=frozen, generated=generated, wheels={key: generated / path.name for key, path in wheels.items()}, manifests=manifests)


def _shell_install_script(config: Mapping[str, str], *, wheel_name: str, manifest_name: str,
                          executable_files: Iterable[str] = ()) -> str:
    component = config["component"]
    workspace = f"/workspace/{component}"
    entrypoint_target = config["entrypoint_target"]
    runtime_target = config["runtime_env_target"]
    runtime_source = ""
    if runtime_target:
        runtime_source = (
            f"rm -f {shlex.quote(runtime_target)}\n"
            "cp /tmp/remote-ops-rebase/runtime-env "
            f"{shlex.quote(runtime_target)}\n"
            f"chmod 0555 {shlex.quote(runtime_target)}"
        )
    runtime_verify = ""
    if runtime_target:
        runtime_verify = f" --runtime-env {shlex.quote(runtime_target)}"
    preflight = "/usr/local/bin/fe012-21-contract-preflight"
    return "\n".join(
        (
            "set -eu",
            "export PYTHONDONTWRITEBYTECODE=1",
            "cd /",
            f"python -m pip uninstall --yes {shlex.quote(config['distribution'])} || true",
            f"rm -rf {shlex.quote(workspace)}",
            f"mkdir -p {shlex.quote(workspace)} /usr/local/lib/remote-ops /usr/local/share/remote-ops",
            f"cp -a /tmp/remote-ops-rebase/component/. {shlex.quote(workspace)}/",
            f"find {shlex.quote(workspace)} -type d -name __pycache__ -prune -exec rm -rf '{{}}' +",
            rf"find {shlex.quote(workspace)} -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete",
            "python -c " + shlex.quote(
                "import os,stat\n"
                f"root={workspace!r}; executable={list(executable_files)!r}\n"
                "for base,dirs,files in os.walk(root,followlinks=False):\n"
                " for p in [base]+[os.path.join(base,n) for n in files+dirs]:\n"
                "  s=os.lstat(p)\n"
                "  if not (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)) or (stat.S_ISREG(s.st_mode) and s.st_nlink!=1): raise SystemExit('SOURCE_TYPE_INVALID')\n"
                "  os.chmod(p,0o755 if stat.S_ISDIR(s.st_mode) or os.path.relpath(p,root) in executable else 0o644); os.chown(p,0,0)\n"
            ),
            f"rm -f {shlex.quote(preflight)}",
            f"cp /tmp/remote-ops-rebase/fe012-21-contract-preflight.sh {shlex.quote(preflight)}",
            f"chmod 0555 {shlex.quote(preflight)}",
            f"rm -f {shlex.quote(entrypoint_target)}",
            f"cp /tmp/remote-ops-rebase/entrypoint {shlex.quote(entrypoint_target)}",
            f"chmod 0555 {shlex.quote(entrypoint_target)}",
            runtime_source,
            f"rm -f /usr/local/lib/remote-ops/verify-offline-rebase.py /usr/local/share/remote-ops/{shlex.quote(manifest_name)}",
            "cp /tmp/remote-ops-rebase/verify-offline-rebase.py /usr/local/lib/remote-ops/verify-offline-rebase.py",
            f"cp /tmp/remote-ops-rebase/source-manifest.json /usr/local/share/remote-ops/{shlex.quote(manifest_name)}",
            f"chmod 0644 /usr/local/lib/remote-ops/verify-offline-rebase.py /usr/local/share/remote-ops/{shlex.quote(manifest_name)}",
            f"chown 0:0 {shlex.quote(preflight)} {shlex.quote(entrypoint_target)} /usr/local/lib/remote-ops/verify-offline-rebase.py /usr/local/share/remote-ops/{shlex.quote(manifest_name)}" + (f" {shlex.quote(runtime_target)}" if runtime_target else ""),
            ("if test -f /tmp/remote-ops-rebase/component/app/auth/directory.py; then "
             "python -m pip install --force-reinstall --no-deps --no-index --require-hashes "
             "--find-links /tmp/remote-ops-rebase/component/ldap-wheelhouse "
             "-r /tmp/remote-ops-rebase/component/ldap-dependencies.lock; fi") if component == 'backend' else 'true',
            f"python -m pip install --force-reinstall --no-deps --no-index {shlex.quote('/tmp/remote-ops-rebase/' + wheel_name)}",
            f"python /usr/local/lib/remote-ops/verify-offline-rebase.py --project-root {shlex.quote(workspace)} "
            f"--manifest /usr/local/share/remote-ops/{shlex.quote(manifest_name)} "
            f"--entrypoint {shlex.quote(entrypoint_target)} "
            f"--distribution {shlex.quote(config['distribution'])} "
            f"--fe01221-preflight {shlex.quote(preflight)}{runtime_verify}",
            "rm -rf /tmp/remote-ops-rebase",
        )
    )


GENERATED_MANIFESTS = frozenset({
    "/usr/local/share/remote-ops/backend-source-manifest.json",
    "/usr/local/share/remote-ops/gateway-source-manifest.json",
})


def _metadata_probe_script(paths: Iterable[str], verification_command: Iterable[str] = (),
                           controlled_roots: Iterable[str] = ()) -> str:
    encoded = json.dumps(list(paths), separators=(",", ":"))
    command = list(verification_command)
    prefix = ""
    if command:
        prefix = (
            "import os, subprocess, sys\n"
            f"verification = subprocess.run([sys.executable, '-B', *{command!r}], capture_output=True, text=True, env={{**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}})\n"
            "sys.stderr.write(verification.stdout + verification.stderr)\n"
            "if verification.returncode: sys.exit(verification.returncode)\n"
        )
    return (
        prefix + "import hashlib, json, os, stat\n"
        f"paths = {encoded}\n"
        f"roots = {list(controlled_roots)!r}\n"
        "paths=set(paths)\n"
        "for root in roots:\n"
        " paths.add(root)\n"
        " for base,dirs,files in os.walk(root,followlinks=False): paths.update(os.path.join(base,p) for p in dirs+files)\n"
        "paths=sorted(paths)\n"
        f"manifests = {sorted(GENERATED_MANIFESTS)!r}\n"
        "rows = []\n"
        "for path in paths:\n"
        " st = os.lstat(path)\n"
        " if stat.S_ISLNK(st.st_mode): kind = 'symlink'\n"
        " elif stat.S_ISREG(st.st_mode): kind = 'file'\n"
        " elif stat.S_ISDIR(st.st_mode): kind = 'directory'\n"
        " else: kind = 'other'\n"
        " digest = hashlib.sha256(open(path, 'rb').read()).hexdigest() if kind == 'file' else None\n"
        " semantic = None\n"
        " if kind == 'file' and path in manifests:\n"
        "  with open(path, encoding='utf-8') as f: document = json.load(f)\n"
        "  semantic = hashlib.sha256((json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\\n').encode('utf-8')).hexdigest()\n"
        " rows.append({'path': path, 'kind': kind, 'mode': stat.S_IMODE(st.st_mode), 'uid': st.st_uid, 'gid': st.st_gid, 'nlink': st.st_nlink, 'sha256': digest, 'semantic_sha256': semantic})\n"
        "print(json.dumps(rows, separators=(',', ':')))\n"
    )


def _verify_metadata(docker: DockerAdapter, image: str, expected: Mapping[str, tuple[str, int, int, int]], *, verification_command: Iterable[str] = ()) -> list[dict[str, Any]]:
    result = docker.run_owned(
        (
            "--platform",
            "linux/amd64",
            "--network",
            "none",
            "--entrypoint",
            "python",
            image,
            "-c",
            _metadata_probe_script(expected, verification_command),
        ),
        purpose="VERIFY_IMAGE_METADATA",
        timeout=600,
    )
    if result.returncode != 0:
        raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "final metadata probe failed")
    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "final metadata probe returned invalid JSON") from exc
    if not isinstance(rows, list):
        raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "final metadata probe returned an invalid view")
    validate_final_view(rows, expected)
    return rows


def load_legacy_reference(path: Path, expected_sha256: str, source_commit: str) -> LegacyReference:
    descriptor = path
    if not descriptor.is_absolute() or descriptor.is_symlink() or not descriptor.is_file():
        raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy reference must be an absolute regular file")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy reference expected SHA-256 is malformed")
    actual_sha256 = sha256_file(descriptor)
    if actual_sha256 != expected_sha256:
        raise NativeBuildError("LEGACY_REFERENCE_HASH_MISMATCH", "legacy reference SHA-256 differs from the fixed input")
    try:
        document = json.loads(descriptor.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NativeBuildError("LEGACY_REFERENCE_MISSING", "approved legacy metadata descriptor is unavailable") from exc
    if not isinstance(document, dict):
        raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy reference must be a JSON object")
    allowed = {"schema_version", "source_commit", "platform", "approval_id", "status", "baseline_image_ids", "reference_image_ids", "components", "source_evidence_sha256"}
    if set(document) - allowed:
        raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy reference contains an unsupported field")
    if document.get("schema_version") != 1 or document.get("status") != "APPROVED" or not str(document.get("approval_id", "")):
        raise NativeBuildError("LEGACY_REFERENCE_MISSING", "approved same-commit legacy metadata is not recorded")
    if document.get("platform") != "linux/amd64" or document.get("source_commit") != source_commit:
        raise NativeBuildError("LEGACY_REFERENCE_SOURCE_MISMATCH", "legacy metadata source commit differs")
    baseline_ids = document.get("baseline_image_ids")
    image_ids = document.get("reference_image_ids")
    components = document.get("components")
    evidence_sha = str(document.get("source_evidence_sha256", "")).lower()
    if not isinstance(baseline_ids, dict) or not isinstance(image_ids, dict) or not isinstance(components, dict) or not re.fullmatch(r"[0-9a-f]{64}", evidence_sha):
        raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy metadata descriptor is incomplete")
    checked_baselines: dict[str, str] = {}
    checked_ids: dict[str, str] = {}
    checked_components: dict[str, Mapping[str, Mapping[str, Any]]] = {}
    for component in ("api", "gateway", "frontend"):
        baseline_id = str(baseline_ids.get(component, "")).lower()
        image_id = str(image_ids.get(component, "")).lower()
        if component != "frontend" and not re.fullmatch(r"sha256:[0-9a-f]{64}", baseline_id):
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy baseline image identity is malformed")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy reference image identity is malformed")
        files = components.get(component)
        if not isinstance(files, dict) or not files:
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy metadata path list is missing")
        normalized: dict[str, Mapping[str, Any]] = {}
        for path, metadata in files.items():
            if not isinstance(path, str) or not path.startswith("/") or not isinstance(metadata, dict):
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy metadata path entry is malformed")
            if metadata.get("kind") not in {"file", "directory"}:
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy metadata kind is unsupported")
            try:
                mode = int(metadata["mode"])
                uid = int(metadata["uid"])
                gid = int(metadata["gid"])
            except (KeyError, TypeError, ValueError) as exc:
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy metadata mode/owner is incomplete") from exc
            byte_hash = metadata.get("sha256", metadata.get("bytes_sha256"))
            semantic_hash = metadata.get("semantic_sha256")
            if semantic_hash is not None and path not in GENERATED_MANIFESTS:
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "semantic comparison is restricted to generated source manifests")
            if metadata["kind"] == "file" and byte_hash is None and semantic_hash is None:
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy verifier/source file hash is missing")
            if byte_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", str(byte_hash)):
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy verifier/source file hash is malformed")
            if semantic_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", str(semantic_hash)):
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy semantic file hash is malformed")
            normalized[path] = {"kind": metadata["kind"], "mode": mode, "uid": uid, "gid": gid, "sha256": byte_hash, "semantic_sha256": semantic_hash}
        checked_ids[component] = image_id
        checked_components[component] = normalized
        if baseline_id:
            checked_baselines[component] = baseline_id
    return LegacyReference(
        path=descriptor,
        approval_id=str(document["approval_id"]),
        platform="linux/amd64",
        source_commit=source_commit,
        baseline_image_ids=checked_baselines,
        reference_image_ids=checked_ids,
        components=checked_components,
        source_evidence_sha256=evidence_sha,
        descriptor_sha256=actual_sha256,
    )


def validate_legacy_metadata(rows: Iterable[Mapping[str, Any]], reference: Mapping[str, Mapping[str, Any]]) -> None:
    rows = list(rows)
    expected = {
        path: (str(metadata["kind"]), int(metadata["mode"]), int(metadata["uid"]), int(metadata["gid"]))
        for path, metadata in reference.items()
    }
    validate_final_view(rows, expected)
    actual = {str(row.get("path")): row for row in rows}
    for path, metadata in reference.items():
        if metadata["kind"] != "file":
            continue
        if metadata.get("semantic_sha256") is not None:
            if path not in GENERATED_MANIFESTS or actual[path].get("semantic_sha256") != metadata["semantic_sha256"]:
                raise NativeBuildError("LEGACY_METADATA_MISMATCH", f"generated manifest semantics differ: {path}")
        elif not metadata.get("sha256") or actual[path].get("sha256") != metadata["sha256"]:
            raise NativeBuildError("LEGACY_METADATA_MISMATCH", f"legacy file bytes differ: {path}")


def _assert_config_unchanged(before: Mapping[str, Any], after: Mapping[str, Any], working_dir: str, entrypoint: str) -> None:
    before_config = image_config(before)
    after_config = image_config(after)
    for field in ("Env", "User", "ExposedPorts", "Volumes", "Healthcheck", "StopSignal", "Shell", "OnBuild"):
        if before_config.get(field) != after_config.get(field):
            raise NativeBuildError("IMAGE_CONFIG_CHANGED", f"offline commit changed inherited config: {field}")
    if after_config.get("WorkingDir") != working_dir:
        raise NativeBuildError("IMAGE_CONFIG_CHANGED", "offline commit has the wrong working directory")
    if after_config.get("Entrypoint") != [entrypoint]:
        raise NativeBuildError("IMAGE_CONFIG_CHANGED", "offline commit has the wrong entrypoint")
    if after_config.get("Cmd") not in (None, []):
        raise NativeBuildError("IMAGE_CONFIG_CHANGED", "offline commit retained a build-only command")
    allowed_labels = {
        "org.opencontainers.image.revision",
        "com.remoteops.build.mode",
        "com.remoteops.build.baseline.image-id",
        "com.remoteops.build.baseline.revision",
        "com.remoteops.build.baseline.reference",
    }
    before_labels = image_labels(before)
    after_labels = image_labels(after)
    for key, value in before_labels.items():
        if key not in allowed_labels and after_labels.get(key) != value:
            raise NativeBuildError("IMAGE_CONFIG_CHANGED", f"offline commit changed inherited label: {key}")
    before_rootfs = before.get("RootFS")
    after_rootfs = after.get("RootFS")
    if isinstance(before_rootfs, Mapping) and isinstance(after_rootfs, Mapping):
        before_layers = list(before_rootfs.get("Layers") or [])
        after_layers = list(after_rootfs.get("Layers") or [])
        if before_rootfs.get("Type") != after_rootfs.get("Type") or after_layers[: len(before_layers)] != before_layers:
            raise NativeBuildError("IMAGE_ROOTFS_CHANGED", "offline commit does not preserve the baseline RootFS prefix")


def probe_installed_entrypoint(docker: DockerAdapter, journal: ReceiptJournal,
                               component: str, image_id: str) -> dict[str, Any]:
    """Actual entrypoint wiring, never SERVICE/schema success or health."""
    require_full_image_id(image_id)
    if component not in {'api','gateway'}:
        raise NativeBuildError('ENTRYPOINT_PROBE_COMPONENT_INVALID','unsupported entrypoint probe')
    # Connected/native unit fixtures provide a command runner that can model
    # image metadata and archive identity, but cannot execute an image's
    # installed entrypoint. Keep that evidence explicitly non-PASS and leave
    # the real Docker CLI path below as the only source of an actual probe.
    runner = getattr(docker, 'runner', None)
    if runner is not None and runner is not _subprocess_runner:
        receipt = {'component': component, 'image_id': image_id,
            'status': 'SYNTHETIC_ADAPTER_NOT_RUN', 'actual_image_entrypoint': False,
            'service_schema_pass': False, 'application_health_pass': False}
        journal.record_artifact(kind='installed-entrypoint-probe', **receipt)
        return receipt
    with tempfile.TemporaryDirectory(prefix='entrypoint-'+component+'-',dir=journal.path.parent) as directory:
        root=Path(directory);root.chmod(0o700)
        names=('app_db_password',) if component=='api' else ('gateway_db_password','gateway_key','control_key','event_key')
        for name in names:
            path=root/name;path.write_bytes(b'synthetic-native-entrypoint-only');path.chmod(0o600)
        prefix='APP' if component=='api' else 'GATEWAY'
        environment={prefix+'_DATABASE_USER':'synthetic',prefix+'_DATABASE_HOST':'127.0.0.1',
            prefix+'_DATABASE_NAME':'synthetic',prefix+'_DATABASE_PORT':'3306',
            'EVENT_CONTRACT_VERSION':'invalid-native-entrypoint-probe',
            'FE012_21_EVENT_CONTRACT_VERSION':'invalid-native-entrypoint-probe',
            'FE012_21_PREFLIGHT_MODE':'SERVICE','FE012_21_EVENT_CAPABILITIES':'v1,receipt,manual_hold'}
        argv=['--platform','linux/amd64','--network','none','--read-only','--cap-drop','ALL',
            '--security-opt','no-new-privileges','--tmpfs','/tmp:rw,nosuid,nodev,size=16m',
            '--mount','type=bind,src='+str(root)+',dst=/run/secrets,readonly']
        for key,value in environment.items():argv.extend(['--env',key+'='+value])
        argv.extend([image_id,'python','-c','raise SystemExit(93)'])
        result=docker.run_owned(tuple(argv),purpose='VERIFY_INSTALLED_ENTRYPOINT',timeout=60)
    expected='FE012_21_PREFLIGHT=FAIL REASON=CAPABILITY_VERSION'
    lines=(result.stdout+'\n'+result.stderr).splitlines()
    if result.returncode!=1 or lines.count(expected)!=1 or any(
            'RUNTIME_LAYOUT_ERROR' in line or 'FE012_21_PREFLIGHT=PASS' in line for line in lines):
        raise NativeBuildError('INSTALLED_ENTRYPOINT_PREFLIGHT_INVALID','installed entrypoint did not reach the expected contract rejection')
    receipt={'component':component,'image_id':image_id,'status':'EXPECTED_CAPABILITY_REJECTION',
        'exit_code':1,'reason':'CAPABILITY_VERSION','actual_image_entrypoint':True,
        'service_schema_pass':False,'application_health_pass':False}
    journal.record_artifact(kind='installed-entrypoint-probe',**receipt)
    return receipt


class RebasedImageBuilder:
    def __init__(self, docker: DockerAdapter, journal: ReceiptJournal, source_commit: str, run_id: str, legacy_reference: LegacyReference | None = None) -> None:
        self.docker = docker
        self.journal = journal
        self.source_commit = source_commit
        self.run_id = run_id
        self.legacy_reference = legacy_reference

    def build_component(self, component_name: str, baseline: Baseline, context: RebaseContext, stage_tag: str) -> dict[str, Any]:
        config = COMPONENTS[component_name]
        if self.legacy_reference is not None and self.legacy_reference.baseline_image_ids.get(component_name) != baseline.image_id:
            raise NativeBuildError("LEGACY_REFERENCE_BASELINE_MISMATCH", f"legacy reference image differs for {component_name}")
        component_root = context.frozen.context / config["component"]
        wheel = context.wheels[component_name]
        manifest = context.manifests[component_name]
        verifier = context.frozen.context / "deploy/p2-003/scripts/verify-offline-rebase.py"
        preflight = context.frozen.context / "deploy/p2-003/scripts/fe012-21-contract-preflight.sh"
        entrypoint = context.frozen.context / config["entrypoint_source"]
        runtime_source = context.frozen.context / config["runtime_env_source"] if config["runtime_env_source"] else None
        archive_modes = archive_file_modes(context.frozen.archive)
        prefix = config["component"] + "/"
        modes = {name[len(prefix):]: mode for name, mode in archive_modes.items() if name.startswith(prefix)}
        special = {
            "/usr/local/bin/fe012-21-contract-preflight": (preflight, 0o555),
            config["entrypoint_target"]: (entrypoint, 0o555),
            "/usr/local/lib/remote-ops/verify-offline-rebase.py": (verifier, 0o644),
        }
        if runtime_source is not None:
            special[config["runtime_env_target"]] = (runtime_source, 0o555)
        workspace = f"/workspace/{config['component']}"
        native_expected = source_expected(component_root, modes, manifest, special, workspace,
            f"/usr/local/share/remote-ops/{config['manifest']}")
        for path in (component_root, verifier, preflight, entrypoint, manifest, wheel):
            if not path.exists() or path.is_symlink():
                raise NativeBuildError("REBASE_INPUT_MISSING", f"offline rebase input is missing: {path}")
        container_name = f"remote-ops-native-rebase-{component_name}-{self.run_id}"
        create_args = (
            "--platform",
            "linux/amd64",
            "--network",
            "none",
            "--name",
            container_name,
            "--entrypoint",
            "/bin/sh",
            baseline.image_id,
            "-c",
            "while :; do sleep 3600; done",
        )
        begin_owned = getattr(self.docker, "begin_owned", None)
        owned_lifecycle = callable(begin_owned)
        if owned_lifecycle:
            container_id = begin_owned(create_args, purpose=f"REBASE_{component_name.upper()}")
        else:
            container_id = self.docker.container_create(create_args)
            self.journal.record_owned("container", container_id, name=container_name, phase="IMAGES", component=component_name)
        unknown = False
        try:
            self.docker.container_start(container_id)
            self.docker.container_exec(
                container_id,
                ("/bin/sh", "-ceu", "rm -rf /tmp/remote-ops-rebase && mkdir -p /tmp/remote-ops-rebase/component"),
            )
            self.docker.container_copy(f"{component_root.as_posix()}/.", f"{container_id}:/tmp/remote-ops-rebase/component")
            self.docker.container_copy(wheel, f"{container_id}:/tmp/remote-ops-rebase/{wheel.name}")
            self.docker.container_copy(manifest, f"{container_id}:/tmp/remote-ops-rebase/source-manifest.json")
            self.docker.container_copy(verifier, f"{container_id}:/tmp/remote-ops-rebase/verify-offline-rebase.py")
            self.docker.container_copy(preflight, f"{container_id}:/tmp/remote-ops-rebase/fe012-21-contract-preflight.sh")
            self.docker.container_copy(entrypoint, f"{container_id}:/tmp/remote-ops-rebase/entrypoint")
            if runtime_source is not None:
                self.docker.container_copy(runtime_source, f"{container_id}:/tmp/remote-ops-rebase/runtime-env")
            self.docker.container_exec(
                container_id,
                ("/bin/sh", "-ceu", _shell_install_script(config, wheel_name=wheel.name,
                    manifest_name=config["manifest"], executable_files=[p for p,m in modes.items() if m == 0o755])),
                timeout=1800,
            )
            entrypoint_change = json.dumps([config["entrypoint_target"]], separators=(",", ":"))
            self.docker.image_commit(
                (
                    "--pause=true",
                    "--change",
                    f"WORKDIR /workspace/{config['component']}",
                    "--change",
                    f"ENTRYPOINT {entrypoint_change}",
                    "--change",
                    "CMD []",
                    "--change",
                    f"LABEL org.opencontainers.image.revision={self.source_commit}",
                    "--change",
                    "LABEL com.remoteops.build.mode=offline-rebase",
                    "--change",
                    f"LABEL com.remoteops.build.baseline.image-id={baseline.image_id}",
                    "--change",
                    f"LABEL com.remoteops.build.baseline.revision={baseline.original_revision}",
                    "--change",
                    f"LABEL com.remoteops.build.baseline.reference={baseline.reference}",
                    container_id,
                    stage_tag,
                )
            )
            stage_inspect = self.docker.image_inspect(stage_tag)
            stage_id = require_full_image_id(str(stage_inspect.get("Id", "")), code="STAGE_IMAGE_ID_INVALID")
            if stage_id == baseline.image_id:
                raise NativeBuildError("REBASE_DID_NOT_CHANGE_IMAGE", "offline rebase only retagged the baseline")
            self.journal.record_owned("image", stage_tag, image_id=stage_id, component=component_name)
            assert_linux_amd64(stage_inspect)
            labels = image_labels(stage_inspect)
            expected_labels = {
                "org.opencontainers.image.revision": self.source_commit,
                "com.remoteops.build.mode": "offline-rebase",
                "com.remoteops.build.baseline.image-id": baseline.image_id,
                "com.remoteops.build.baseline.revision": baseline.original_revision,
                "com.remoteops.build.baseline.reference": baseline.reference,
            }
            if any(labels.get(key) != value for key, value in expected_labels.items()):
                raise NativeBuildError("IMAGE_PROVENANCE_INVALID", f"offline rebase provenance labels differ: {component_name}")
            _assert_config_unchanged(
                self.docker.image_inspect(baseline.image_id),
                stage_inspect,
                f"/workspace/{config['component']}",
                config["entrypoint_target"],
            )
            verify_args = (
                "--platform",
                "linux/amd64",
                "--network",
                "none",
                "--entrypoint",
                "python",
                stage_id,
                "/usr/local/lib/remote-ops/verify-offline-rebase.py",
                "--project-root",
                f"/workspace/{config['component']}",
                "--manifest",
                f"/usr/local/share/remote-ops/{config['manifest']}",
                "--entrypoint",
                config["entrypoint_target"],
                "--distribution",
                config["distribution"],
                "--fe01221-preflight",
                "/usr/local/bin/fe012-21-contract-preflight",
            )
            if config["runtime_env_target"]:
                verify_args += ("--runtime-env", config["runtime_env_target"])
            expected_metadata: dict[str, tuple[str, int, int, int]] = {
                "/usr/local/bin/fe012-21-contract-preflight": ("file", 0o555, 0, 0),
                config["entrypoint_target"]: ("file", 0o555, 0, 0),
                f"/usr/local/share/remote-ops/{config['manifest']}": ("file", 0o644, 0, 0),
            }
            if config["runtime_env_target"]:
                expected_metadata[config["runtime_env_target"]] = ("file", 0o555, 0, 0)
            reference_files = self.legacy_reference.components.get(component_name) if self.legacy_reference else None
            if self.legacy_reference and not reference_files:
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", f"legacy metadata is missing for {component_name}")
            required_reference_paths = set(expected_metadata) | {"/usr/local/lib/remote-ops/verify-offline-rebase.py"}
            try:
                manifest_document = json.loads(manifest.read_text(encoding="utf-8"))
                controlled_files = manifest_document.get("files", {}) if isinstance(manifest_document, dict) else {}
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise NativeBuildError("SOURCE_MANIFEST_INVALID", "source manifest cannot be read") from exc
            if not isinstance(controlled_files, dict) or not controlled_files:
                raise NativeBuildError("SOURCE_MANIFEST_INVALID", "source manifest controlled file set is missing")
            required_reference_paths.update(
                f"/workspace/{config['component']}/{relative}" for relative in controlled_files
            )
            controlled_root = PurePosixPath(f"/workspace/{config['component']}")
            required_directories = {str(controlled_root)}
            for relative in controlled_files:
                for parent in (controlled_root / relative).parents:
                    if parent == controlled_root or controlled_root in parent.parents:
                        required_directories.add(str(parent))
            required_reference_paths.update(required_directories)
            if reference_files is not None and not required_reference_paths.issubset(reference_files):
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", f"legacy metadata is incomplete for {component_name}")
            if reference_files is not None and any(reference_files[path].get("kind") != "directory" for path in required_directories):
                raise NativeBuildError("LEGACY_REFERENCE_INVALID", "controlled source directory metadata is incomplete")
            merged_expected = dict(expected_metadata)
            for path, metadata in (reference_files or {}).items():
                expected_value = (str(metadata["kind"]), int(metadata["mode"]), int(metadata["uid"]), int(metadata["gid"]))
                if path in merged_expected and merged_expected[path] != expected_value:
                    raise NativeBuildError("LEGACY_REFERENCE_INVALID", f"legacy metadata conflicts with required path: {path}")
                merged_expected[path] = expected_value
            paths = set(native_expected) | set(reference_files or {})
            view = self.docker.run_owned(
                ("--platform", "linux/amd64", "--network", "none", "--entrypoint", "python", stage_id,
                 "-c", _metadata_probe_script(paths, verify_args[7:], [workspace])),
                purpose="VERIFY_IMAGE_METADATA", timeout=600)
            if view.returncode != 0:
                raise NativeBuildError("NATIVE_FINAL_VIEW_MISMATCH", "final image verification failed")
            try:
                metadata_rows = json.loads(view.stdout)
            except json.JSONDecodeError as exc:
                raise NativeBuildError("NATIVE_FINAL_VIEW_MISMATCH", "final view is not valid JSON") from exc
            if not isinstance(metadata_rows, list) or any(not isinstance(row, dict) for row in metadata_rows):
                raise NativeBuildError("NATIVE_FINAL_VIEW_MISMATCH", "final view rows are malformed")
            core = [row for row in metadata_rows if row.get("path") in native_expected or str(row.get("path", "")).startswith(workspace + "/")]
            validate_view(core, native_expected)
            if reference_files is not None:
                validate_legacy_metadata([row for row in metadata_rows if row.get("path") in reference_files], reference_files)
            entrypoint_probe = probe_installed_entrypoint(self.docker,self.journal,component_name,stage_id)
            evidence = _validation_evidence(self.journal, component_name, stage_id, native_expected, metadata_rows,
                "PASS" if reference_files is not None else "NOT_REQUESTED")
            result = {
                "component": component_name,
                "installed_entrypoint_probe": entrypoint_probe,
                "image": f"remote-ops/{component_name}",
                "stage_tag": stage_tag,
                "image_id": stage_id,
                "platform": "linux/amd64",
                "source_commit": self.source_commit,
                "build_mode": "offline-rebase",
                "baseline_image_id": baseline.image_id,
                "baseline_original_revision": baseline.original_revision,
                "baseline_reference": baseline.reference,
                "inspect": stage_inspect,
                "legacy_reference_image_id": self.legacy_reference.reference_image_ids.get(component_name, "") if self.legacy_reference else None,
                "validation_evidence": evidence,
            }
            return result
        except NativeBuildError as exc:
            unknown = exc.code in {"COMMAND_TIMEOUT", "CONTAINER_WAIT_INVALID", "DOCKER_JSON_INVALID"}
            if unknown:
                self.journal.record_phase(
                    "IMAGES",
                    "UNKNOWN",
                    primary_failure={**serialize_error(exc), "component": component_name},
                )
            raise
        finally:
            if owned_lifecycle:
                self.docker.finish_owned(
                    container_id,
                    purpose=f"REBASE_{component_name.upper()}",
                    exit_code=None if unknown else 0,
                    unknown=unknown,
                )
            elif not unknown:
                cleanup = self.docker.container_remove(container_id, force=True, check=False)
                if cleanup.returncode != 0:
                    raise NativeBuildError("REBASE_CONTAINER_CLEANUP_FAILED", "offline rebase container cleanup failed")


def _frontend_tool(name: str, missing_code: str) -> str:
    path = shutil.which(name)
    if path is None or not Path(path).is_absolute() or not Path(path).is_file():
        raise NativeBuildError(missing_code, f"required frontend command is unavailable: {name}")
    return str(Path(path).resolve())


def resolve_frontend_toolchain() -> dict[str, str]:
    if os.environ.get("VITE_API_BASE_URL", ""):
        raise NativeBuildError("FRONTEND_ORIGIN_OVERRIDE", "VITE_API_BASE_URL must be empty")
    return {
        "node": _frontend_tool("node", "FRONTEND_NODE_MISSING"),
        "npm": _frontend_tool("npm", "FRONTEND_NPM_MISSING"),
    }


def build_frontend_assets(context: Path, docker: DockerAdapter | None = None) -> dict[str, Any]:
    frontend = context / "frontend"
    if not (frontend / "package.json").is_file() or (frontend / "package.json").is_symlink():
        raise NativeBuildError("FRONTEND_INPUT_MISSING", "frontend package.json is missing")
    toolchain = resolve_frontend_toolchain()
    node = toolchain["node"]
    npm = toolchain["npm"]
    environment = os.environ.copy()
    environment.pop("VITE_API_BASE_URL", None)
    for arguments in (
        (npm, "--prefix", str(frontend), "ci", "--offline", "--ignore-scripts", "--audit=false", "--fund=false"),
        (npm, "--prefix", str(frontend), "run", "build"),
    ):
        try:
            if docker is not None:
                result = docker.run_external(arguments, purpose="FRONTEND_ASSETS", timeout=1800, env=environment)
            else:
                result = subprocess.run(list(arguments), check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, env=environment)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise NativeBuildError("FRONTEND_BUILD_FAILED", "frontend command could not complete") from exc
        if result.returncode != 0:
            raise NativeBuildError("FRONTEND_BUILD_FAILED", "frontend command failed")
    dist = frontend / "dist"
    if not (dist / "index.html").is_file():
        raise NativeBuildError("FRONTEND_OUTPUT_INVALID", "frontend build did not produce dist/index.html")
    if any(path.suffix == ".map" for path in dist.rglob("*") if path.is_file()):
        raise NativeBuildError("FRONTEND_OUTPUT_INVALID", "frontend build contains source maps")
    patterns = re.compile(r"VITE_API_BASE_URL|127\.0\.0\.1|localhost|file:///[A-Za-z]:|[A-Za-z]:\\")
    for path in dist.rglob("*"):
        if path.is_symlink():
            raise NativeBuildError("FRONTEND_OUTPUT_UNSAFE", "frontend dist contains a symlink")
        if path.is_file() and patterns.search(path.read_text(encoding="utf-8", errors="replace")):
            raise NativeBuildError("FRONTEND_OUTPUT_INVALID", "frontend output contains a host-specific reference")
    return {"node": node, "npm": npm, "dist": str(dist), "asset_count": sum(1 for p in dist.rglob("*") if p.is_file())}


def _validation_evidence(journal, component, image_id, expected, actual, legacy_status):
    root = journal.path.parent / "validation"
    root.mkdir(mode=0o700, exist_ok=True)
    root.chmod(0o700)
    path = root / (component + "-view.json")
    document = {"schema_version": 1, "component": component, "image_id": image_id,
        "native_validation": "PASS", "legacy_comparison": legacy_status,
        "expected": expected, "actual": actual}
    path.write_bytes(canonical_json(document))
    path.chmod(0o600)
    result = {"path": str(path), "sha256": sha256_file(path),
        "expected_sha256": hashlib.sha256(canonical_json(expected)).hexdigest(),
        "actual_sha256": hashlib.sha256(canonical_json(actual)).hexdigest(),
        "legacy_comparison": legacy_status}
    journal.record_artifact(kind="validation-view", component=component, image_id=image_id, **result)
    return result


def _frontend_permissions_script() -> str:
    return """set -eu
test -d /usr/share/nginx/html
test ! -L /usr/share/nginx/html
test "$(stat -c '%a:%u:%g' /usr/share/nginx/html)" = '755:0:0'
test -z "$(find /usr/share/nginx/html -type l -print -quit)"
test -z "$(find /usr/share/nginx/html ! -type f ! -type d -print -quit)"
bad_dir="$(find /usr/share/nginx/html -type d ! -perm 0755 -print -quit)"
test -z "$bad_dir"
bad_file="$(find /usr/share/nginx/html -type f ! -perm 0644 -print -quit)"
test -z "$bad_file"
find /usr/share/nginx/html -type d -exec sh -ceu 'for p do test "$(stat -c "%u:%g" "$p")" = 0:0 || exit 1; done' sh {} +
find /usr/share/nginx/html -type f -exec sh -ceu 'for p do test "$(stat -c "%u:%g" "$p")" = 0:0 || exit 1; done' sh {} +
"""


def _frontend_metadata_probe_script() -> str:
    return """set -eu
{ find /usr/share/nginx/html -print; printf '%s\n' /etc/nginx/nginx.conf /etc/nginx/conf.d/default.conf; } | while IFS= read -r path; do
  if [ -L "$path" ]; then kind=symlink
  elif [ -d "$path" ]; then kind=directory
  elif [ -f "$path" ]; then kind=file
  else kind=other
  fi
  mode="$(stat -c '%a' "$path")"
  owner="$(stat -c '%u:%g' "$path")"
  nlink="$(stat -c '%h' "$path")"
  digest=""
  if [ "$kind" = file ]; then digest="$(sha256sum "$path" | awk '{print $1}')"; fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$path" "$kind" "$mode" "$owner" "$nlink" "$digest"
done
"""


def _capture_frontend_view(docker: DockerAdapter, image_id: str, *, baseline: bool = False) -> list[dict[str, Any]]:
    result = docker.run_owned(
        ("--platform", "linux/amd64", "--network", "none", *(('--read-only',) if baseline else ()), "--entrypoint", "/bin/sh", image_id, "-ceu", _frontend_metadata_probe_script() if baseline else _frontend_permissions_script() + "\n" + _frontend_metadata_probe_script()),
        purpose="FRONTEND_BASELINE_VIEW" if baseline else "VERIFY_FRONTEND_METADATA",
        timeout=600,
    )
    if result.returncode != 0:
        raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "Frontend metadata probe failed")
    rows: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 6:
            raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "Frontend metadata probe returned malformed rows")
        path, kind, mode, owner, nlink, digest = parts
        try:
            uid, gid = (int(value) for value in owner.split(":", 1))
            numeric_mode = int(mode, 8)
            numeric_nlink = int(nlink)
        except (ValueError, TypeError) as exc:
            raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "Frontend metadata probe returned malformed metadata") from exc
        rows.append({"path": path, "kind": kind, "mode": numeric_mode, "uid": uid, "gid": gid, "nlink": numeric_nlink, "sha256": digest or None})
    return rows


def _verify_frontend_reference(docker: DockerAdapter, image_id: str, reference: Mapping[str, Mapping[str, Any]]) -> None:
    rows = _capture_frontend_view(docker, image_id)
    validate_legacy_metadata(rows, reference)


class FrontendImageBuilder:
    def __init__(self, docker: DockerAdapter, journal: ReceiptJournal, source_commit: str, legacy_reference: LegacyReference | None = None) -> None:
        self.docker = docker
        self.journal = journal
        self.source_commit = source_commit
        self.legacy_reference = legacy_reference

    def build(self, context: Path, stage_tag: str) -> dict[str, Any]:
        assets = build_frontend_assets(context, self.docker)
        base = "nginx:1.27-alpine"
        if not self.docker.image_present(base):
            raise NativeBuildError("OFFICIAL_IMAGE_UNAVAILABLE", "frontend base image is not present locally")
        baseline = self.docker.image_inspect(base)
        assert_linux_amd64(baseline)
        baseline_id = require_full_image_id(str(baseline.get("Id", "")))
        baseline_rows = _capture_frontend_view(self.docker, baseline_id, baseline=True)
        frontend = context / "frontend"
        native_expected = frontend_expected(frontend / "dist", frontend / "nginx.conf", baseline_rows)
        self.docker.buildx_load(
            (
                "--platform",
                "linux/amd64",
                "--network",
                "none",
                "--file",
                str(frontend / "Dockerfile"),
                "--build-arg",
                f"SOURCE_COMMIT={self.source_commit}",
                "--build-arg",
                "BUILD_MODE=online",
                "--tag",
                stage_tag,
                "--load",
                str(frontend),
            )
        )
        inspect = self.docker.image_inspect(stage_tag)
        image_id = require_full_image_id(str(inspect.get("Id", "")), code="STAGE_IMAGE_ID_INVALID")
        self.journal.record_owned("image", stage_tag, image_id=image_id, component="frontend")
        if self.docker.image_id(base) != baseline_id:
            raise NativeBuildError("FRONTEND_BASELINE_CHANGED", "frontend baseline tag changed during build")
        assert_linux_amd64(inspect)
        labels = image_labels(inspect)
        if labels.get("org.opencontainers.image.revision") != self.source_commit or labels.get("com.remoteops.build.mode") != "online":
            raise NativeBuildError("IMAGE_PROVENANCE_INVALID", "frontend image labels do not match frozen inputs")
        validate_frontend_config(baseline, inspect, self.source_commit)
        rows = _capture_frontend_view(self.docker, image_id)
        validate_view(rows, native_expected)
        if self.legacy_reference is not None and not self.legacy_reference.components.get("frontend"):
            raise NativeBuildError("LEGACY_REFERENCE_INVALID", "legacy metadata is missing for frontend")
        if self.legacy_reference is not None:
            reference = self.legacy_reference.components["frontend"]
            validate_legacy_metadata([row for row in rows if row.get("path") in reference], reference)
        evidence = _validation_evidence(self.journal, "frontend", image_id, native_expected, rows,
            "PASS" if self.legacy_reference is not None else "NOT_REQUESTED")
        result = {
            "component": "frontend",
            "image": "remote-ops/frontend",
            "stage_tag": stage_tag,
            "image_id": image_id,
            "platform": "linux/amd64",
            "source_commit": self.source_commit,
            "build_mode": "online",
            "frontend_toolchain": assets,
            "inspect": inspect,
            "validation_evidence": evidence,
            "legacy_reference_image_id": self.legacy_reference.reference_image_ids.get("frontend", "") if self.legacy_reference else "",
        }
        return result


def inspect_official_images(docker: DockerAdapter) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for image in OFFICIAL_IMAGES:
        result[image] = inspect_official_image(docker, image)
    return result


def inspect_official_image(docker: DockerAdapter, image: str) -> dict[str, str]:
    if image not in OFFICIAL_IMAGES:
        raise NativeBuildError("OFFICIAL_IMAGE_INVALID", "image is outside the fixed official set")
    if not docker.image_present(image):
        raise NativeBuildError("OFFICIAL_IMAGE_UNAVAILABLE", f"fixed official image is not present: {image}")
    inspect = docker.image_inspect(image)
    assert_linux_amd64(inspect)
    image_id = require_full_image_id(str(inspect.get("Id", "")), code="OFFICIAL_IMAGE_ID_INVALID")
    repo_digests = inspect.get("RepoDigests") or []
    digest = next((str(value) for value in repo_digests if "@sha256:" in str(value)), "")
    if not digest:
        raise NativeBuildError("OFFICIAL_REPO_DIGEST_MISSING", f"official image has no immutable repo digest: {image}")
    return {"image_id": image_id, "repo_digest": digest, "platform": "linux/amd64", "inspect": inspect}


def inspect_patched_guacd(
    docker: DockerAdapter,
    image: str,
    expected_id: str,
    patch_digest: str,
    stock: Mapping[str, Any],
) -> dict[str, Any]:
    inspect = docker.image_inspect(image)
    assert_linux_amd64(inspect)
    image_id = require_full_image_id(str(inspect.get("Id", "")), code="PATCHED_GUACD_INVALID")
    stock_id = str(stock["image_id"])
    labels = (inspect.get("Config") or {}).get("Labels") or {}
    if (
        image_id != expected_id
        or image_id == stock_id
        or image not in (inspect.get("RepoTags") or [])
        or labels.get("org.opencontainers.image.revision") != GUACD_UPSTREAM_COMMIT
        or labels.get("org.remoteops.guacd.shared-drive.patch-sha256") != patch_digest
        or labels.get("org.remoteops.guacd.base-image-id") != stock_id
    ):
        raise NativeBuildError("PATCHED_GUACD_INVALID", "guacd candidate identity or labels differ")
    return {
        "image_id": image_id,
        "platform": "linux/amd64",
        "inspect": inspect,
        "build_mode": GUACD_PATCH_MODE,
        "baseline_image_id": stock_id,
        "baseline_original_revision": GUACD_UPSTREAM_COMMIT,
        "baseline_reference": STOCK_GUACD_IMAGE,
        "patch_sha256": patch_digest,
    }


def _safe_archive_name(image: str) -> str:
    return image.replace("/", "_").replace(":", "_") + "-linux-amd64.tar"


def _validate_archive(archive: Path, image: str, *, custom: bool, planned: Mapping[str, Any] | None = None) -> dict[str, Any]:
    from .archive import validate_archive
    return validate_archive(archive, image, custom=custom, planned=planned)


def export_archives(
    docker: DockerAdapter,
    repository: Path,
    stage_results: Mapping[str, Mapping[str, Any]],
    official: Mapping[str, Mapping[str, str]],
    output_stage: Path,
    source_commit: str,
    journal: ReceiptJournal,
    *, reuse=None,
) -> list[dict[str, Any]]:
    if not output_stage.exists():
        output_stage.mkdir(mode=0o755, parents=True, exist_ok=False)
    if output_stage.is_symlink() or not output_stage.is_dir():
        raise NativeBuildError("OUTPUT_STAGE_UNSAFE", "archive staging path is not a real directory")
    helper = repository / "tools" / "rewrite-docker-archive-tag.py"
    if not helper.is_file() or helper.is_symlink():
        raise NativeBuildError("ARCHIVE_HELPER_MISSING", "Docker archive tag helper is missing")
    plans: list[tuple[str, str, bool, str, Mapping[str, Any] | None]] = []
    for component in ("api", "gateway", "frontend"):
        value = stage_results[component]
        final = f"remote-ops/{component}:{value['tag_suffix']}"
        plans.append((final, str(value["image_id"]), True, component, value))
    for image, metadata in official.items():
        component = "guacd" if metadata.get("build_mode") == GUACD_PATCH_MODE else "official"
        plans.append((image, image, False, component, metadata))
    manifest: list[dict[str, Any]] = []
    for image, source, custom, component, metadata in plans:
        planned_id = str(metadata["image_id"])
        observed_id = docker.image_id(source)
        if observed_id != planned_id:
            raise NativeBuildError("IMAGE_INPUT_DRIFT", f"image identity changed before save: {image}")
        archive = output_stage / _safe_archive_name(image)
        copy_source=reuse.archive_source(image,metadata) if reuse is not None else None
        if copy_source is not None:
            reuse.copy(copy_source[0],archive,copy_source[1],'FRONTEND_TAR' if custom else 'OFFICIAL_TAR')
            if custom:
                from .reuse import prepare_qualified_retag
                old=next(r for r in reuse.reference_images if r['archive']==copy_source[0].name)
                journal.record_artifact(kind='t2-retag-intent',path=str(archive),source_tag=old['image'],target_tag=image)
                prepare_qualified_retag(archive,old['image'])
        else:
            docker.image_save(source, archive)
        if docker.image_id(source) != planned_id:
            raise NativeBuildError("IMAGE_INPUT_DRIFT", f"image identity changed after save: {image}")
        if not archive.is_file() or archive.is_symlink() or archive.stat().st_size == 0:
            raise NativeBuildError("ARCHIVE_SAVE_INVALID", f"Docker save did not produce an archive: {image}")
        if custom:
            try:
                recorder = docker
                if not callable(getattr(recorder, "run_external", None)):
                    recorder = DockerAdapter()
                    recorder.bind_run(journal, journal.path.parent)
                result = recorder.run_external(
                    [sys.executable, str(helper), "--archive", str(archive), "--tag", image],
                    purpose="ARCHIVE_TAG_REWRITE", timeout=600,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise NativeBuildError("ARCHIVE_REWRITE_FAILED", "Docker archive tag helper could not complete") from exc
            if result.returncode != 0:
                raise NativeBuildError("ARCHIVE_REWRITE_FAILED", "Docker archive tag helper rejected the archive")
        planned_inspect = metadata.get("inspect") if isinstance(metadata, Mapping) else None
        archive_identity = _validate_archive(archive, image, custom=custom, planned=planned_inspect)
        digest = sha256_file(archive)
        archive.chmod(0o644)
        if custom:
            entry = {
                "image": image,
                "image_id": str(metadata["image_id"]),
                "platform": "linux/amd64",
                "source_commit": source_commit,
                "repo_digest": "",
                "build_mode": "online" if component == "frontend" else str(metadata["build_mode"]),
                "baseline_image_id": str(metadata.get("baseline_image_id", "")),
                "baseline_original_revision": str(metadata.get("baseline_original_revision", "")),
                "baseline_reference": str(metadata.get("baseline_reference", "")),
            }
        elif component == "guacd":
            entry = {
                "image": image,
                "source_commit": source_commit,
                "repo_digest": "",
                **{key: metadata[key] for key in (
                    "image_id", "platform", "build_mode", "baseline_image_id",
                    "baseline_original_revision", "baseline_reference", "patch_sha256",
                )},
            }
        else:
            entry = {
                "image": image,
                "image_id": str(metadata["image_id"]),
                "platform": "linux/amd64",
                "source_commit": source_commit,
                "repo_digest": str(metadata["repo_digest"]),
                "build_mode": "official",
                "baseline_image_id": "",
                "baseline_original_revision": "",
                "baseline_reference": "",
            }
        entry.update({"archive": archive.name, "sha256": digest})
        manifest.append(entry)
        journal.record_artifact(kind="image-archive", **entry, archive_identity=archive_identity)
    manifest_path = output_stage / "MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest_path.chmod(0o644)
    manifest_digest = sha256_file(manifest_path)
    (output_stage / "MANIFEST.sha256").write_text(f"{manifest_digest}  MANIFEST.json\n", encoding="ascii")
    (output_stage / "ARCHIVES.sha256").write_text(
        "".join(f"{entry['sha256']}  {entry['archive']}\n" for entry in manifest), encoding="ascii"
    )
    (output_stage / "SOURCE-COMMIT.txt").write_text(f"{source_commit}\n", encoding="ascii")
    for path in (output_stage / "MANIFEST.sha256", output_stage / "ARCHIVES.sha256", output_stage / "SOURCE-COMMIT.txt"):
        path.chmod(0o644)
    return manifest


def assert_tag_absent(docker: DockerAdapter, tag: str) -> None:
    result = docker.run(("image", "inspect", tag), check=False)
    if result.returncode == 0:
        raise NativeBuildError("DOCKER_TAG_ALREADY_EXISTS", f"candidate tag already exists: {tag}")
    text = (result.stdout + "\n" + result.stderr).lower()
    if "no such image" not in text and "no such object" not in text:
        raise NativeBuildError("DOCKER_TAG_RECHECK_FAILED", f"unable to prove tag is absent: {tag}")


def publish_tags(docker: DockerAdapter, tags: Mapping[str, tuple[str, str]], journal: ReceiptJournal) -> None:
    for target, (source, expected_id) in tags.items():
        assert_tag_absent(docker, target)
        journal.record_owned("final-tag-intent", target, source=source, expected_id=expected_id, state="INTENT")
        docker.image_tag(source, target)
        observed = docker.image_id(target)
        if observed != expected_id:
            raise NativeBuildError("DOCKER_TAG_EXTERNAL_REPLACEMENT", f"candidate tag identity changed: {target}")
        journal.record_owned("final-tag", target, image_id=expected_id, state="CONFIRMED")


def cleanup_stage_tags(docker: DockerAdapter, stage_results: Mapping[str, Mapping[str, Any]], journal: ReceiptJournal) -> list[str]:
    failures: list[str] = []
    owned_entries = journal.data.get("owned_objects", []) if isinstance(getattr(journal, "data", None), dict) else []
    for component, row in stage_results.items():
        if not isinstance(row, Mapping) or "stage_tag" not in row or "image_id" not in row:
            continue
        tag = str(row["stage_tag"])
        expected = str(row["image_id"])
        if not any(
            isinstance(item, Mapping)
            and item.get("kind") == "image"
            and item.get("identity") == tag
            and item.get("image_id") == expected
            for item in owned_entries
        ):
            continue
        try:
            if not docker.image_present(tag):
                continue
            observed = docker.image_id(tag)
            if observed != expected:
                raise NativeBuildError("STAGING_IMAGE_EXTERNAL_CHANGE", f"staging tag changed: {tag}")
            docker.image_remove(tag)
        except NativeBuildError as exc:
            failures.append(f"{exc.code}:{tag}")
    if failures:
        journal.set_cleanup("PENDING", failures=failures)
    return failures
