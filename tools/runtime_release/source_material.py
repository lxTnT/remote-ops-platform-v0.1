"""Use the bound active material's original fixed-source verifier.

The target helper closure must not be imposed retroactively on an old source.
Only a registry SourceIdentity with its immutable material digest can use this.
"""

from __future__ import annotations
import json
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from .core import ReleaseError, canonical_bytes, read_ordinary, sha256
from .layout import resolve_layout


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
