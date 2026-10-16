"""Use the bound active material's original fixed-source verifier.

The target helper closure must not be imposed retroactively on an old source.
Only a registry SourceIdentity with its immutable material digest can use this.
"""

from __future__ import annotations
import ast
import json
import re
import subprocess
import sys
import tempfile
import uuid
import stat
from pathlib import Path
from types import SimpleNamespace
from .core import ReleaseError, canonical_bytes, read_ordinary, sha256
from .layout import resolve_layout


def verify_native_enable_capture(bound, binding_path, parent_path, parent_sha256):
    """Consume the exact native child evidence, never infer a missing effect."""
    from .application import _trusted_directory
    from .core import read_private_json
    from .locks import DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH

    def reject():
        raise ReleaseError("ENABLE_FORWARD_NATIVE_UNCONFIRMED")

    try:
        directory = Path("/var/lib/remote-ops/native-control-captures") / bound["native_invocation_id"]
        _trusted_directory(directory)
        if directory.stat().st_mode & 0o777 != 0o700:
            reject()
        result = read_private_json(directory / "native-return.json")
        script = Path(bound["controller_root"]) / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
        expected = {"contract": "C2_NATIVE_CAPTURE_CHAIN_V1", "actual_script_path": str(script),
                    "actual_script_sha256": bound["native_script_sha256"],
                    "binding_path": str(binding_path), "binding_sha256": sha256(read_ordinary(Path(binding_path), private=True)),
                    "controller_source": bound["controller_source"], "operation_id": bound["operation_id"],
                    "plan_sha256": bound["plan_sha256"], "parent_journal": str(parent_path),
                    "parent_sha256": parent_sha256, "material_root": bound["material_root"],
                    "source_commit": bound["material_source"], "native_invocation_id": bound["native_invocation_id"],
                    "action": "enable", "result": "PASS", "code": "ENABLE_CONFIRMED", "fence_state": "CONFIRMED_TRUE"}
        if any(result.get(key) != value for key, value in expected.items()) or result.get("control_code") not in {"CONTROL_CHANGED", "CONTROL_NOOP"}:
            reject()
        source = read_ordinary(script)
        if sha256(source) != bound["native_script_sha256"]:
            reject()
        # Execute only the approved pure parser's source, never import shell code.
        embedded = source.decode().split("<<'PY'\n")[-1].rsplit("\nPY", 1)[0]
        parser = next(n for n in ast.parse(embedded).body if isinstance(n, ast.FunctionDef) and n.name == "parse_cli")
        namespace = {"Path": Path, "re": re}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[parser], type_ignores=[])), str(script), "exec"), namespace)
        plan = read_private_json(Path(parent_path))["plan"]
        if sha256(canonical_bytes(plan)) != bound["plan_sha256"]:
            reject()
        image = plan["metadata"]["schema_transition"]["target"]["image_id"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            reject()
        prefix = ["docker", "compose", "--project-name", plan["project"],
                  "--project-directory", bound["material_root"], "--env-file", str(Path(bound["material_root"]) / ".env"),
                  "-f", str(Path(bound["material_root"]) / "docker-compose.yml")]
        previous_worker, container_names = None, set()

        def authorized_argv(argv, phase):
            nonlocal previous_worker
            # Literal docker is resolved by the approved run_external's fixed
            # PATH. Match its producer protocol, not alternative CLI spellings.
            if not all(isinstance(x, str) for x in argv) or argv[:len(prefix)] != prefix:
                reject()
            options = argv[len(prefix):len(prefix) + 14]
            name = options[9]
            if (str(uuid.UUID(name.removeprefix("remote-ops-p2-003-control-"))) != name.removeprefix("remote-ops-p2-003-control-")
                    or not name.startswith("remote-ops-p2-003-control-") or name in container_names
                    or options != ["--profile", "admin", "run", "--rm", "--pull", "never", "--no-deps", "-T",
                                   "--name", name, "--label", "org.opencontainers.image.created_by=remote-ops-proxmox-refresh-control",
                                   "--label", "org.opencontainers.image.invocation=" + bound["native_invocation_id"]]):
                reject()
            keys = ("ACTION", "REASON", "OPERATION_ID", "REQUEST_HASH", "SOURCE_COMMIT", "API_IMAGE_DIGEST",
                    "WORKER_CONTAINER_ID", "WORKER_ENV_STATE", "PHASE", "INVOCATION_ID", "INPUT_FINGERPRINT",
                    "PREFLIGHT_OK", "PREFLIGHT_WORKER_ID", "ATTESTATION_PATH")
            cursor, environment = len(prefix) + 14, {}
            for key in keys:
                key = "REMOTE_OPS_CONTROL_" + key
                if argv[cursor] != "-e" or not argv[cursor + 1].startswith(key + "="):
                    reject()
                environment[key.removeprefix("REMOTE_OPS_CONTROL_")] = argv[cursor + 1].split("=", 1)[1]
                cursor += 2
            worker, state = environment["WORKER_CONTAINER_ID"], environment["WORKER_ENV_STATE"]
            if (not re.fullmatch(r"[0-9a-f]{64}|NONE", worker)
                    or state not in ({"DISABLED", "STOPPED", "ENABLED"} if phase == "PREFLIGHT" else {"ENABLED"})
                    or not re.fullmatch(r"[0-9a-f]{64}", environment["INPUT_FINGERPRINT"])):
                reject()
            if phase == "PREFLIGHT":
                previous_worker = worker
            request = {"action": "enable", "api_image_digest": image, "hash_version": "proxmox-refresh-control-request-v1",
                       "reason": "ACTIVATION_BEGIN", "requested_enabled": True, "source_commit": bound["material_source"],
                       "worker_container_id": worker, "worker_env_state": state}
            expected_env = {"ACTION": "enable", "REASON": "ACTIVATION_BEGIN", "OPERATION_ID": bound["native_invocation_id"],
                            "REQUEST_HASH": sha256(json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()),
                            "SOURCE_COMMIT": bound["material_source"], "API_IMAGE_DIGEST": image,
                            "WORKER_CONTAINER_ID": worker, "WORKER_ENV_STATE": state, "PHASE": phase,
                            "INVOCATION_ID": bound["native_invocation_id"], "INPUT_FINGERPRINT": environment["INPUT_FINGERPRINT"],
                            "PREFLIGHT_OK": str(phase == "APPLY").lower(), "PREFLIGHT_WORKER_ID": previous_worker,
                            "ATTESTATION_PATH": "/run/remote-ops/proxmox-refresh-control-attestation"}
            proof = directory / ("proof.1" if phase == "PREFLIGHT" else "proof.2")
            suffix = ["--volume", str(proof) + ":" + expected_env["ATTESTATION_PATH"] + ":ro",
                      "--volume", str(DEFAULT_CONTROL_LOCK_PATH) + ":" + str(DEFAULT_CONTROL_LOCK_PATH) + ":ro",
                      "--entrypoint", "/usr/local/bin/remote-ops-runtime-env", "admin-cli", "python", "-m", "app.cli",
                      "proxmox-refresh-control"] + (["inspect", "--mode", "preflight"] if phase == "PREFLIGHT" else ["enable", "--reason", "ACTIVATION_BEGIN"])
            if environment != expected_env or argv[cursor:] != suffix:
                reject()
            container_names.add(name)

        children = result["children"]
        if not isinstance(children, list) or not children:
            reject()
        names, authorized = set(), []
        for sequence, child in enumerate(children, 1):
            if child.get("sequence") != sequence or set(child["files"]) != {"intent", "result", "stdout", "stderr"}:
                reject()
            raw = {}
            for kind, suffix in {"intent": ".intent.json", "result": ".result.json", "stdout": "", "stderr": ".stderr"}.items():
                ref = child["files"][kind]
                name = f"out.{sequence}" + suffix
                if ref.get("name") != name:
                    reject()
                payload = read_ordinary(directory / name, private=True)
                if len(payload) != ref.get("bytes") or sha256(payload) != ref.get("sha256"):
                    reject()
                raw[kind] = payload
                names.add(name)
            intent, execution = json.loads(raw["intent"]), json.loads(raw["result"])
            if (any(intent.get(key) != value for key, value in {
                    "action": "enable", "native_invocation_id": bound["native_invocation_id"],
                    "source_commit": bound["material_source"], "material_root": bound["material_root"],
                    "parent_journal": str(parent_path), "plan_sha256": bound["plan_sha256"],
                    "high_lock_path": str(DEFAULT_HIGH_LOCK_PATH), "control_lock_path": str(DEFAULT_CONTROL_LOCK_PATH),
                    "control_fd": 9}.items())
                    or type(intent.get("parent_fd")) is not int or intent["parent_fd"] < 0
                    or not isinstance(intent.get("argv"), list) or not intent["argv"]
                    or not isinstance(intent.get("phase"), str) or not intent["phase"]
                    or type(execution.get("exit")) is not int or type(execution.get("timeout")) is not bool
                    or execution.get("stdout") != str(directory / f"out.{sequence}")
                    or execution.get("stderr") != str(directory / f"out.{sequence}.stderr")
                    or execution.get("stdout_sha256") != sha256(raw["stdout"])
                    or execution.get("stderr_sha256") != sha256(raw["stderr"])):
                reject()
            kind, mode = intent.get("protocol_kind"), intent.get("protocol_mode")
            if kind in {"inspect", "apply", "status"}:
                values = namespace["parse_cli"](directory / f"out.{sequence}", kind=kind, mode=mode, action="enable")
                if execution["exit"] != 0 or execution["timeout"] is not False or values["RESULT"] != "PASS":
                    reject()
                if (kind, mode, intent["phase"]) in {("inspect", "preflight", "PREFLIGHT"), ("apply", "", "APPLY")}:
                    authorized_argv(intent["argv"], intent["phase"])
                    authorized.append(intent["phase"])
            elif kind not in {"", "scheduler"}:
                reject()
        if authorized != ["PREFLIGHT", "APPLY"] or {p.name for p in directory.glob("out.*")} != names:
            reject()
        return {"native_children_sha256": sha256(canonical_bytes(children)), "native_child_count": len(children)}
    except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration, RuntimeError, SyntaxError) as exc:
        raise ReleaseError("ENABLE_FORWARD_NATIVE_UNCONFIRMED") from exc


def verify_controller_source(value):
    """Verify an approved complete controller tree, including real Git modes."""
    from .application import _trusted_directory
    root = _trusted_directory(Path(value["controller_root"]))
    manifest_raw = read_ordinary(Path(value["controller_manifest"]))
    manifest = json.loads(manifest_raw)
    if (sha256(manifest_raw) != value["controller_manifest_sha256"]
            or manifest.get("source") != value["controller_source"]
            or not re.fullmatch(r"[0-9a-f]{40}", value["controller_source"])):
        raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
    expected = {}
    expected_directories = {root}
    for row in manifest["files"]:
        relative = Path(row["path"])
        if (relative.is_absolute() or any(p in {".", ".."} for p in relative.parts)
                or row["path"] in expected or row["mode"] not in {"100644", "100755"}):
            raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
        target = root / relative
        expected_directories.update(p for p in target.parents if p == root or root in p.parents)
        raw = read_ordinary(target)
        info = target.lstat()
        if (len(raw) != row["bytes"] or sha256(raw) != row["sha256"]
                or __import__("hashlib").sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != row["git_blob"]
                or stat.S_IMODE(info.st_mode) != (0o755 if row["mode"] == "100755" else 0o644)):
            raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
        expected[row["path"]] = row
    actual = set()
    actual_directories = {root}
    for item in root.rglob("*"):
        if item.is_symlink():
            raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
        if item.is_file():
            actual.add(item.relative_to(root).as_posix())
        elif item.is_dir():
            _trusted_directory(item)
            actual_directories.add(item)
    if actual != set(expected) or actual_directories != expected_directories:
        raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
    required = {"tools/remoteops.py", "tools/runtime_release/core.py",
                "tools/runtime_release/operations.py", "tools/runtime_release/schema_transition.py",
                "tools/runtime_release/schema_native.py", "tools/runtime_release/source_material.py",
                "deploy/p2-003/scripts/proxmox-refresh-control.sh"}
    if not required <= actual:
        raise ReleaseError("NATIVE_CONTROLLER_SOURCE_INVALID")
    return root


def trusted_system_bash():
    from .application import _trusted_directory
    from .core import file_identity
    path = Path("/usr/bin/bash")
    _trusted_directory(path.parent)
    raw = read_ordinary(path)
    info = path.lstat()
    if info.st_mode & 0o022 or not info.st_mode & 0o111:
        raise ReleaseError("NATIVE_BASH_IDENTITY_INVALID")
    return {"path": str(path), "sha256": sha256(raw), "identity": file_identity(info)}


def verify_native_controller_binding(path, *, script=None, parent_journal=None):
    """Explicit immutable controller code and read-only business material binding."""
    from .core import read_private_json
    from .application import _trusted_directory
    from .locks import DEFAULT_HIGH_LOCK_PATH, DEFAULT_CONTROL_LOCK_PATH

    _trusted_directory(Path(path).parent)
    value = read_private_json(Path(path))
    if (value.get("version") != 1 or value.get("approved_by") != "PM"
            or value.get("contract") != "C2_NATIVE_CONTROLLER_MATERIAL_V1"):
        raise ReleaseError("NATIVE_CONTROLLER_BINDING_INVALID")
    root = verify_controller_source(value)
    native = root / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
    if (script is not None and Path(script) != native
            or sha256(read_ordinary(native)) != value["native_script_sha256"]):
        raise ReleaseError("NATIVE_CONTROLLER_SCRIPT_INVALID")
    material = _trusted_directory(Path(value["material_root"]))
    version = json.loads(read_ordinary(material / "VERSION.json"))
    material_manifest = read_ordinary(material / "MANIFEST-SHA256.txt")
    original = read_ordinary(material / "scripts/proxmox-refresh-control.sh")
    if (version.get("source_commit") != value["material_source"]
            or sha256(material_manifest) != value["material_manifest_sha256"]
            or sha256(original) != value["material_native_script_sha256"]
            or (sha256(original) + "  scripts/proxmox-refresh-control.sh") not in material_manifest.decode().splitlines()
            or value["high_lock_path"] != str(DEFAULT_HIGH_LOCK_PATH)
            or value["control_lock_path"] != str(DEFAULT_CONTROL_LOCK_PATH)):
        raise ReleaseError("NATIVE_CONTROLLER_MATERIAL_INVALID")
    parent = Path(value["parent_journal"])
    journal = read_private_json(parent)
    plan = journal["plan"]
    if (parent_journal is not None and Path(parent_journal) != parent
            or journal["operation_id"] != value["operation_id"]
            or sha256(canonical_bytes(plan)) != value["plan_sha256"]
            or plan["version_root"] != str(material)
            or plan["source_commit"] != value["material_source"]
            or journal["high_lock_path"] != value["high_lock_path"]):
        raise ReleaseError("NATIVE_CONTROLLER_PARENT_INVALID")
    if str(uuid.UUID(value["native_invocation_id"])) != value["native_invocation_id"]:
        raise ReleaseError("NATIVE_CONTROLLER_BINDING_INVALID")
    return value


def verify_bound_source(root: Path, identity):
    root = Path(root)
    if str(root) != identity.version_root or identity.material_digest is None:
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_PROOF_REQUIRED")
    layout = resolve_layout(root, expected_source=identity.source_commit)
    version = json.loads(read_ordinary(root / "VERSION.json"))
    if (
        version.get("source_commit") != identity.source_commit
        or sha256(canonical_bytes(version)) != identity.material_digest
    ):
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_CHANGED")
    entries = {}
    for line in (
        read_ordinary(root / "MANIFEST-SHA256.txt").decode("ascii").splitlines()
    ):
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
        if match is None:
            raise ReleaseError("SCHEMA_SOURCE_MANIFEST_INVALID")
        digest, relative = match.groups()
        if relative in entries or any(
            x in {"", "..", "."} for x in relative.split("/")
        ):
            raise ReleaseError("SCHEMA_SOURCE_MANIFEST_INVALID")
        entries[relative] = digest
    modules = {}
    for path in (root / "scripts" / "runtime_release").glob("*.py"):
        raw = read_ordinary(path)
        if sha256(raw) != entries.get(path.relative_to(root).as_posix()):
            raise ReleaseError("SCHEMA_SOURCE_HELPER_CHANGED")
        modules[path.name] = raw
    if not {"__init__.py", "core.py", "material.py", "layout.py"} <= set(modules):
        raise ReleaseError("SCHEMA_SOURCE_HELPER_CHANGED")
    if entries.get("VERSION.json") != sha256(read_ordinary(root / "VERSION.json")):
        raise ReleaseError("SCHEMA_SOURCE_MATERIAL_CHANGED")
    code = (
        "import json,sys\nfrom pathlib import Path\n"
        "sys.path.insert(0,sys.argv[3])\n"
        "from runtime_release.material import verify_release\n"
        "r=verify_release(Path(sys.argv[1]),expected_source=sys.argv[2])\n"
        "print(json.dumps(r.version_record,sort_keys=True))\n"
    )
    try:
        # Import only the verified .py bytes, never an old unmanifested pyc.
        with tempfile.TemporaryDirectory(
            prefix="remoteops-source-verify-"
        ) as directory:
            temporary = Path(directory).resolve()
            if temporary.parent != Path(tempfile.gettempdir()).resolve():
                raise ValueError()
            package = temporary / "runtime_release"
            package.mkdir(mode=0o700)
            for name, raw in modules.items():
                (package / name).write_bytes(raw)
            r = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    code,
                    str(root),
                    identity.source_commit,
                    str(temporary),
                ],
                capture_output=True,
                timeout=120,
            )
            if r.returncode != 0 or json.loads(r.stdout) != version:
                raise ValueError()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ReleaseError("SCHEMA_SOURCE_NATIVE_VERIFIER_FAILED") from None
    return SimpleNamespace(layout=layout, version_record=version)


def approved_role_values(registry_root, revision, *, require_published_compose=False):
    """Read the same completed config projection used by application consumers."""
    from .config import RoleSnapshot, map_database_clients
    from .core import read_private_json

    accepted = None
    approved_compose = None
    for path in (Path(registry_root) / "journal").glob("*.json"):
        try:
            if str(uuid.UUID(path.stem)) != path.stem:
                continue
        except ValueError:
            continue
        journal = read_private_json(path)
        plan = journal.get("plan", {})
        if (journal.get("status") != "COMMITTED" or plan.get("kind") != "config"
                or plan.get("target_revision") != revision.revision):
            continue
        if (journal.get("effect_completed") is not True
                or plan.get("source_commit") != revision.source.source_commit
                or plan.get("version_root") != revision.source.version_root):
            raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
        stage = Path(registry_root) / "journal" / path.stem / "files"
        metadata = read_private_json(stage / "metadata.json")
        raw = read_ordinary(stage / "compose-render.json", private=True)
        if (metadata.get("status") != "PUBLISHED" or sha256(raw) != metadata.get("render_sha256")
                or metadata.get("target_revision") != revision.revision):
            raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
        rendered = json.loads(raw)
        if require_published_compose:
            compose = read_ordinary(stage / "docker-compose.yml", private=True)
            if (metadata.get("operation_id") != path.stem
                    or metadata.get("version_root") != revision.source.version_root
                    or metadata.get("source_commit") != revision.source.source_commit
                    or metadata.get("compose_sha256") != sha256(compose)
                    or rendered.get("compose_text") != compose.decode()
                    or approved_compose is not None and approved_compose != compose):
                raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
            approved_compose = compose
        roles = {name: RoleSnapshot.from_mapping(name, item)
                 for name, item in rendered["role_values"].items()}
        clients = {client.client: client for client in map_database_clients(revision.values)}
        roles = {name: role.with_database_client(clients[name]) if name in clients else role
                 for name, role in roles.items()}
        if accepted is not None and accepted != roles:
            raise ReleaseError("CONFIG_ROLE_PROVENANCE_INVALID")
        accepted = roles
    if require_published_compose:
        if accepted is None or approved_compose is None:
            raise ReleaseError("SCHEMA_SOURCE_PUBLISHED_PROJECTION_REQUIRED")
        return accepted, approved_compose
    return accepted if accepted is not None else revision.role_values


def validate_projected_container(row, *, role, project, root, config_files, rendered, image):
    """Add execution provenance to the existing exact legacy role comparison."""
    from .legacy import validate_container

    service = rendered["services"][role]
    config = row.get("Config", {})
    labels = config.get("Labels") or {}
    expected_workdir = service.get("working_dir", image.get("Config", {}).get("WorkingDir", ""))
    if (labels.get("com.docker.compose.project.working_dir") != str(root)
            or labels.get("com.docker.compose.project.config_files") != config_files
            or config.get("WorkingDir", "") != expected_workdir):
        raise ReleaseError("SCHEMA_SOURCE_EXECUTION_SCOPE_INVALID")
    validate_container(row, role=role, project=project, service=service,
                       rendered=rendered, image=image, cid=row["Id"])


def verify_source_workers(native, rows):
    """Authorize actual workers from the registry source/config, never a sample."""
    from .config import CurrentConfigStore, SubprocessComposeRenderer, _validate_role_render_projection

    root = Path(native.spec["source"]["root"])
    store = CurrentConfigStore(native.directory.parents[2], environment=native.plan.environment)
    current = store.read_current()
    if current is None or current.revision != native.plan.base_revision:
        raise ReleaseError("SCHEMA_SOURCE_CONFIG_REVISION_CHANGED")
    revision = store.read_revision(current.revision)
    if (revision.config_digest != current.config_digest
            or revision.source.version_root != str(root)
            or revision.source.source_commit != native.spec["source"]["source_commit"]):
        raise ReleaseError("SCHEMA_SOURCE_CONFIG_IDENTITY_INVALID")
    verify_bound_source(root, revision.source)
    compose = read_ordinary(root / "docker-compose.yml", private=True)
    from .config import parse_env
    values = parse_env(read_ordinary(root / ".env", private=True).decode())
    semantic = dict(values)
    semantic.pop("APP_PROXMOX_BACKGROUND_REFRESH_ENABLED", None)
    if (sha256(compose) != native.spec["source"]["compose_sha256"]
            or sha256(canonical_bytes(semantic)) != native.spec["source"]["semantic_env_sha256"]
            or values.get("COMPOSE_PROJECT_NAME") != native.plan.project):
        raise ReleaseError("SCHEMA_SOURCE_CONFIG_CHANGED")
    roles, approved_compose = approved_role_values(store.root, revision, require_published_compose=True)
    if compose != approved_compose:
        raise ReleaseError("SCHEMA_SOURCE_COMPOSE_NOT_APPROVED")
    selected = {role: roles[role] for role in rows}
    rendered = SubprocessComposeRenderer(native.docker).render_json(
        compose.decode(), values, project_directory=str(root))
    _validate_role_render_projection(rendered, selected, project_directory=str(root), env_values=values)
    for role, row in rows.items():
        image = native.inspect(row["Image"])
        validate_projected_container(row, role=role, project=native.plan.project, root=root,
                                     config_files=str(root / "docker-compose.yml"),
                                     rendered=rendered, image=image)
        # This exact old image must execute its immutable code. A code-covering
        # mount or tmpfs is forbidden even if a sampled config happened to carry it.
        execution = ("/app", "/workspace/backend", "/usr/local", "/usr/bin", "/bin",
                     "/lib", "/lib64", "/usr/lib", "/sbin", "/usr/sbin")
        paths = [m["Destination"] for m in row.get("Mounts", [])]
        paths += list((row.get("HostConfig", {}).get("Tmpfs") or {}))
        for path in paths:
            if any(path == "/" or path == p or path.startswith(p + "/")
                   or p.startswith(path.rstrip("/") + "/") for p in execution):
                raise ReleaseError("SCHEMA_SOURCE_CODE_OVERLAY_FORBIDDEN")
    return {"revision": revision.revision, "fingerprint": revision.fingerprint,
            "material_digest": revision.source.material_digest,
            "compose_sha256": sha256(compose),
            "roles_sha256": sha256(canonical_bytes({k: v.to_mapping() for k, v in selected.items()}))}
