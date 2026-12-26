"""Production facade for the bounded V2 runtime commands.

The facade owns request validation and trusted registry/version-root selection.
The CLI can remain a thin argument parser while this module keeps typed config
revisions, immutable plan identities, controlled owner recovery, and safe
result projections together.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import uuid
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .config import (
    ActualConfigSnapshot,
    CONTROLLED_CAPABILITY_KEY,
    CapabilityObservation,
    ConfigPlan,
    ConfigRevision,
    CurrentConfigStore,
    DEFAULT_SCHEMA,
    SourceIdentity,
    RoleSnapshot,
    VolumeReference,
    map_database_clients,
    SubprocessComposeRenderer,
    build_compose_render,
    create_plan,
    parse_env,
    reconcile_config,
    render_role_expectations,
    browser_mode_template_transition,
    ldap_revoke_policy_transition,
    LDAP_DIRECTORY_LOOKUP,
    LDAP_LEGACY_SUFFIX,
    project_ldap_login_config,
    validate_ldap_lookup_contract,
    LDAP_REVOKE_POLICY_FIELD,
    _ldap_worker_environment,
    COLLABORATION_FILES_KEY,
    GUACD_IMAGE_KEY,
    HOSPITAL_ACCESS_KEY,
    STOCK_GUACD_IMAGE,
    validate_browser_target,
    project_generated_material_role_expectations,
    validate_pve_host_projection,
    validate_plan,
    service_effective_config,
)
from .material import verify_release
from .schema_versions import BACKEND_0030, BACKEND_0031, BACKEND_0032, BACKEND_0033, BACKEND_0034, BACKEND_0035, BACKEND_0036, BACKEND_0037, BACKEND_0038, BACKEND_0039, BACKEND_0040, BACKEND_0041
from .locks import HighMutex
from .layout import resolve_layout
from .core import (
    ReleaseError,
    atomic_write,
    canonical_bytes,
    file_identity as content_file_identity,
    read_ordinary,
    read_private_json,
    sha256,
)
from .operations import (
    ActionAdapter,
    ActionOutcome,
    OperationEngine,
    OperationPlan,
    LegacySubprocessActionAdapter,
    SubprocessActionAdapter,
)
from .owner import (
    CapabilityState,
    ControlObservation,
    OwnedCapabilitySnapshot,
    OwnerController,
    OwnerResult,
    SourceVerification,
    load_owned_snapshot,
)


_COMMANDS = {
    'registration-source prepare',
    'registration-source revoke',
    "status",
    "logs",
    "config import",
    "config prepare",
    "config plan",
    "config apply",
    "config continue",
    "config resume-preflight",
    "config reconcile",
    "deploy plan",
    "deploy apply",
    "deploy resume",
    "deploy confirm",
    "deploy supersede",
    "pve status",
    "pve enable",
    "pve disable",
    "pve restore-preserve",
    "pve restore-off",
}
_HEX40 = re.compile(r"[0-9a-f]{40}\Z")
LEGACY_WINDOW_FILE = "legacy-maintenance-window.json"
LEGACY_ACCEPTANCE_FILE = "legacy-acceptance.json"
LEGACY_SOURCE_COMMIT = "1ff539a5d7bf2404860ec3a9ddf094932f763e8a"
ASSET_STORE_PROFILE = "flat-v2-asset-store-v1"
SEALED_PROFILE = "flat-v2-sealed-v1"
ASSET_STORE_PROFILES = (ASSET_STORE_PROFILE, "flat-v2-https-v1", SEALED_PROFILE)


def _asset_store_roles(roles, project, *, enabled):
    """Project exactly two fixed read-only mounts when changing material generations."""
    if not enabled and not any(
        volume.target in ("/run/remote-ops/assets", "/run/secrets/remote_ops_asset_key")
        or volume.source.startswith("/var/lib/remote-ops/asset-configs/")
        for snapshot in roles.values() for volume in snapshot.volumes
    ):
        return roles
    from .asset_store import DIRECTORY, KEY_MOUNT, STORE_MOUNT

    if not isinstance(project, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project):
        _fail("DEPLOY_ASSET_PROJECT_INVALID")
    mounts = (
        VolumeReference((DIRECTORY / project / "records").as_posix(), STORE_MOUNT, True, "bind"),
        VolumeReference((DIRECTORY / project / "key").as_posix(), KEY_MOUNT, True, "bind"),
    )
    result = dict(roles)
    if enabled and "guacamole" not in roles:
        _fail("DEPLOY_ASSET_MOUNTS_INVALID")
    for role, snapshot in roles.items():
        attached = tuple(volume for volume in snapshot.volumes if (
            volume.target in (STORE_MOUNT, KEY_MOUNT)
            or volume.source.startswith(DIRECTORY.as_posix() + "/")
            or volume.source == DIRECTORY.as_posix()
        ))
        if attached and (role != "guacamole" or len(attached) != 2 or set(attached) != set(mounts)):
            _fail("DEPLOY_ASSET_MOUNTS_INVALID")
        if role != "guacamole" or bool(attached) == enabled:
            continue
        volumes = (snapshot.volumes + mounts if enabled else
                   tuple(volume for volume in snapshot.volumes if volume not in mounts))
        refs = tuple(f"{mount.source}:{mount.target}:ro" for mount in mounts)
        binds = (snapshot.bind_refs + refs if enabled else
                 tuple(ref for ref in snapshot.bind_refs if ref not in refs))
        result[role] = replace(snapshot, volumes=volumes, bind_refs=binds)
    return result


def _fail(code: str) -> None:
    raise ReleaseError(code)


def _trusted_directory(path: Path, *, code: str = "REGISTRY_ROOT_INVALID") -> Path:
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        _fail(code)
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        item = current.lstat()
        if stat.S_ISLNK(item.st_mode) or not stat.S_ISDIR(item.st_mode):
            _fail(code)
        if os.name == "posix" and (
            item.st_uid != 0
            or stat.S_IMODE(item.st_mode) & 0o022
            and not stat.S_IMODE(item.st_mode) & stat.S_ISVTX
        ):
            _fail(code)
    return path


def _trusted_file(path: Path, *, code: str = "VERSION_ROOT_INVALID") -> Path:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        _fail(code)
    _trusted_directory(path.parent, code=code)
    item = path.lstat()
    if not stat.S_ISREG(item.st_mode) or item.st_nlink != 1:
        _fail(code)
    if os.name == "posix" and (item.st_uid != 0 or item.st_mode & 0o022):
        _fail(code)
    return path


def _legacy_guac_projection_base_values(
    *, actual_roles: Mapping[str, RoleSnapshot], base_values: Mapping[str, Any],
    legacy_layout: Any, target_root: Path,
) -> dict[str, Any]:
    """Prove the one legacy static-script use before changing its match basis.

    Callers must first verify the legacy 1ff layout and target material. The
    returned dictionary is temporary; actual values and mount facts are kept.
    """
    if not legacy_layout.is_legacy or legacy_layout.source_commit != LEGACY_SOURCE_COMMIT:
        _fail('LEGACY_SOURCE_UNACCEPTED')
    role = actual_roles.get('guacamole')
    target = '/run/remote-ops/guacamole-entrypoint.sh'
    slots = [volume for volume in role.volumes if volume.target == target] if role else []
    if len(slots) != 1 or slots[0].type != 'bind' or slots[0].read_only is not True:
        _fail('LEGACY_GUAC_ENTRYPOINT_BIND_INVALID')
    actual = slots[0].source
    if not isinstance(actual, str) or not Path(actual).is_absolute():
        _fail('LEGACY_GUAC_ENTRYPOINT_BIND_INVALID')
    from .config import _material_source_path
    actual_normalized = _material_source_path(actual, str(legacy_layout.runtime_root))
    references = sum(
        _material_source_path(volume.source, str(legacy_layout.runtime_root)) == actual_normalized
        for snapshot in actual_roles.values() for volume in snapshot.volumes
    )
    if references != 1:
        _fail('LEGACY_GUAC_ENTRYPOINT_AMBIGUOUS')
    approved = base_values.get('GUACAMOLE_ENTRYPOINT_HOST_PATH')
    if not isinstance(approved, str) or not Path(approved).is_absolute():
        _fail('LEGACY_GUAC_ENTRYPOINT_BIND_INVALID')
    paths = (
        Path(actual), Path(approved),
        legacy_layout.script_root / 'guacamole-entrypoint.sh',
        Path(target_root) / 'scripts/guacamole-entrypoint.sh',
    )
    expected = [content_file_identity(_trusted_file(path).lstat()) for path in paths]
    contents = [read_ordinary(path, expected_identity=identity)
                for path, identity in zip(paths, expected)]
    if any(data != contents[0] for data in contents[1:]):
        _fail('LEGACY_GUAC_ENTRYPOINT_DRIFT')
    for path, identity in zip(paths, expected):
        if content_file_identity(_trusted_file(path).lstat()) != identity:
            _fail('INPUT_CHANGED')
    return {**base_values, 'GUACAMOLE_ENTRYPOINT_HOST_PATH': actual}


def _legacy_target_role_expectations(
    *, actual_roles: Mapping[str, RoleSnapshot], base_values: Mapping[str, Any],
    target_values: Mapping[str, Any], legacy_layout: Any, verified_material: Any,
) -> dict[str, RoleSnapshot]:
    """D-115's two finite target adjustments; preserve all observed role facts."""
    from urllib.parse import urlsplit
    from .material import verified_guacamole_image
    if not legacy_layout.is_legacy or legacy_layout.source_commit != LEGACY_SOURCE_COMMIT:
        _fail('LEGACY_SOURCE_UNACCEPTED')
    row = verified_guacamole_image(verified_material)
    guac = actual_roles.get('guacamole')
    if guac is None or guac.image not in {row['image'], row['image_id']}:
        _fail('LEGACY_GUAC_IMAGE_UNEXPRESSED')
    worker = actual_roles.get('sync-worker')
    api = actual_roles.get('api')
    key = 'APP_CORS_ORIGINS'
    if (worker is None or api is None
            or worker.command != ('python', '-m', 'app.tasks.feishu_sync_scheduler')
            or worker.ports or key not in worker.environment or key not in api.environment):
        _fail('LEGACY_SYNC_CORS_PRECONDITION_INVALID')
    try:
        approved = json.loads(base_values[key])
        api_value = json.loads(api.environment[key])
        target_value = json.loads(target_values[key])
        if (not isinstance(approved, list) or len(approved) != 1
                or not isinstance(approved[0], str) or approved != api_value or approved != target_value):
            _fail('LEGACY_SYNC_CORS_PRECONDITION_INVALID')
        text = approved[0]
        origin = urlsplit(text)
        if (text != text.strip() or any(c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in text)
                or origin.scheme not in {'http', 'https'} or not origin.hostname
                or origin.username is not None or origin.password is not None or origin.path not in ('', '/')
                or origin.query or origin.fragment or origin.port is not None and not 1 <= origin.port <= 65535):
            _fail('LEGACY_SYNC_CORS_PRECONDITION_INVALID')
        if str(base_values.get('APP_ENVIRONMENT', '')).startswith('controlled'):
            if origin.scheme != base_values.get('APP_BROWSER_TRANSPORT_MODE'):
                _fail('LEGACY_SYNC_CORS_PRECONDITION_INVALID')
    except (KeyError, TypeError, ValueError):
        _fail('LEGACY_SYNC_CORS_PRECONDITION_INVALID')
    return {
        **actual_roles,
        'guacamole': replace(guac, image=row['image']),
        'sync-worker': replace(worker, environment={**worker.environment, key: base_values[key]}),
    }


def _plain(value: Any) -> Any:
    if hasattr(value, "as_mapping") and callable(value.as_mapping):
        return _plain(value.as_mapping())
    if hasattr(value, "to_mapping") and callable(value.to_mapping):
        return _plain(value.to_mapping())
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return value


def _redact_projection(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key).upper()
            if name in {'APP_LDAP_HOST','APP_LDAP_UPN_SUFFIX','APP_LDAP_BASE_DN','APP_LDAP_NETBIOS_DOMAIN',
                        'APP_LDAP_DIRECTORY_ID','APP_LDAP_QUERY_USERNAME','APP_LDAP_CA_FILE','LDAP_CA'} or any(
                token in name
                for token in ("PASSWORD", "SECRET", "TOKEN", "PRIVATE_KEY", "PVE_HOST_MAPPING")
            ):
                result[str(key)] = "REDACTED"
            else:
                result[str(key)] = _redact_projection(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_redact_projection(item) for item in value]
    return _plain(value)


def _write_private_json(path: Path, value: Mapping[str, Any]) -> None:
    if not path.is_absolute():
        _fail("OUTPUT_PATH_INVALID")
    _trusted_directory(path.parent, code="OUTPUT_PATH_INVALID")
    atomic_write(path, canonical_bytes(value), mode=0o600, replace=False)


class _PlanningAdapter:
    """No-runtime adapter used only while producing immutable plans."""

    child_acquires_control_lock = False

    def _fail(self) -> None:
        _fail("RUNTIME_ADAPTER_REQUIRED")

    def observe(self):
        self._fail()

    def read_admission(self):
        self._fail()

    def disable(self, *, reason: str, **kwargs: Any):
        del reason, kwargs
        self._fail()

    def enable(self, *, reason: str, **kwargs: Any):
        del reason, kwargs
        self._fail()

    def up(self, services: Sequence[str], *, root: Path, project: str,
           force_recreate: bool = False):
        del services, root, project, force_recreate
        self._fail()

    def logs(self, services: Sequence[str], *, root: Path, project: str):
        del services, root, project
        self._fail()


class _OwnedCapabilityResolver:
    def __init__(
        self,
        *,
        environment: str,
        snapshot_path: Path,
        env_path: Path,
        store: CurrentConfigStore,
        loader: Callable[[str | os.PathLike[str]], OwnedCapabilitySnapshot],
    ):
        self.environment = environment
        self.snapshot_path = snapshot_path
        self.env_path = env_path
        self.store = store
        self.loader = loader

    def resolve(
        self,
        *,
        environment: str,
        version_root: str,
        source_commit: str,
        config_revision: str | None,
    ):
        if environment != self.environment:
            _fail("CAPABILITY_INPUT_IDENTITY_MISMATCH")
        snapshot = self.loader(self.snapshot_path)
        try:
            actual_raw = read_ordinary(self.env_path, expected_uid=0, private=True)
            actual_values = parse_env(
                actual_raw.decode("utf-8"),
                schema=None,
                allow_unknown=True,
            )
            raw_value = actual_values[CONTROLLED_CAPABILITY_KEY]
            if raw_value not in {"true", "false"}:
                _fail("CAPABILITY_OBSERVATION_UNAVAILABLE")
            actual_value = raw_value == "true"
        except (KeyError, UnicodeError, ReleaseError):
            _fail("CAPABILITY_OBSERVATION_UNAVAILABLE")
        current = self.store.current()
        if current is None:
            _fail("CAPABILITY_OBSERVATION_STALE")
        try:
            current_revision = self.store.read_revision(current.revision)
        except ReleaseError:
            _fail("CAPABILITY_OBSERVATION_STALE")
        if (
            snapshot.key != CONTROLLED_CAPABILITY_KEY
            or actual_value != snapshot.value
            or current.revision != snapshot.config_revision
            or current_revision.source.version_root != snapshot.version_root
            or current_revision.source.source_commit != snapshot.source_commit
            or not Path(version_root).is_absolute()
            or not _HEX40.fullmatch(source_commit)
            or snapshot.accepted is not True
            or snapshot.owner_uid != 0
            or snapshot.trusted is not True
            or snapshot.completed is not True
            or snapshot.producer
            not in {
                "initial_import",
                "config_apply",
                "control_complete",
                "owner_restore",
            }
            or snapshot.raw_sha256 != sha256(snapshot.raw)
            or parse_env(
                snapshot.raw.decode("utf-8"), schema=None, allow_unknown=True
            ).get(CONTROLLED_CAPABILITY_KEY)
            != raw_value
        ):
            _fail("CAPABILITY_OBSERVATION_STALE")
        from .config import CapabilityObservation

        return CapabilityObservation(
            key=CONTROLLED_CAPABILITY_KEY,
            value=snapshot.value,
            resolver="inherit_active",
            validated=True,
            source_commit=source_commit,
            config_revision=config_revision,
        )


class RuntimeApplication:
    """Finite production command facade used by the thin CLI."""

    @classmethod
    def bootstrap_request(cls, *, registry_root, environment, request, collector=None,
                          high_lock_path=None, control_lock_path=None):
        from .legacy import LegacyRegistration, registration_journals
        command = request.get('command')
        root = _trusted_directory(Path(registry_root))
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,62}', environment):
            _fail('ENVIRONMENT_INVALID')
        environment_root = root / environment
        registration = command == 'legacy register'
        journal = None
        if environment_root.exists():
            _trusted_directory(environment_root)
            journals = list(registration_journals(environment_root))
            if command == 'deploy resume':
                journal = next((value for _, value in journals
                                if value.get('operation_id') == request.get('operation_id')), None)
            if command == 'status':
                pending = next((value for _, value in journals if value.get('status') != 'COMMITTED'), None)
                if pending is not None:
                    return {'status': 'REGISTERING', 'journal': {
                        key: pending[key] for key in ('kind', 'phase', 'status', 'operation_id')}}
        if not registration and journal is None:
            return None
        if journal is not None and request.get('maintenance_approval') is not None:
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        options = {'collector': collector}
        if high_lock_path is not None:
            options['high_lock_path'] = high_lock_path
        if control_lock_path is not None:
            options['control_lock_path'] = control_lock_path
        bootstrap = LegacyRegistration(root, environment, **options)
        if registration:
            return bootstrap.register(Path(request['input']), request['operation_id'])
        return bootstrap.resume(request['operation_id'])

    def __init__(
        self,
        registry_root: Path,
        environment: str,
        version_root: Path | None = None,
        *,
        renderer: Any | None = None,
        adapter: ActionAdapter | None = None,
        snapshot_loader: Callable[
            [str | os.PathLike[str]], OwnedCapabilitySnapshot
        ] = load_owned_snapshot,
        material_verifier: Callable[..., Any] | None = None,
    ) -> None:
        base_root = _trusted_directory(Path(registry_root))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", environment):
            _fail("ENVIRONMENT_INVALID")
        self.environment = environment
        self.registry_root = self._trusted_environment_root(base_root / environment)
        from .legacy import assert_registration_ready
        assert_registration_ready(self.registry_root)
        self.store = CurrentConfigStore(self.registry_root, environment=environment)
        self.snapshot_loader = snapshot_loader
        self.material_verifier = material_verifier or self._verify_material_for_scope
        self._complete_material_required = material_verifier is None
        self._selected_legacy_layout = None
        self._control_legacy_layout = None
        self.version_root = self._select_version_root(version_root)
        self.renderer = renderer
        self.adapter = adapter
        self._injected_adapter = adapter
        snapshot_path = self.registry_root / "owner" / "current.json"
        self.resolver = _OwnedCapabilityResolver(
            environment=environment,
            snapshot_path=snapshot_path,
            env_path=self._baseline_env_path(),
            store=self.store,
            loader=snapshot_loader,
        )
        self.owner_controller: OwnerController | None = None
        self._runtime_ready = False
        if adapter is not None:
            configured_project = environment
            if (self.version_root / '.env').is_file():
                configured_project = parse_env(read_ordinary(self.version_root / '.env', private=True).decode('utf-8'),
                                               schema=None, allow_unknown=True)['COMPOSE_PROJECT_NAME']
            self._init_runtime(adapter, project=configured_project)
        else:
            self.engine = OperationEngine(
                root=self.version_root,
                environment=environment,
                project=environment,
                adapter=_PlanningAdapter(),
                journal_dir=self.registry_root / "journal",
                revision_store=self.store,
                active_store=self.store,
            )

    def _baseline_env_path(self) -> Path:
        current = self.store.current()
        if current is not None:
            revision = self.store.read_revision(current.revision)
            candidate = Path(revision.source.version_root)
            if (candidate / ".env").is_file():
                return candidate / ".env"
            legacy_candidate = candidate / "deploy" / "p2-003" / ".env"
            if legacy_candidate.is_file():
                return legacy_candidate
        active = self.store.read_active_selection()
        if isinstance(active, Mapping) and isinstance(active.get("version_root"), str):
            candidate = Path(str(active["version_root"]))
            if (candidate / ".env").is_file():
                return candidate / ".env"
            legacy_candidate = candidate / "deploy" / "p2-003" / ".env"
            if legacy_candidate.is_file():
                return legacy_candidate
        return self.version_root / ".env"

    def _trusted_environment_root(self, path: Path) -> Path:
        if not path.is_absolute() or path.is_symlink():
            _fail("REGISTRY_ENVIRONMENT_INVALID")
        if not path.exists():
            _trusted_directory(path.parent, code='REGISTRY_ENVIRONMENT_INVALID')
            return path
        if not path.is_dir():
            _fail('REGISTRY_ENVIRONMENT_INVALID')
        item = path.lstat()
        if os.name == "posix" and (
            item.st_uid != 0 or stat.S_IMODE(item.st_mode) != 0o700
        ):
            _fail("REGISTRY_ENVIRONMENT_INVALID")
        return _trusted_directory(path, code="REGISTRY_ENVIRONMENT_INVALID")

    def _init_runtime(self, adapter: ActionAdapter, *, project: str) -> None:
        self.adapter = adapter
        self.owner_controller = OwnerController(
            adapter=adapter,
            journal_dir=self.registry_root / "journal",
            owner_dir=self.registry_root / "owner",
            snapshot_loader=self.snapshot_loader,
            environment=self.environment,
            project=project,
            control_lock_factory=lambda held: held.control(self.engine.control_lock_path),
            source_verifier=self._verify_owner_source,
        )
        self.engine = OperationEngine(
            root=self.version_root,
            environment=self.environment,
            project=project,
            adapter=adapter,
            journal_dir=self.registry_root / "journal",
            revision_store=self.store,
            active_store=self.store,
            file_publisher=self._publish_config_files,
            completion_publisher=self._publish_completion,
            effect_verifier=self._verify_completion,
            control_completion_publisher=self._publish_control_completion,
            control_context_provider=self._control_context,
            input_validator=self._validate_operation_inputs,
            target_adapter_factory=self._target_adapter,
            owner_controller=self.owner_controller,
            migration_resolver=self._resolve_migration_config,
            migration_validator=self._validate_migration_target,
            source_adapter_factory=self._schema_source_adapter,
            off_worker_factory=self._off_worker_runtime,
        )
        self._runtime_ready = True

    def _ensure_runtime(self) -> None:
        if self._runtime_ready:
            return
        adapter, project = self._build_adapter()
        self._init_runtime(adapter, project=project)

    def _off_worker_runtime(self, plan):
        from .off_worker import OffWorkerRuntime
        return OffWorkerRuntime(self, plan)

    def _select_version_root(self, requested: Path | None) -> Path:
        if requested is not None:
            root = _trusted_directory(Path(requested))
            if (root / "VERSION.json").exists() or (
                (root / "scripts").is_dir()
                and not (root.name == "p2-003" and root.parent.name == "deploy")
            ):
                return self.material_verifier(root).layout.root
            legacy_root = (
                root
                if root.name == "p2-003" and root.parent.name == "deploy"
                else root / "deploy" / "p2-003"
            )
            if legacy_root.name == "p2-003" and legacy_root.is_dir():
                legacy = self._accepted_legacy_layout(legacy_root)
                self._selected_legacy_layout = legacy
                self._complete_material_required = False
                return legacy.runtime_root
            return self.material_verifier(root).layout.root
        active = self.store.read_active_selection()
        if not isinstance(active, Mapping):
            _fail("VERSION_ROOT_UNAVAILABLE")
        value = active.get("version_root", active.get("package_root"))
        if not isinstance(value, str):
            _fail("VERSION_ROOT_UNAVAILABLE")
        root = _trusted_directory(Path(value))
        if (root / "VERSION.json").exists() or (
            (root / "scripts").is_dir()
            and not (root.name == "p2-003" and root.parent.name == "deploy")
        ):
            return self.material_verifier(root).layout.root
        legacy_root = (
            root
            if root.name == "p2-003" and root.parent.name == "deploy"
            else root / "deploy" / "p2-003"
        )
        if legacy_root.is_dir():
            legacy = self._accepted_legacy_layout(legacy_root)
            self._selected_legacy_layout = legacy
            self._complete_material_required = False
            return legacy.runtime_root
        return self.material_verifier(root).layout.root

    def _accepted_legacy_layout(self, runtime_root: Path):
        layout = resolve_layout(runtime_root, allow_legacy=True)
        if layout.source_commit != LEGACY_SOURCE_COMMIT:
            _fail("LEGACY_SOURCE_UNACCEPTED")
        _trusted_directory(layout.root)
        _trusted_directory(layout.runtime_root)
        manifest = _trusted_file(
            layout.root / "MANIFEST-SHA256.txt", code="LEGACY_MANIFEST_INVALID"
        )
        manifest_raw = read_ordinary(manifest)
        declared: dict[str, str] = {}
        for line in manifest_raw.decode("ascii").splitlines():
            match = re.fullmatch(r"([0-9a-f]{64})  ([^/].*)", line)
            if match is None or match.group(2) in declared:
                _fail("LEGACY_MANIFEST_INVALID")
            relative = match.group(2)
            relative_path = Path(relative)
            if (
                relative_path.is_absolute()
                or "\\" in relative
                or relative_path.as_posix() != relative
                or any(part in {"", ".", ".."} for part in relative_path.parts)
            ):
                _fail("LEGACY_MANIFEST_PATH_INVALID")
            declared[relative] = match.group(1)
        required = {
            "deploy/p2-003/docker-compose.yml",
            "deploy/p2-003/scripts/proxmox-refresh-control.sh",
            "deploy/p2-003/scripts/proxmox-refresh-env.py",
            "deploy/p2-003/scripts/runtime-env.sh",
        }
        missing = required - set(declared)
        if missing and missing != {'deploy/p2-003/docker-compose.yml'}:
            _fail("LEGACY_MANIFEST_INVALID")
        for relative, expected in declared.items():
            path = layout.root / relative
            trusted = _trusted_file(path, code="LEGACY_MANIFEST_INVALID")
            if sha256(read_ordinary(trusted)) != expected:
                _fail("LEGACY_MANIFEST_HASH_MISMATCH")
        record = read_private_json(
            self.registry_root / LEGACY_ACCEPTANCE_FILE, expected_uid=0
        )
        if (
            not isinstance(record, Mapping)
            or record.get("status") != "ACCEPTED"
            or record.get("source_commit") != LEGACY_SOURCE_COMMIT
            or record.get("version_root")
            not in {str(layout.root), str(layout.runtime_root)}
            or record.get("manifest_sha256") != sha256(manifest_raw)
        ):
            _fail("LEGACY_SOURCE_UNACCEPTED")
        from .legacy import verify_legacy_source, accepted_generated_compose
        verified, _ = verify_legacy_source(
            runtime_root, generated_compose=accepted_generated_compose(self.registry_root, record)
        )
        return verified

    def _control_root(self) -> tuple[Path, Any | None]:
        active = self.store.read_active_selection()
        candidate = (
            Path(str(active["version_root"]))
            if isinstance(active, Mapping)
            and isinstance(active.get("version_root"), str)
            else self.version_root
        )
        if candidate.name == "p2-003" and candidate.parent.name == "deploy":
            return candidate, self._accepted_legacy_layout(candidate)
        if (candidate / "deploy" / "p2-003").is_dir() and not (
            (candidate / "VERSION.json").exists()
        ):
            runtime = candidate / "deploy" / "p2-003"
            return runtime, self._accepted_legacy_layout(runtime)
        if (
            self._selected_legacy_layout is not None
            and candidate.resolve() == self.version_root.resolve()
        ):
            return candidate, self._selected_legacy_layout
        return candidate, None

    def _build_adapter(self, root: Path | None = None) -> tuple[ActionAdapter, str]:
        legacy = None
        if root is None:
            root, legacy = self._control_root()
        elif root.name == 'p2-003' and root.parent.name == 'deploy':
            legacy = self._accepted_legacy_layout(root)
        elif (
            self._selected_legacy_layout is not None
            and Path(self._selected_legacy_layout.runtime_root).resolve()
            == root.resolve()
        ):
            legacy = self._selected_legacy_layout
        root = _trusted_directory(root)
        if legacy is None or Path(legacy.runtime_root).resolve() != root.resolve():
            self.material_verifier(root).layout
        descriptor_path = _trusted_file(
            self.registry_root / "host-runtime.json",
            code="HOST_RUNTIME_DESCRIPTOR_MISSING",
        )
        descriptor = read_private_json(descriptor_path, expected_uid=0)
        if not isinstance(descriptor, Mapping):
            _fail("HOST_RUNTIME_DESCRIPTOR_INVALID")
        host_python = descriptor.get("python")
        host_path = descriptor.get("path")
        if (
            not isinstance(host_python, str)
            or not Path(host_python).is_absolute()
            or not isinstance(host_path, list)
            or not host_path
            or any(
                not isinstance(item, str) or not Path(item).is_absolute()
                for item in host_path
            )
        ):
            _fail("HOST_RUNTIME_DESCRIPTOR_INVALID")
        _trusted_file(Path(host_python), code="HOST_RUNTIME_INVALID")
        for item in host_path:
            _trusted_directory(Path(item))
        env_path = _trusted_file(root / ".env", code="CONFIG_SOURCE_INVALID")
        from .config import parse_env

        values = parse_env(
            read_ordinary(env_path, expected_uid=0, private=True).decode("utf-8"),
            schema=None,
            allow_unknown=True,
        )
        project = values.get("COMPOSE_PROJECT_NAME")
        if not project or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", project):
            _fail("COMPOSE_PROJECT_INVALID")
        script = _trusted_file(
            root / "scripts" / "proxmox-refresh-control.sh",
            code="CONTROL_SCRIPT_INVALID",
        )
        if legacy is not None and Path(legacy.runtime_root).resolve() == root.resolve():
            self._control_legacy_layout = legacy
            return LegacySubprocessActionAdapter(
                root=root,
                project=project,
                control_script=script,
                host_path=host_path,
                admission_reader=self._legacy_admission_reader,
                maintenance_window_validator=lambda lock, journal: (
                    self._legacy_window_allowed(root, lock, journal)
                ),
            ), project
        return SubprocessActionAdapter(
            root=root,
            project=project,
            control_script=script,
            host_path=host_path,
            scoped_on_observer=self._observe_rc5_on,
            host_runtime_descriptor=descriptor_path,
        ), project

    def _observe_rc5_on(self, adapter):
        """Observe ordinary scopes before the retained approved-child fallback."""
        observed = self._observe_deploy_control(adapter)
        if observed is None:
            observed = self._observe_config_control(adapter)
        if observed is not None:
            return observed
        from .legacy import MigrationRuntime, D122_OPERATION_ID, SUPERSESSION_CONTRACT
        unknown = ControlObservation(None,None,None,None,True)
        child = '3fc266e8-8a60-435c-b1ec-0833601155d7'
        source = 'a60e446f5d46bad32cf2c326b1da2c3d42fab8c6'
        root = Path('/opt/remote-ops-platform/v0.11.0-rc.5')
        if self.environment != 'company-dev' or adapter.root != root:
            return None
        try:
            link = self._read_supersession_link(D122_OPERATION_ID)
            if link.get('child_operation_id') != child:
                _fail('RC5_ON_OBSERVATION_SCOPE_INVALID')
            context = read_private_json(_trusted_file(self.registry_root/'journal'/(child+'.json')))
            plan = OperationPlan.from_value(context['plan'])
            enabled = context.get('supersession_effects',{}).get('supersession-enable',{})
            if (context.get('supersession_contract') != SUPERSESSION_CONTRACT
                    or context.get('superseded_operation_id') != D122_OPERATION_ID
                    or context.get('admission_before') is not True
                    or context.get('supersession_phase') not in {'TARGET_VERIFIED','ACTIVE_SELECTED','COMPLETE'}
                    or plan.operation_id != child or plan.environment != self.environment
                    or plan.source_commit != source or Path(plan.version_root) != root
                    or plan.project != adapter.project
                    or link.get('approval_sha256') != context.get('approval_sha256')
                    or link.get('target',{}).get('source_commit') != source
                    or link.get('target',{}).get('version_root') != str(root)
                    or enabled.get('intent') != {'version_root':str(root),'source_commit':source,
                                                'revision':plan.target_revision}
                    or enabled.get('state') not in {'UNKNOWN','CONFIRMED'}
                    or enabled.get('returned',{}).get('status') != 'PASS'
                    or enabled.get('returned',{}).get('code') != 'ENABLE_CONFIRMED'):
                _fail('RC5_ON_OBSERVATION_SCOPE_INVALID')
            revision = self.store.read_revision(plan.target_revision)
            self._validate_target_layout(revision,root)
            raw = read_ordinary(_trusted_file(root/'.env'),private=True)
            values = parse_env(raw.decode('utf-8'))
            if values.get(CONTROLLED_CAPABILITY_KEY) != 'true':
                _fail('RC5_ON_ENV_UNVERIFIED')
            status = adapter._control('status',reason='STATUS')
            if (status.status != 'PASS' or status.code != 'STATUS_OK'
                    or status.fields.get('RESULT') != 'PASS'
                    or status.fields.get('FENCE_STATE') != 'CONFIRMED_TRUE'):
                _fail('RC5_ON_STATUS_UNVERIFIED')
            external = MigrationRuntime(adapter,plan,self.registry_root)
            external.operation_context = context
            row = external._service('proxmox-refresh-worker')
            if row['State'].get('OOMKilled') is not False:
                _fail('RC5_ON_WORKER_UNVERIFIED')
            current = external._worker_receipt(row,created=False)
            staged = context['worker_staged_receipt']
            if (current['physical_networks'] != staged['physical_networks']
                    or current['object']['mounts'] != staged['object']['mounts']):
                _fail('RC5_ON_WORKER_UNVERIFIED')
            if current['object']['id'] != staged['object']['id']:
                previous = external.reader.run(['docker','ps','-aq','--no-trunc',
                    '--filter','id='+staged['object']['id']]).strip()
                if previous:
                    _fail('RC5_ON_WORKER_UNVERIFIED')
            gate = Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
            for parent in (gate.parent.parent,gate.parent):
                _trusted_directory(parent,code='RC5_ON_GATE_UNVERIFIED')
            if os.path.lexists(gate):
                _fail('RC5_ON_GATE_UNVERIFIED')
            if read_ordinary(_trusted_file(root/'.env'),private=True) != raw:
                _fail('RC5_ON_ENV_UNVERIFIED')
            if os.path.lexists(gate):
                _fail('RC5_ON_GATE_UNVERIFIED')
            adapter.last_observation_evidence = {'basis':'FRESH_STATUS_ENV_WORKER_GATE',
                'admission_basis':'ENABLED_TRUE_IMPLIES_DRAIN_BLOCKED',
                'child_operation_id':child,'source_commit':source,'version_root':str(root)}
            return ControlObservation(True,True,'RUNNING',True,False)
        except (OSError,ReleaseError,KeyError,ValueError,TypeError) as exc:
            adapter.last_observation_evidence = {'reason':getattr(exc,'code','RC5_ON_OBSERVATION_UNKNOWN')}
            return unknown

    def _observe_deploy_control(self, adapter):
        """Observe only the real target of a bound ordinary same-head deploy."""
        plan = getattr(adapter, 'deploy_operation_plan', None)
        if plan is None:
            return None
        try:
            operation = str(uuid.UUID(plan.operation_id))
            context = read_private_json(_trusted_file(
                self.registry_root / 'journal' / (operation + '.json')))
            current = self.store.current()
            target = self.store.read_revision(plan.target_revision)
            base = self.store.read_revision(plan.base_revision)
            binding = {'operation_id': operation, 'version_root': plan.version_root,
                'source_commit': plan.source_commit, 'project': plan.project}
            if (operation != plan.operation_id or plan.kind != 'deploy'
                    or plan.metadata.get('profile') != 'ordinary'
                    or plan.metadata.get('schema_transition')
                    or plan.environment != self.environment
                    or adapter.project != plan.project or adapter.root != Path(plan.version_root)
                    or context.get('operation_id') != operation
                    or context.get('kind') != 'deploy' or context.get('environment') != self.environment
                    or context.get('plan') != plan.as_dict()
                    or context.get('observation_target') != binding
                    or current is None or current.revision not in {plan.base_revision, plan.target_revision}
                    or target.revision != plan.target_revision or base.revision != plan.base_revision
                    or target.source.source_commit != plan.source_commit
                    or Path(target.source.version_root) != adapter.root
                    or base.source.source_commit != plan.metadata.get('previous_source_commit')
                    or base.source.version_root != plan.metadata.get('previous_version_root')):
                _fail('DEPLOY_CONTROL_SCOPE_INVALID')
            return self._observe_control_plan(adapter, plan, kind='deploy')
        except (OSError, ReleaseError, KeyError, ValueError, TypeError, AttributeError) as exc:
            adapter.last_observation_evidence = {'reason': getattr(exc, 'code', 'DEPLOY_CONTROL_SCOPE_INVALID')}
            return ControlObservation(None, None, None, None, True)

    def _observe_config_control(self, adapter):
        """Observe a normal current config operation using fresh native facts."""
        plan = getattr(adapter, 'config_operation_plan', None)
        current = self.store.current() if hasattr(self.store, 'current') else None
        if plan is None:
            if current is None:
                return None
            revision = self.store.read_revision(current.revision)
            if revision.pve_host_mapping is None:
                try:
                    plan = self._committed_config_origin(adapter, revision)
                    if plan is None:
                        return None
                except (OSError, ReleaseError, KeyError, ValueError, TypeError):
                    return ControlObservation(None, None, None, None, True)
            else:
                plan = OperationPlan(str(uuid.uuid4()), 'config', self.environment,
                    adapter.project, revision.revision, version_root=revision.source.version_root,
                    source_commit=revision.source.source_commit)
        return self._observe_control_plan(adapter, plan, kind='config')

    def _observe_control_plan(self, adapter, plan, *, kind):
        """Shared native facts; deploy scope is established by its real journal."""
        current = self.store.current()
        unknown = ControlObservation(None, None, None, None, True)
        try:
            if (plan.kind != kind or plan.environment != self.environment
                    or Path(plan.version_root) != adapter.root or plan.project != adapter.project
                    or current is None or current.revision not in {plan.base_revision, plan.target_revision}):
                _fail('CONFIG_CONTROL_SCOPE_INVALID')
            revision = self.store.read_revision(plan.target_revision)
            self._validate_target_layout(revision, adapter.root)
            raw = read_ordinary(_trusted_file(adapter.root / '.env'), private=True)
            if kind == 'deploy' and (
                    sha256(raw) != plan.metadata.get('target_env_sha256')
                    or sha256(read_ordinary(_trusted_file(adapter.root / 'docker-compose.yml'), private=True))
                    != plan.metadata.get('target_compose_sha256')):
                _fail('DEPLOY_CONTROL_FILES_CHANGED')
            enabled = parse_env(raw.decode('utf-8')).get(CONTROLLED_CAPABILITY_KEY)
            if enabled not in {'true', 'false'}:
                _fail('CONFIG_CONTROL_ENV_INVALID')
            status = adapter._control('status', reason='STATUS')
            fence = status.fields.get('FENCE_STATE')
            if (status.status != 'PASS' or status.code != 'STATUS_OK'
                    or status.fields.get('RESULT') != 'PASS'
                    or fence not in {'CONFIRMED_TRUE', 'CONFIRMED_FALSE'}):
                _fail('CONFIG_CONTROL_STATUS_UNKNOWN')
            db_enabled = fence == 'CONFIRMED_TRUE'
            from .legacy import MigrationRuntime, validate_container
            external = MigrationRuntime(adapter, plan, self.registry_root)
            api = external._service('api')
            ids = external._worker_ids()
            if len(ids) != 1:
                _fail('CONFIG_CONTROL_WORKER_UNKNOWN')
            worker = external._row(ids[0])
            state = worker['State']
            stopped = (state.get('Status') in {'created', 'exited'}
                and state.get('Running') is False and state.get('Pid') == 0)
            service = dict(external.rendered()['services']['proxmox-refresh-worker'])
            # Disable stops the old worker before publishing/recreating it.
            # Its retained boolean ENV may differ from the newly disabled file.
            if stopped:
                worker_env = dict(entry.split('=', 1) for entry in worker['Config']['Env'])
                value = worker_env.get(CONTROLLED_CAPABILITY_KEY)
                if value not in {'true', 'false'}:
                    _fail('CONFIG_CONTROL_WORKER_UNKNOWN')
                service['environment'] = {**service.get('environment', {}), CONTROLLED_CAPABILITY_KEY: value}
            image = json.loads(external.reader.run(['docker', 'image', 'inspect', service['image']]))[0]
            manifest = json.loads(read_ordinary(adapter.root / 'offline-images/MANIFEST.json'))
            if image['Id'] != {item['image']: item['image_id'] for item in manifest}.get(service['image']):
                _fail('CONFIG_CONTROL_WORKER_UNKNOWN')
            validate_container(worker, role='proxmox-refresh-worker', project=plan.project,
                service=service, rendered=external.rendered(), image=image, cid=ids[0])
            labels = worker['Config']['Labels']
            if (labels.get('org.opencontainers.image.revision') != plan.source_commit
                    or labels.get('com.docker.compose.project.working_dir') != str(adapter.root)
                    or labels.get('com.docker.compose.project.config_files') != str(adapter.root / 'docker-compose.yml')
                    or state.get('Paused', False) is not False or state.get('Restarting', False) is not False
                    or state.get('OOMKilled') is not False):
                _fail('CONFIG_CONTROL_WORKER_UNKNOWN')
            if db_enabled:
                if enabled != 'true':
                    _fail('CONFIG_CONTROL_ENV_INVALID')
                external._worker_receipt(worker, created=False)
                worker_state = 'RUNNING'
            elif stopped:
                worker_state = 'STOPPED'
            else:
                _fail('CONFIG_CONTROL_DRAIN_UNKNOWN')
            gate = Path('/var/lib/remote-ops/proxmox-refresh-control/inflight.json')
            for parent in (gate.parent.parent, gate.parent):
                _trusted_directory(parent, code='CONFIG_CONTROL_GATE_UNKNOWN')
            if os.path.lexists(gate):
                _fail('CONFIG_CONTROL_GATE_UNKNOWN')
            # Direct read-only backend function: no inspect/apply attestation,
            # audit, fence mutation or enable/disable operation is fabricated.
            code = (
                'import sys\nfrom app.cli import _control_session_factory\n'
                'from app.proxmox.control import drain_snapshot\n'
                'engine,sessions=_control_session_factory()\n'
                'try:\n'
                ' with sessions() as session:\n'
                '  print("\\t".join(drain_snapshot(session,worker_container_id=sys.argv[1],worker_env_state=sys.argv[2])))\n'
                'finally:\n engine.dispose()\n'
            )
            if kind == 'deploy':
                code = (
                    'import json,sys\nfrom app.cli import _control_session_factory\n'
                    'from app.proxmox.control import status,drain_snapshot\n'
                    'engine,sessions=_control_session_factory()\n'
                    'try:\n'
                    ' with sessions() as session:\n'
                    '  control=status(session).values\n'
                    '  drain=drain_snapshot(session,worker_container_id=sys.argv[1],worker_env_state=sys.argv[2])\n'
                    '  print(json.dumps({"control":control,"drain":drain},sort_keys=True))\n'
                    'finally:\n engine.dispose()\n'
                )
            expected = (fence + '\t' + ('BLOCKED' if db_enabled else 'CONFIRMED')).encode()
            result = external.reader.run(['docker', 'exec', api['Id'],
                '/usr/local/bin/remote-ops-runtime-env', 'python', '-c', code,
                ids[0], 'ENABLED' if db_enabled else 'STOPPED'], timeout=30)
            if kind == 'deploy':
                facts = json.loads(result)
                control = facts['control']
                if (control.get('enabled') is not db_enabled
                        or control.get('schema_ok') is not True or control.get('db_time_ok') is not True
                        or any(control.get(key) is not False for key in (
                            'time_block', 'circuit_active', 'owner_present', 'claim_active', 'pending_present'))
                        or facts.get('drain') != [fence, 'BLOCKED' if db_enabled else 'CONFIRMED']):
                    _fail('DEPLOY_CONTROL_BACKEND_UNKNOWN')
            elif result.strip() != expected:
                _fail('CONFIG_CONTROL_DRAIN_UNKNOWN')
            if os.path.lexists(gate):
                _fail('CONFIG_CONTROL_DRAIN_UNKNOWN')
            if read_ordinary(_trusted_file(adapter.root / '.env'), private=True) != raw:
                _fail('CONFIG_CONTROL_ENV_CHANGED')
            adapter.last_observation_evidence = {'basis': 'STATUS_ENV_WORKER_BACKEND_DRAIN_GATE',
                'source_commit': plan.source_commit, 'revision': plan.target_revision,
                'kind': kind, 'operation_id': plan.operation_id}
            return ControlObservation(enabled == 'true', db_enabled, worker_state, db_enabled, False)
        except (OSError, ReleaseError, KeyError, ValueError, TypeError) as exc:
            adapter.last_observation_evidence = {'reason': getattr(exc, 'code', kind.upper() + '_CONTROL_OBSERVATION_UNKNOWN')}
            return unknown

    def _config_origin_path(self, revision):
        return self.registry_root / 'config-origins' / (revision.revision+'.json')

    def _committed_config_origin(self, adapter, revision):
        """Stable config authority plus separately advancing control authority."""
        path = self._config_origin_path(revision)
        owner_path = self.registry_root / 'owner/current.json'
        if not path.exists():
            # Historical deployments have no new config-origin record. A
            # normal config/control owner must never fall back after losing it.
            if owner_path.exists():
                owner = read_private_json(_trusted_file(owner_path))
                if owner.get('producer') in {'control_complete', 'owner_restore'}:
                    _fail('CONFIG_ORIGIN_MISSING')
                if owner.get('producer') == 'config_apply':
                    operation = str(uuid.UUID(owner['operation_id']))
                    context = read_private_json(_trusted_file(self.registry_root/'journal'/(operation+'.json')))
                    if context.get('kind') == 'config':
                        _fail('CONFIG_ORIGIN_MISSING')
                    historical = context.get('plan', {})
                    if (context.get('kind') != 'deploy' or historical.get('target_revision') != revision.revision
                            or historical.get('source_commit') != revision.source.source_commit
                            or historical.get('version_root') != revision.source.version_root):
                        _fail('CONFIG_ORIGIN_MISSING')
                elif owner.get('producer') != 'initial_import':
                    _fail('CONFIG_ORIGIN_MISSING')
            return None
        _trusted_directory(path.parent)
        origin = read_private_json(_trusted_file(path))
        operation = str(uuid.UUID(origin['operation_id']))
        context = read_private_json(_trusted_file(self.registry_root/'journal'/(operation+'.json')))
        plan = OperationPlan.from_value(context['plan'])
        effects = read_ordinary(_trusted_file(self.registry_root/'journal'/operation/'effects.json'), private=True)
        if (origin.get('version') != 1 or origin.get('environment') != self.environment
                or origin.get('revision') != revision.revision or origin.get('revision_fingerprint') != revision.fingerprint
                or origin.get('source_commit') != revision.source.source_commit
                or origin.get('version_root') != revision.source.version_root or origin.get('project') != adapter.project
                or origin.get('plan_sha256') != sha256(canonical_bytes(plan.as_dict()))
                or origin.get('effects_sha256') != sha256(effects)
                or context.get('operation_id') != operation or plan.operation_id != operation
                or context.get('status') != 'COMMITTED' or context.get('effect_completed') is not True
                or plan.kind != 'config' or plan.target_revision != revision.revision
                or plan.environment != self.environment or plan.project != adapter.project
                or plan.source_commit != revision.source.source_commit
                or plan.version_root != revision.source.version_root or Path(plan.version_root) != adapter.root):
            _fail('CONFIG_ORIGIN_INVALID')
        effect = json.loads(effects)
        if (effect.get('operation_id') != operation or effect.get('target_revision') != revision.revision
                or effect.get('source_commit') != plan.source_commit or effect.get('version_root') != plan.version_root
                or effect.get('status') != 'EFFECTS_CONFIRMED'):
            _fail('CONFIG_ORIGIN_INVALID')
        owner = read_private_json(_trusted_file(owner_path))
        owner_operation = str(uuid.UUID(owner['operation_id']))
        owner_raw = bytes.fromhex(owner['raw_hex'])
        current_raw = read_ordinary(_trusted_file(adapter.root/'.env'), private=True)
        historical_values = parse_env(owner_raw.decode('utf-8'))
        current_values = parse_env(current_raw.decode('utf-8'))
        historical_capability = historical_values.pop(CONTROLLED_CAPABILITY_KEY, None)
        current_capability = current_values.pop(CONTROLLED_CAPABILITY_KEY, None)
        if (owner.get('trusted') is not True or owner.get('completed') is not True or owner.get('accepted') is not True
                or owner.get('owner_uid') != 0 or owner.get('key') != CONTROLLED_CAPABILITY_KEY
                or owner.get('config_revision') != revision.revision or owner.get('source_commit') != plan.source_commit
                or owner.get('version_root') != plan.version_root or owner.get('raw_sha256') != sha256(owner_raw)
                or historical_capability not in {'true', 'false'} or current_capability not in {'true', 'false'}
                or owner.get('value') is not (historical_capability == 'true')
                or historical_values != dict(revision.values) or current_values != dict(revision.values)):
            _fail('CONFIG_CONTROL_OWNER_INVALID')
        producer = owner.get('producer')
        if producer == 'config_apply':
            if owner_operation != operation:
                _fail('CONFIG_CONTROL_OWNER_INVALID')
        elif producer in {'control_complete', 'owner_restore'}:
            control = read_private_json(_trusted_file(self.registry_root/'journal'/(owner_operation+'.json')))
            if (control.get('operation_id') != owner_operation or control.get('environment') != self.environment
                    or control.get('project') != adapter.project or control.get('config_revision') != revision.revision
                    or control.get('source_commit') != plan.source_commit or control.get('version_root') != plan.version_root):
                _fail('CONFIG_CONTROL_OWNER_INVALID')
            if producer == 'control_complete':
                expected = 'ENABLE_CONFIRMED' if control.get('action') == 'enable' else 'DISABLE_DRAIN_CONFIRMED'
                if (control.get('kind') != 'pve' or control.get('action') not in {'enable', 'disable'}
                        or control.get('status') not in {'PASS', 'FINALIZATION_PENDING'}
                        or control.get('revision_fingerprint') != revision.fingerprint
                        or control.get('control_code') != expected or control.get('control_receipt', {}).get('RESULT') != 'PASS'
                        or control.get('target_env_sha256') != sha256(owner_raw)
                        or control.get('target_env_hex') != owner_raw.hex()):
                    _fail('CONFIG_CONTROL_OWNER_INVALID')
            elif (control.get('kind') != 'owner' or control.get('operation') != 'owner-restore'
                    or control.get('status') != 'COMMITTED' or control.get('owner_published') is not True
                    or control.get('target_sha256') != sha256(owner_raw) or control.get('target_raw_hex') != owner_raw.hex()):
                _fail('CONFIG_CONTROL_OWNER_INVALID')
        else:
            _fail('CONFIG_CONTROL_OWNER_INVALID')
        return plan

    def _legacy_admission_reader(self, fields: Mapping[str, str]) -> bool | None:
        if fields.get("RESULT") != "PASS" or fields.get("CODE") != "STATUS_OK":
            return None
        return {
            "CONFIRMED_TRUE": True,
            "CONFIRMED_FALSE": False,
        }.get(fields.get("FENCE_STATE"))

    def _legacy_window_allowed(
        self, root: Path, parent_lock: Any, journal_path: Path
    ) -> bool:
        legacy = self._control_legacy_layout or self._selected_legacy_layout
        if legacy is None or legacy.source_commit is None:
            return False
        if not (
            getattr(parent_lock, "active", False)
            and getattr(parent_lock, "kind", None) == "high"
            and getattr(parent_lock, "order", None) == 1
        ):
            return False
        bound_roots = {str(Path(root).resolve()), str(Path(legacy.root).resolve())}
        current = self.store.current()
        if current is None:
            return False
        try:
            revision = self.store.read_revision(current.revision)
            if (
                revision.source.source_commit != legacy.source_commit
                or str(Path(revision.source.version_root).resolve()) not in bound_roots
            ):
                return False
            active = self.store.read_active_selection()
            if isinstance(active, Mapping) and (
                active.get("source_commit") != legacy.source_commit
                or str(Path(str(active.get("version_root", ""))).resolve())
                not in bound_roots
            ):
                return False
            record = read_private_json(
                self.registry_root / LEGACY_WINDOW_FILE, expected_uid=0
            )
            journal = read_private_json(journal_path, expected_uid=0)
        except (OSError, ReleaseError, ValueError, TypeError):
            return False
        if not isinstance(record, Mapping) or not isinstance(journal, Mapping):
            return False
        try:
            opens = datetime.fromisoformat(
                str(record.get("opens_at")).replace("Z", "+00:00")
            )
            expires = datetime.fromisoformat(
                str(record.get("expires_at")).replace("Z", "+00:00")
            )
        except (TypeError, ValueError):
            return False
        plan = journal.get("plan") if isinstance(journal, Mapping) else None
        project = (
            plan.get("project") if isinstance(plan, Mapping) else journal.get("project")
        )
        kind = (
            plan.get("kind", journal.get("kind"))
            if isinstance(plan, Mapping)
            else journal.get("kind")
        )
        if kind == "deploy" and isinstance(plan, Mapping):
            metadata = plan.get("metadata")
            if not isinstance(metadata, Mapping):
                return False
            source = metadata.get("previous_source_commit")
            version_root = metadata.get("previous_version_root")
            target_source = plan.get("source_commit")
            target_root = plan.get("version_root")
        elif kind == "pve":
            if journal.get("action") not in {"enable", "disable"}:
                return False
            source = legacy.source_commit
            version_root = str(root)
            target_source = source
            target_root = version_root
        elif kind == "config" and isinstance(plan, Mapping):
            source = plan.get("source_commit")
            version_root = plan.get("version_root")
            target_source = source
            target_root = version_root
        else:
            return False
        return (
            isinstance(record, Mapping)
            and record.get("status") == "APPROVED"
            and record.get("contract") == "GOV04"
            and record.get("exclusive") is True
            and record.get("environment") == self.environment
            and str(Path(str(record.get("version_root", ""))).resolve()) in bound_roots
            and record.get("source_commit") == legacy.source_commit
            and record.get("operation_id") == journal.get("operation_id")
            and record.get("project") == project
            and source == legacy.source_commit
            and str(Path(str(version_root)).resolve()) in bound_roots
            and record.get("target_source_commit") == target_source
            and str(Path(str(record.get("target_version_root", ""))).resolve())
            == str(Path(str(target_root)).resolve())
            and opens.tzinfo is not None
            and expires.tzinfo is not None
            and opens <= datetime.now(timezone.utc) < expires
        )

    def _verify_material_for_scope(self, root, *, expected_source=None):
        try:
            return verify_release(root, expected_source=expected_source)
        except ReleaseError:
            current=self.store.current()
            if current is None:raise
            source=self.store.read_revision(current.revision).source
            if (Path(source.version_root)!=Path(root)
                    or expected_source is not None and source.source_commit!=expected_source):raise
            from .source_material import verify_bound_source
            return verify_bound_source(Path(root),source)

    def _target_adapter(self, plan: OperationPlan) -> ActionAdapter:
        self._validate_target_layout(self.store.read_revision(plan.target_revision), Path(plan.version_root))
        if self._injected_adapter is not None:
            adapter = self._injected_adapter
        else:
            adapter, project = self._build_adapter(Path(plan.version_root))
            if project != plan.project:
                _fail("COMPOSE_PROJECT_INVALID")
        self.adapter = adapter
        binding = getattr(self, '_native_controller_binding', None)
        if binding is not None:
            adapter.native_controller_binding = binding
        adapter.config_operation_plan = None
        adapter.deploy_operation_plan = None
        if plan.kind == 'config':
            adapter.config_operation_plan = plan
        elif plan.metadata.get('schema_transition'):
            # During the transition current still points at the source while
            # native facts must already be observed through the target adapter.
            adapter.config_operation_plan = replace(plan,kind='config')
        elif plan.kind == 'deploy' and plan.metadata.get('profile') == 'ordinary' and plan.base_revision:
            adapter.deploy_operation_plan = plan
        if self.owner_controller is not None:
            self.owner_controller.adapter = adapter
        return adapter

    def _schema_source_adapter(self, source: Mapping[str, Any]) -> ActionAdapter:
        if self._injected_adapter is not None:
            return self._injected_adapter
        adapter,_project=self._build_adapter(Path(source['root']))
        current=self.store.current()
        if current is None:_fail('SCHEMA_SOURCE_IDENTITY_MISSING')
        identity=self.store.read_revision(current.revision).source
        if identity.version_root!=source['root'] or identity.source_commit!=source['source_commit']:
            _fail('SCHEMA_SOURCE_IDENTITY_MISMATCH')
        def verify(root,expected_source=None):
            if expected_source!=identity.source_commit or Path(root)!=Path(identity.version_root):
                _fail('SCHEMA_SOURCE_IDENTITY_MISMATCH')
            from .source_material import verify_bound_source
            return verify_bound_source(Path(root),identity)
        adapter.bound_source_material_verifier=verify
        return adapter

    def status(self) -> Mapping[str, Any]:
        self._ensure_runtime()
        raw = self.engine.status()
        current = raw.get("last_committed_revision")
        active = raw.get("active_deployment")
        journal = raw.get("journal")
        actual = raw.get("actual", {})
        current_projection = _plain(current) if current is not None else None
        if current is not None:
            current_projection["source_commit"] = self.store.read_revision(
                current.revision
            ).source.source_commit
        result = {
            "status": "OK",
            "environment": self.environment,
            "version_root": str(self.version_root),
            "current_config": current_projection,
            "active_deployment": _redact_projection(active)
            if isinstance(active, Mapping)
            else None,
            "journal": {
                key: journal.get(key)
                for key in ("operation_id", "status", "phase", "kind")
                if isinstance(journal, Mapping) and key in journal
            },
            "actual": {
                key: actual.get(key)
                for key in (
                    "env_enabled",
                    "db_enabled",
                    "worker_state",
                    "admission",
                    "inflight",
                )
                if key in actual
            },
        }

        old_id = active.get('superseded_operation_id') if isinstance(active, Mapping) else None
        if not old_id and isinstance(journal, Mapping):
            old_id = journal.get('superseded_operation_id')
        if old_id:
            from .operations import validate_supersession_link
            _link, old, child, _approval = validate_supersession_link(self.registry_root / 'journal', str(old_id))
            result['supersession'] = {
                'original_operation_id': old_id, 'original_status': old['status'],
                'original_phase': old.get('migration_phase'), 'original_history_preserved': True,
                'operation_id': child['operation_id'], 'status': child['status'],
                'phase': child.get('supersession_phase'),
                'retained_dependencies': {role: {
                    'material_source_commit': child['plan']['metadata']['previous_source_commit'],
                    'creation_version_root': child['plan']['metadata']['previous_version_root'],
                    'image_id': obj['image_id'], 'container_source_label': obj.get('source_commit'),
                } for role, obj in child['data_receipt']['objects'].items()},
            }
        return result

    def logs(self, services: Sequence[str] = ()) -> Mapping[str, Any]:
        self._ensure_runtime()
        lines = self.engine.logs(services)
        reasons: dict[str, int] = {}
        line_count = 0
        for line in lines:
            if isinstance(line, str) and re.fullmatch(r"LINES=[0-9]+", line):
                line_count = int(line.split("=", 1)[1])
            elif line in {"LOGS_READ", "LOGS_READ_FAILED"}:
                reasons[line] = reasons.get(line, 0) + 1
        return {
            "status": "FAIL" if "LOGS_READ_FAILED" in reasons else "OK",
            "affected_services": list(services),
            "log_lines_examined": line_count,
            "reason_counts": reasons,
        }

    def pve(
        self, action: str = "status", *, request: Mapping[str, Any] | None = None
    ) -> Any:
        self._ensure_runtime()
        if action in {"restore-preserve", "restore-off"}:
            state = self._owner_state(request or {})
            result = self.engine.owner_restore(
                state,
                final_state="preserve" if action == "restore-preserve" else "off",
            )
            return _redact_projection(result.__dict__)
        if action not in {"status", "enable", "disable"}:
            _fail("PVE_ACTION_INVALID")
        result = self.engine.pve(action)
        if isinstance(result, (ActionOutcome, ControlObservation)):
            return _redact_projection(result.__dict__)
        return _redact_projection(result.as_dict())

    def registration_source_prepare(self, *, declarations: Path, state: str, output: Path) -> Mapping[str, Any]:
        from .c2_producer import DockerSourceReader, produce
        current=self.store.current()
        if current is None: _fail('CONFIG_CURRENT_MISSING')
        active=self.store.read_revision(current.revision)
        runtime_root=Path(active.source.version_root)
        material=self.material_verifier(self.version_root)
        schema={x['service']:x['heads'] for x in material.version_record['required_db_schemas']}
        if schema.get('backend') not in (
            ['20261019_0026'], ['20261029_0027'], ['20261121_0028'], ['20261124_0029'],
            [BACKEND_0030], [BACKEND_0031], [BACKEND_0032], [BACKEND_0033], [BACKEND_0034], [BACKEND_0035], [BACKEND_0036], [BACKEND_0037], [BACKEND_0038], [BACKEND_0039], [BACKEND_0040], [BACKEND_0041],
        ):
            _fail('REGISTRATION_TARGET_SCHEMA_UNSUPPORTED')
        if state=='ACTIVE' and (runtime_root!=self.version_root or active.source.source_commit!=material.layout.source_commit):
            _fail('REGISTRATION_ACTIVATION_TARGET_NOT_RUNNING')
        catalog_path=Path(active.values['GUACAMOLE_CONNECTION_CATALOG_HOST_PATH'])
        if not catalog_path.is_absolute(): catalog_path=runtime_root/catalog_path
        _trusted_file(declarations)
        _trusted_directory(output.parent)
        reader=DockerSourceReader(runtime_root,active.values['COMPOSE_PROJECT_NAME'])
        return produce(reader=reader,catalog_path=catalog_path,declarations_path=declarations,
            output=output,environment=self.environment,version_root=self.version_root,
            source_commit=material.layout.source_commit,state=state,
            provider_values=active.values,pve_host_mapping=active.pve_host_mapping)

    def config_import(self, *, snapshot: Path, revision: str, registration_source: Path | None = None) -> Mapping[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", revision):
            _fail("CONFIG_REVISION_INVALID")
        snapshot = _trusted_file(snapshot, code="CONFIG_SNAPSHOT_INVALID")
        self.registry_root.mkdir(mode=0o700, exist_ok=True)
        self._trusted_environment_root(self.registry_root)
        payload = read_private_json(snapshot, expected_uid=0)
        if not isinstance(payload, Mapping):
            _fail("CONFIG_SNAPSHOT_INVALID")
        if payload.get("environment", self.environment) != self.environment:
            _fail("CONFIG_INPUT_IDENTITY_MISMATCH")
        source_payload = payload.get("source")
        values = payload.get("values")
        if not isinstance(source_payload, Mapping) or not isinstance(values, Mapping):
            _fail("CONFIG_SNAPSHOT_INVALID")
        source = SourceIdentity(
            version_root=str(source_payload.get("version_root", "")),
            source_commit=str(source_payload.get("source_commit", "")),
            material_digest=source_payload.get("material_digest"),
        )
        from .c2_config import KEYS, validate_proof
        values=dict(values)
        if self.store.current() is not None:
            inherited=self.store.read_revision(self.store.current().revision).values
            for key in KEYS:
                if key in inherited: values.setdefault(key,inherited[key])
        if registration_source is not None:
            supplied=read_private_json(_trusted_file(registration_source))
            if set(supplied)!=set(KEYS): _fail('REGISTRATION_SOURCE_INVALID')
            values.update(supplied)
        actual = ActualConfigSnapshot(
            environment=self.environment,
            source=source,
            values=values,
            role_values=payload.get("role_values", {}),
            sampled_at=payload.get("sampled_at"),
            pve_host_mapping=payload.get('pve_host_mapping',
                self.store.read_revision(self.store.current().revision).pve_host_mapping
                if self.store.current() is not None else None),
        )
        from .config import import_actual

        draft = import_actual(actual, environment=self.environment, source=source)
        if self._complete_material_required:
            material = self.material_verifier(self.version_root)
            layout = material.layout
            target_source = SourceIdentity(
                version_root=str(self.version_root),
                source_commit=str(layout.source_commit),
                material_digest=sha256(canonical_bytes(material.version_record)),
            )
            if (
                source.version_root != target_source.version_root
                or source.source_commit != target_source.source_commit
            ):
                self._assert_accepted_baseline_source(source)
            draft = replace(draft, source=target_source)
            generated = self._material_config_fields(
                material.version_record, self.version_root
            )
            projection_source = source
            projection_base_values = draft.values
            projection_roles = draft.role_values
            reference_fields = {}
            if source.source_commit == LEGACY_SOURCE_COMMIT:
                # Registration keeps the immutable package identity. Compose
                # relative binds were actually resolved under deploy/p2-003;
                # use that verified runtime root only for path projection.
                legacy_root = Path(source.version_root)
                if legacy_root.name != 'p2-003':
                    legacy_root = legacy_root / 'deploy/p2-003'
                legacy_layout = self._accepted_legacy_layout(legacy_root)
                # The accepted actual Guac bind can live outside the control
                # root. Only this fixed script may be projected, and only
                # when actual, immutable 1ff and target bytes agree.
                projection_base_values = _legacy_guac_projection_base_values(
                    actual_roles=draft.role_values, base_values=draft.values,
                    legacy_layout=legacy_layout, target_root=self.version_root,
                )
                projection_roles = _legacy_target_role_expectations(
                    actual_roles=draft.role_values, base_values=draft.values,
                    target_values=self._apply_material_config_fields(draft.values, generated),
                    legacy_layout=legacy_layout, verified_material=material,
                )
                projection_source = replace(source, version_root=str(legacy_layout.runtime_root))
                from .config import SECRET_BINDINGS
                # Preserve physical Secret references across the root change.
                # A relative old reference denotes the verified legacy runtime
                # directory; retaining its spelling at the new root changes it.
                for binding in SECRET_BINDINGS:
                    value=draft.values.get(binding.source_key)
                    if isinstance(value,str) and value and not os.path.isabs(value):
                        reference_fields[binding.source_key]=os.path.normpath(
                            os.path.join(str(legacy_layout.runtime_root),value))
            target_values = self._apply_material_config_fields(
                {**draft.values, **reference_fields}, generated
            )
            target_values, projection_roles = project_ldap_login_config(
                material.version_record, target_values, projection_roles
            )
            planned_roles = project_generated_material_role_expectations(
                projection_roles, base_values=projection_base_values,
                target_values=target_values,
                base_source=projection_source, target_source=target_source,
                guac_db_image=material.version_record.get("guac_db_image"),
            )
            planned_roles = _asset_store_roles(
                planned_roles, target_values.get("COMPOSE_PROJECT_NAME"),
                enabled=material.version_record.get("static_materials_profile") in ASSET_STORE_PROFILES,
            )
            draft = replace(
                draft,
                values=target_values,
                field_sources={
                    **{key: origin for key, origin in draft.field_sources.items()
                       if key in target_values},
                    **{key: "version" for key in generated},
                },
                role_values=planned_roles,
            )
        current = self.store.current()
        if current is not None:
            base = self.store.read_revision(current.revision)
            if (base.source == draft.source
                    and base.values.get('BROWSER_TRANSPORT_MODE') != draft.values.get('BROWSER_TRANSPORT_MODE')):
                selector = browser_mode_template_transition(
                    base.values, draft.values, source=draft.source,
                    approved_fields=('BROWSER_TRANSPORT_MODE', 'BROWSER_NGINX_TEMPLATE'))
                # Only a new, validated mode import is canonicalized. Historical
                # ConfigRevision/ConfigPlan mappings and their digests are intact.
                draft = replace(draft, values={**draft.values, 'BROWSER_NGINX_TEMPLATE': selector})
        result = ConfigRevision.from_draft(revision, draft)
        self._validate_target_layout(result, self.version_root)
        validate_proof(result.values,environment=self.environment,version_root=self.version_root,
                       source_commit=result.source.source_commit,pve_host_mapping=result.pve_host_mapping)
        if self.store.revisions.exists() and self.store.revisions.is_symlink():
            _fail("CONFIG_REVISION_PATH_INVALID")
        self.store.revisions.mkdir(mode=0o700, exist_ok=True)
        path = self.store.revisions / f"{revision}.json"
        _write_private_json(path, result.to_mapping())
        return {"status": "IMPORTED", "revision": revision, "output_path": str(path)}

    def _assert_accepted_baseline_source(self, source: SourceIdentity) -> None:
        current = self.store.current()
        if current is None:
            _fail("CONFIG_SOURCE_IDENTITY_UNKNOWN")
        revision = self.store.read_revision(current.revision)
        if (
            revision.source.version_root != source.version_root
            or revision.source.source_commit != source.source_commit
        ):
            _fail("CONFIG_SOURCE_IDENTITY_UNACCEPTED")
        active = self.store.read_active_selection()
        if isinstance(active, Mapping) and (
            active.get("version_root") != source.version_root
            or active.get("source_commit") != source.source_commit
        ):
            _fail("CONFIG_SOURCE_IDENTITY_UNACCEPTED")

    def configplan(
        self,
        *,
        base_revision: str,
        target_revision: str,
        allowed_fields: Sequence[str],
        need_drain: Sequence[str] = (),
        plan_id: str | None = None,
        output: Path | None = None,
    ) -> Mapping[str, Any]:
        config_plan = self._make_config_plan(
            base_revision=base_revision,
            target_revision=target_revision,
            allowed_fields=allowed_fields,
            plan_id=plan_id,
        )
        self._validate_target_layout(
            self.store.read_revision(config_plan.target_revision), self.version_root
        )
        operation_plan = self._operation_config_plan(config_plan)
        result = {
            "config_plan": config_plan.to_mapping(),
            "operation_plan": operation_plan.as_dict(),
        }
        if output is not None:
            _write_private_json(output, result)
            return {
                "status": "PLANNED",
                "plan_id": config_plan.plan_id,
                "output_path": str(output),
            }
        return result

    def config_prepare(self, *, target_revision: str, operation_id: str | None = None) -> Mapping[str, Any]:
        from .c2_config import validate_proof
        c2_revision=self.store.read_revision(target_revision)
        validate_proof(c2_revision.values,environment=self.environment,version_root=self.version_root,
                       source_commit=c2_revision.source.source_commit,live=True,pve_host_mapping=c2_revision.pve_host_mapping)
        """Configure a new material target without changing the committed pointer."""
        revision = self.store.read_revision(target_revision)
        self._validate_target_layout(revision, self.version_root)
        active = self.store.read_active_selection()
        if active and Path(str(active.get('version_root', ''))).resolve() == self.version_root.resolve():
            _fail('CONFIG_PREPARE_ACTIVE_TARGET')
        operation_id = operation_id or str(uuid.uuid4())
        try:
            if str(uuid.UUID(operation_id)) != operation_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            _fail('OPERATION_ID_INVALID')
        self._ensure_renderer()
        stage = self.registry_root / 'preparations' / operation_id
        metadata_path = stage / 'metadata.json'
        configured_path = self.version_root / 'config' / 'CONFIGURED.json'
        with HighMutex(self.engine.high_lock_path) as high:
            high.assert_valid()
            self.engine._assert_no_pending()
            active = self.store.read_active_selection()
            if active and Path(str(active.get('version_root', ''))).resolve() == self.version_root.resolve():
                _fail('CONFIG_PREPARE_ACTIVE_TARGET')
            current = self.store.current()
            base_revision = current.revision if current else None
            if active and current is None:
                _fail('CONFIG_CURRENT_MISSING')
            if metadata_path.exists():
                metadata = read_private_json(metadata_path)
                if (metadata.get('target_revision') != target_revision
                        or metadata.get('source_commit') != revision.source.source_commit
                        or metadata.get('version_root') != str(self.version_root)
                        or metadata.get('base_revision') != base_revision):
                    _fail('CONFIG_PREPARE_STALE')
                env_data = read_ordinary(stage / '.env', private=True)
                compose_data = read_ordinary(stage / 'docker-compose.yml', private=True)
            else:
                if configured_path.exists() or (self.version_root / '.env').exists() or (self.version_root / 'docker-compose.yml').exists():
                    _fail('CONFIG_PREPARE_TARGET_EXISTS')
                source = revision.source
                if current is None and not active:
                    class InitialCapability:
                        def resolve(self, **request):
                            return CapabilityObservation(key=CONTROLLED_CAPABILITY_KEY, value=False,
                                resolver='inherit_active', validated=True, source_commit=request['source_commit'],
                                config_revision=request['config_revision'])
                    resolver = InitialCapability()
                else:
                    resolver = self.resolver
                template = read_ordinary(self.version_root / 'templates/docker-compose.yml').decode('utf-8')
                rendered = build_compose_render(template, revision, renderer=self.renderer, capability_resolver=resolver)
                env_data = rendered.env_text.encode('utf-8')
                compose_data = rendered.compose_text.encode('utf-8')
                stage.mkdir(mode=0o700, parents=True, exist_ok=False)
                atomic_write(stage / '.env', env_data, replace=False)
                atomic_write(stage / 'docker-compose.yml', compose_data, replace=False)
                metadata = {'operation_id': operation_id, 'status': 'STAGED', 'base_revision': base_revision,
                            'target_revision': target_revision, 'source_commit': source.source_commit,
                            'version_root': str(self.version_root), 'revision_fingerprint': revision.fingerprint,
                            'env_sha256': sha256(env_data), 'compose_sha256': sha256(compose_data),
                            'render_sha256': rendered.compose_fingerprint}
                atomic_write(metadata_path, canonical_bytes(metadata), replace=False)
            if (metadata.get('revision_fingerprint') != revision.fingerprint
                    or sha256(env_data) != metadata.get('env_sha256')
                    or sha256(compose_data) != metadata.get('compose_sha256')):
                _fail('CONFIG_PREPARE_STALE')
            for path, data in ((self.version_root / '.env', env_data),
                               (self.version_root / 'docker-compose.yml', compose_data)):
                high.assert_valid()
                if path.exists():
                    if read_ordinary(path, private=True) != data:
                        _fail('CONFIG_PREPARE_EXTERNAL_DRIFT')
                else:
                    atomic_write(path, data, replace=False)
            record = {**metadata, 'status': 'CONFIGURED'}
            configured_path.parent.mkdir(mode=0o700, exist_ok=True)
            if configured_path.exists():
                if read_private_json(configured_path) != record:
                    _fail('CONFIG_PREPARE_EXTERNAL_DRIFT')
            else:
                atomic_write(configured_path, canonical_bytes(record), replace=False)
            atomic_write(metadata_path, canonical_bytes(record))
        return {'status': 'CONFIGURED', 'operation_id': operation_id, 'revision': target_revision,
                'version_root': str(self.version_root), 'source_commit': revision.source.source_commit}

    def deployplan(
        self,
        *,
        target_revision: str,
        services: Sequence[str] = (),
        need_drain: Sequence[str] = ("pve",),
        version_root: Path | None = None,
        output: Path | None = None,
        profile: str = 'ordinary',
    ) -> Mapping[str, Any]:
        revision = self.store.read_revision(target_revision)
        root = (
            self._select_version_root(version_root)
            if version_root
            else self.version_root
        )
        material = self._validate_target_layout(revision, root)
        current = self.store.current()
        source_revision = self.store.read_revision(current.revision) if current else None
        activates_access = self._require_hospital_access_policy(source_revision, revision, deploy=True)
        if activates_access and (source_revision is None or not self._complete_material_required
                                 or profile == "legacy-migrate"):
            _fail("SCHEMA_HOSPITAL_ACCESS_MUST_BE_STAGED")
        env_raw = read_ordinary(root / ".env", private=True)
        actual = parse_env(env_raw.decode("utf-8"), schema=DEFAULT_SCHEMA)
        actual.pop(CONTROLLED_CAPABILITY_KEY, None)
        if actual != dict(revision.values):
            _fail("CONFIG_TARGET_NOT_CONFIGURED")
        compose_raw = read_ordinary(root / "docker-compose.yml", private=True)
        configured = read_private_json(root / 'config' / 'CONFIGURED.json')
        if (configured.get('status') != 'CONFIGURED'
                or configured.get('target_revision') != revision.revision
                or configured.get('source_commit') != revision.source.source_commit
                or configured.get('version_root') != str(root)
                or configured.get('revision_fingerprint') != revision.fingerprint
                or configured.get('env_sha256') != sha256(env_raw)
                or configured.get('compose_sha256') != sha256(compose_raw)
                or configured.get('base_revision') != (current.revision if current else None)):
            _fail('CONFIG_TARGET_NOT_CONFIGURED')
        if current is None and parse_env(env_raw.decode('utf-8'), schema=DEFAULT_SCHEMA).get(CONTROLLED_CAPABILITY_KEY) != 'false':
            _fail('CONFIG_INITIAL_CAPABILITY_INVALID')
        active = self.store.read_active_selection()
        if profile == 'legacy-migrate':
            from .legacy import MIGRATION_ROLES, LEGACY_SOURCE
            if (current is None or not active or active.get('source_commit') != LEGACY_SOURCE
                    or self.store.read_revision(current.revision).source.source_commit != LEGACY_SOURCE
                    or (services and set(services) != set(MIGRATION_ROLES))):
                _fail('LEGACY_MIGRATION_PLAN_INVALID')
            self._accepted_legacy_layout(Path(str(active['version_root'])) / 'deploy/p2-003')
            services = MIGRATION_ROLES
        elif profile not in {'ordinary', 'retained-rollback'}:
            _fail('DEPLOY_PROFILE_INVALID')
        if profile == 'retained-rollback' and (current is None or not self._complete_material_required):
            _fail('SCHEMA_RETAINED_ROLLBACK_SOURCE_REQUIRED')
        if profile in {"ordinary", "retained-rollback"} and current is not None and self._complete_material_required:
            self._require_guac_db_volume(
                self.store.read_revision(current.revision), revision, material,
                upgrade_services=services,
            )
        default_services = not services
        if default_services:
            services = ('app-mysql', 'api', 'frontend', 'sync-worker', 'revoke-worker',
                        'gateway-db', 'gateway', 'gateway-worker', 'guac-db', 'guacd', 'guacamole')
            if parse_env(env_raw.decode('utf-8'), schema=DEFAULT_SCHEMA).get(CONTROLLED_CAPABILITY_KEY) == 'true':
                services = (*services, 'proxmox-refresh-worker')
        if current and self._complete_material_required:
            self._require_guacd_replacement(
                self.store.read_revision(current.revision), revision, services
            )
        if self._complete_material_required and profile != "legacy-migrate":
            self._require_asset_store_transition(source_revision, revision, material, services)
        self._require_registration_staged_for_guacamole(services)
        plan = self.engine.plan_deployment(
            target_revision=revision.revision,
            version_root=str(root),
            source_commit=revision.source.source_commit,
            project=self._project_for_revision(revision),
            services=services,
            need_drain=need_drain if current else (),
            base_revision=current.revision if current else '',
            metadata={
                'profile': profile,
                "previous_version_root": active.get("version_root")
                if active
                else str(root),
                "previous_source_commit": self.store.read_revision(current.revision).source.source_commit if current else revision.source.source_commit,
                "target_env_sha256": sha256(env_raw),
                "target_compose_sha256": sha256(compose_raw),
            },
        )
        if profile in {'ordinary', 'retained-rollback'} and current is not None and self._complete_material_required:
            from .schema_transition import optional_plan
            plan=optional_plan(
                plan, self.store.read_revision(current.revision),
                default_services=default_services,
            )
        result = {"operation_plan": plan.as_dict()}
        if output is not None:
            _write_private_json(output, result)
            return {
                "status": "PLANNED",
                "operation_id": plan.operation_id,
                "output_path": str(output),
            }
        return result

    def reconcile(
        self,
        *,
        base: Mapping[str, Any],
        current: Mapping[str, Any],
        target: Mapping[str, Any],
        action: str,
        fields: Sequence[str] | None = None,
        target_revision_id: str | None = None,
    ) -> Mapping[str, Any]:
        result = reconcile_config(
            base,
            current,
            target,
            action=action,
            fields=fields,
        )
        current_store = self.store.current()
        if current_store is None:
            _fail("CONFIG_CURRENT_MISSING")
        current_revision = self.store.read_revision(current_store.revision)
        target_revision = (
            self.store.read_revision(target_revision_id) if target_revision_id else None
        )
        revision = None
        if target_revision is not None and action in {"adopt", "restore"}:
            revision_id = "reconcile-" + uuid.uuid4().hex
            revision = ConfigRevision.from_values(
                revision_id,
                self.environment,
                current_revision.source,
                result.values,
                parent_revision=current_revision.revision,
                role_values=current_revision.role_values,
                capability_rules=current_revision.capability_rules,
                pve_host_mapping=current_revision.pve_host_mapping,
            )
            self._require_hospital_access_policy(current_revision, revision)
            if self._complete_material_required:
                material = self._validate_target_layout(revision, self.version_root)
                self._require_guac_db_volume(
                    current_revision, revision, material, observed_values=current,
                )
            self.store.revisions.mkdir(mode=0o700, exist_ok=True)
            _write_private_json(
                self.store.revisions / f"{revision_id}.json", revision.to_mapping()
            )
            config_plan = create_plan(
                current_revision,
                revision,
                allowed_fields=fields or (),
                current_values=current,
            )
            output = (
                self.registry_root
                / "journal"
                / f"reconcile-{config_plan.plan_id}"
                / "plan.json"
            )
            output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            operation_plan = self._operation_config_plan(config_plan)
            _write_private_json(
                output,
                {
                    "config_plan": config_plan.to_mapping(),
                    "operation_plan": operation_plan.as_dict(),
                },
            )
            return {
                "status": "RECONCILED",
                "revision": revision.revision,
                "plan_id": config_plan.plan_id,
                "output_path": str(output),
                "adopted": list(result.adopted),
                "restored": list(result.restored),
            }
        return {
            "status": "RECONCILED",
            "adopted": list(result.adopted),
            "restored": list(result.restored),
        }

    def apply(
        self, plan: Mapping[str, Any] | OperationPlan | ConfigPlan,
        *, before_effect: Callable[[OperationPlan], None] | None = None,
    ) -> Mapping[str, Any]:
        self._ensure_runtime()
        if isinstance(plan, Mapping) and isinstance(plan.get("plan"), str):
            plan_path = Path(str(plan["plan"]))
            plan_path = _trusted_file(plan_path, code="PLAN_PATH_INVALID")
            loaded = read_private_json(plan_path, expected_uid=0)
            if not isinstance(loaded, Mapping):
                _fail("PLAN_INVALID")
            plan = loaded
        if isinstance(plan, ConfigPlan):
            operation_plan = self.engine.plan_config(
                config_plan=plan,
                project=self._project_for_revision(
                    self.store.read_revision(plan.target_revision)
                ),
                metadata={
                    "requires_file_publish": True,
                    "config_plan": plan.to_mapping(),
                },
            )
        elif isinstance(plan, OperationPlan):
            operation_plan = plan
        else:
            operation_value = (
                plan.get("operation_plan") if isinstance(plan, Mapping) else None
            )
            if isinstance(operation_value, Mapping):
                operation_plan = OperationPlan.from_value(operation_value)
                config_value = (
                    plan.get("config_plan") if isinstance(plan, Mapping) else None
                )
                if operation_plan.kind == "config":
                    if not isinstance(config_value, Mapping):
                        _fail("CONFIG_PLAN_MISSING")
                    config_plan = self._config_plan_from_mapping(config_value)
                    metadata_plan = operation_plan.metadata.get("config_plan")
                    if (
                        not isinstance(metadata_plan, Mapping)
                        or metadata_plan.get("plan_fingerprint")
                        != config_plan.plan_fingerprint
                    ):
                        _fail("CONFIG_PLAN_STALE")
                    if (
                        operation_plan.version_root != config_plan.source.version_root
                        or operation_plan.source_commit
                        != config_plan.source.source_commit
                    ):
                        _fail("CONFIG_PLAN_IDENTITY_MISMATCH")
                elif operation_plan.kind == "deploy":
                    root = self._select_version_root(Path(operation_plan.version_root))
                    revision = self.store.read_revision(operation_plan.target_revision)
                    self._validate_target_layout(revision, root)
                    current = self.store.current()
                    if (
                        (current.revision if current else '') != operation_plan.base_revision
                        or self._project_for_revision(revision)
                        != operation_plan.project
                        or sha256(read_ordinary(root / ".env", private=True))
                        != operation_plan.metadata.get("target_env_sha256")
                        or sha256(
                            read_ordinary(root / "docker-compose.yml", private=True)
                        )
                        != operation_plan.metadata.get("target_compose_sha256")
                    ):
                        _fail("DEPLOY_PLAN_STALE")
            else:
                config_value = (
                    plan.get("config_plan") if isinstance(plan, Mapping) else None
                )
                if not isinstance(config_value, Mapping):
                    _fail("PLAN_INVALID")
                config_plan = self._config_plan_from_mapping(config_value)
                operation_plan = self.engine.plan_config(
                    config_plan=config_plan,
                    project=self._project_for_revision(
                        self.store.read_revision(config_plan.target_revision)
                    ),
                    metadata={
                        "requires_file_publish": True,
                        "config_plan": config_plan.to_mapping(),
                    },
                )
        if operation_plan.kind == "config":
            config_value = operation_plan.metadata.get("config_plan")
            if not isinstance(config_value, Mapping):
                _fail("CONFIG_PLAN_MISSING")
            config_plan = self._config_plan_from_mapping(config_value)
            expected = self._operation_config_plan(config_plan)
            if (
                operation_plan.services != expected.services
                or operation_plan.need_drain != expected.need_drain
                or operation_plan.project != expected.project
                or operation_plan.metadata != expected.metadata
            ):
                _fail("CONFIG_PLAN_STALE")
        result = (
            self.engine.apply(operation_plan, before_effect=before_effect)
            if before_effect is not None else self.engine.apply(operation_plan)
        )
        return _redact_projection(result.as_dict())

    def _find_supersession(self, operation_id: str) -> str | None:
        """Read the one explicit old->child link; never scan ambient journals."""
        try:
            operation_id = str(uuid.UUID(str(operation_id)))
        except (ValueError, TypeError, AttributeError):
            return None
        path = self.registry_root / 'journal' / operation_id / 'supersession-link.json'
        if not path.exists() and not path.is_symlink():
            return None
        link = self._read_supersession_link(operation_id)
        return str(link['child_operation_id'])

    def _read_supersession_link(self, operation_id: str) -> Mapping[str, Any]:
        """Validate the explicit immutable link through the shared gate."""
        from .operations import OperationError, validate_supersession_link
        try:
            link, _old, _child, _approval = validate_supersession_link(
                self.registry_root / 'journal', operation_id
            )
        except OperationError as exc:
            _fail(exc.code)
        return link

    def _write_supersession_link(
        self, operation_id: str, child: Mapping[str, Any], approval: Mapping[str, Any],
        approval_raw: bytes, approval_identity: Mapping[str, int],
    ) -> Mapping[str, Any]:
        """Create or prove the single O_EXCL old->child binding."""
        old_path = _trusted_file(
            self.registry_root / 'journal' / f'{operation_id}.json',
            code='SUPERSESSION_OLD_JOURNAL_MISSING',
        )
        old_raw = read_ordinary(old_path, expected_uid=0, private=True)
        child_id = str(child['operation_id'])
        child_path = _trusted_file(
            self.registry_root / 'journal' / f'{child_id}.json',
            code='SUPERSESSION_CHILD_JOURNAL_MISSING',
        )
        target = approval['target']
        link = {
            'contract': 'GOV-V2-04K-SUPERSESSION-v1',
            'old_operation_id': operation_id,
            'child_operation_id': child_id,
            'child_journal_path': str(child_path),
            'child_journal_initial_sha256': sha256(read_ordinary(child_path, private=True)),
            'child_journal_initial_identity': content_file_identity(child_path.lstat()),
            'old_journal_sha256': sha256(old_raw),
            'old_journal_identity': content_file_identity(old_path.lstat()),
            'old_plan_sha256': sha256(canonical_bytes(json.loads(old_raw).get('plan'))),
            'old_effects_sha256': sha256(canonical_bytes(json.loads(old_raw).get('migration_effects'))),
            'approval_path': str(Path(str(child.get('approval_path'))).resolve()),
            'approval_sha256': sha256(approval_raw),
            'approval_identity': dict(approval_identity),
            'target': {
                'revision': target['revision'],
                'version_root': target['version_root'],
                'source_commit': target['source_commit'],
                'env_sha256': target['env_sha256'],
                'compose_sha256': target['compose_sha256'],
                **{
                    key: target[key] for key in
                    ('revision_fingerprint', 'material_sha256', 'config_identity', 'config_sha256')
                    if target.get(key) is not None
                },
            },
        }
        link_path = self.registry_root / 'journal' / operation_id / 'supersession-link.json'
        link_path.parent.mkdir(mode=0o700, exist_ok=True)
        if link_path.exists() or link_path.is_symlink():
            existing = self._read_supersession_link(operation_id)
            if (existing.get('approval_sha256') != link['approval_sha256']
                    or existing.get('target') != link['target']
                    or existing.get('child_operation_id') != child_id):
                _fail('SUPERSESSION_ALREADY_BOUND')
            return existing
        initial_path = self.registry_root / 'journal' / child_id / 'initial.json'
        initial_path.parent.mkdir(mode=0o700, exist_ok=True)
        _trusted_directory(initial_path.parent)
        initial_raw = read_ordinary(child_path, private=True)
        if initial_path.exists():
            if read_ordinary(_trusted_file(initial_path), private=True) != initial_raw:
                _fail('SUPERSESSION_ALREADY_CLAIMED')
        else:
            atomic_write(initial_path, initial_raw, replace=False)
        link['child_initial_snapshot'] = {'path':str(initial_path), 'sha256':sha256(initial_raw),
                                         'identity':content_file_identity(initial_path.lstat())}
        atomic_write(link_path, canonical_bytes(link), mode=0o600, replace=False)
        return self._read_supersession_link(operation_id)

    @staticmethod
    def _supersession_result(context: Mapping[str, Any]) -> Mapping[str, Any]:
        target = context.get('plan', {}) if isinstance(context.get('plan'), Mapping) else {}
        return {
            'status': context.get('status', 'UNKNOWN'),
            'code': context.get('detail', ''),
            'phase': context.get('phase', 'UNKNOWN'),
            'kind': 'deploy',
            'operation_id': context.get('operation_id'),
            'superseded_operation_id': context.get('superseded_operation_id'),
            'target_revision': target.get('target_revision'),
            'target_source_commit': target.get('source_commit'),
            'target_version_root': target.get('version_root'),
            'journal_path': context.get('journal_path'),
            'old_history_immutable': True,
            'original_unknown_preserved': True,
            'original_status': 'UNKNOWN',
            'original_phase': 'WORKER_STAGED',
            'supersession_status': context.get('supersession_phase', context.get('phase', 'UNKNOWN')),
            'retained_data_source': 'APPROVED_CURRENT_DATA_RECEIPT',
        }

    def _validate_supersession_approval(
        self, operation_id: str, approval_path: Path, *, expected_supersession: str | None = None, require_prepared: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any], bytes, Mapping[str, int]]:
        """Validate the complete D-122 approval and all immutable bindings."""
        from .legacy import (
            DATA_ROLES, D122_OPERATION_ID, D122_PLAN_SHA256, D122_STARTUP_FAILURE_ROLES,
            F2_SOURCE, F2_VERSION_ROOT, LEGACY_SOURCE, WRITERS,
            SUPERSESSION_CONTRACT,
        )
        try:
            operation_id = str(uuid.UUID(operation_id))
        except (ValueError, TypeError, AttributeError):
            _fail('OPERATION_ID_INVALID')
        approval_file = _trusted_file(approval_path, code='SUPERSESSION_APPROVAL_INVALID')
        approval_raw = read_ordinary(approval_file, expected_uid=0, private=True)
        try:
            approval = json.loads(approval_raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            _fail('SUPERSESSION_APPROVAL_INVALID')
        if not isinstance(approval, Mapping):
            _fail('SUPERSESSION_APPROVAL_INVALID')
        approval = dict(approval)
        sid = approval.get('supersession_id')
        try:
            sid = str(uuid.UUID(str(sid)))
        except (ValueError, TypeError, AttributeError):
            _fail('SUPERSESSION_ID_INVALID')
        if expected_supersession is not None and sid != expected_supersession:
            _fail('SUPERSESSION_APPROVAL_CHANGED')
        if (
            approval.get('contract') != SUPERSESSION_CONTRACT
            or approval.get('status') != 'APPROVED'
            or approval.get('approved_by') != 'PM'
            or approval.get('operation_id') != operation_id
            or operation_id == sid
            or approval.get('environment') != self.environment
        ):
            _fail('SUPERSESSION_APPROVAL_INVALID')
        old = approval.get('old')
        target = approval.get('target')
        current = approval.get('current')
        retained = approval.get('retained_data')
        boundary = approval.get('startup_boundary')
        window = approval.get('maintenance_window', approval.get('maintenance'))
        if not all(isinstance(value, Mapping) for value in (old, target, current, retained, boundary, window)):
            _fail('SUPERSESSION_APPROVAL_INVALID')
        old = dict(old)
        target = dict(target)
        current = dict(current)
        retained = dict(retained)
        boundary = dict(boundary)
        window = dict(window)
        if (operation_id != D122_OPERATION_ID or old.get('plan_sha256') != D122_PLAN_SHA256
                or old.get('version_root') != F2_VERSION_ROOT):
            _fail('SUPERSESSION_AUTHORITY_INVALID')
        old_path = self.registry_root / 'journal' / (operation_id + '.json')
        old_file = _trusted_file(old_path, code='SUPERSESSION_OLD_JOURNAL_MISSING')
        old_raw = read_ordinary(old_file, expected_uid=0, private=True)
        old_context = json.loads(old_raw)
        if not isinstance(old_context, Mapping):
            _fail('SUPERSESSION_OLD_JOURNAL_INVALID')
        old_context = dict(old_context)
        if (
            old.get('journal_sha256') != sha256(old_raw)
            or old.get('journal_identity') != content_file_identity(old_file.lstat())
            or old.get('plan_sha256') != sha256(canonical_bytes(old_context.get('plan')))
            or old.get('effects_sha256') != sha256(canonical_bytes(old_context.get('migration_effects')))
            or old_context.get('operation_id') != operation_id
            or old_context.get('status') != 'UNKNOWN'
            or old_context.get('migration_phase', old_context.get('phase')) != 'WORKER_STAGED'
        ):
            _fail('SUPERSESSION_OLD_HISTORY_INVALID')
        old_plan = old_context.get('plan')
        if not isinstance(old_plan, Mapping):
            _fail('SUPERSESSION_OLD_PLAN_INVALID')
        old_plan = dict(old_plan)
        if (approval.get('project') != old_plan.get('project')
                or old_plan.get('environment') != self.environment):
            _fail('SUPERSESSION_PROJECT_INVALID')
        old_effects = old_context.get('migration_effects')
        start_effect = old_effects.get('start-writers') if isinstance(old_effects, Mapping) else None
        if (
            old_plan.get('kind') != 'deploy'
            or old_plan.get('metadata', {}).get('profile') != 'legacy-migrate'
            or old_plan.get('source_commit') != F2_SOURCE
            or old.get('source_commit') != F2_SOURCE
            or old_plan.get('metadata', {}).get('previous_source_commit') != LEGACY_SOURCE
            or old.get('version_root') != old_plan.get('version_root')
            or not isinstance(start_effect, Mapping)
            or start_effect.get('state') != 'UNKNOWN'
            or old.get('start_effect') != start_effect
            or not isinstance(old_context.get('migration_baseline'), Mapping)
            or not isinstance(old_context.get('data_receipt'), Mapping)
        ):
            _fail('SUPERSESSION_OLD_STATE_INVALID')
        if old.get('effects') is not None and old.get('effects') != old_effects:
            _fail('SUPERSESSION_OLD_EFFECTS_INVALID')
        if (old_effects.get('stop-writers', {}).get('state') not in {'CONFIRMED', 'CONDITIONAL_CONFIRMED'}
                or old_effects.get('recreate-data', {}).get('state') != 'CONFIRMED'
                or old_effects.get('stage-worker', {}).get('state') != 'CONFIRMED'
                or not isinstance(old_context.get('database_gate_receipt'), Mapping)
                or any(old_context['database_gate_receipt'].get(key) is not True
                       for key in ('backend_h', 'gateway_h', 'guac_auth', 'guac_schema'))):
            _fail('SUPERSESSION_OLD_STATE_INVALID')
        if old.get('plan') != old_plan:
            _fail('SUPERSESSION_OLD_PLAN_INVALID')
        if old.get('data_receipt_sha256') is not None and old.get('data_receipt_sha256') != sha256(canonical_bytes(old_context['data_receipt'])):
            _fail('SUPERSESSION_DATA_RECEIPT_INVALID')
        # The approval must bind the current stopped/idle facts, not merely a
        # boolean saying that a prior probe succeeded.
        if retained.get('receipt_sha256') != sha256(canonical_bytes(old_context['data_receipt'])):
            _fail('SUPERSESSION_DATA_RECEIPT_INVALID')
        if retained.get('objects') != old_context['data_receipt'].get('objects'):
            _fail('SUPERSESSION_DATA_OBJECT_BINDING_INVALID')
        dependencies = retained.get('dependencies')
        if not isinstance(dependencies, Mapping) or set(dependencies) != set(DATA_ROLES):
            _fail('SUPERSESSION_DATA_DEPENDENCY_SET_INVALID')
        for role in DATA_ROLES:
            dep = dependencies.get(role)
            actual = old_context['data_receipt'].get('objects', {}).get(role)
            if not isinstance(dep, Mapping) or not isinstance(actual, Mapping):
                _fail('SUPERSESSION_DATA_DEPENDENCY_INVALID')
            if any(dep.get(key) != actual.get(key) for key in ('image_id', 'config_sha256', 'mounts', 'networks', 'source_commit')):
                _fail('SUPERSESSION_DATA_DEPENDENCY_INVALID')
        source = target.get('source_commit')
        target_root_value = target.get('version_root')
        revision_id = target.get('revision')
        if (
            not isinstance(source, str) or not _HEX40.fullmatch(source)
            or source in {LEGACY_SOURCE, F2_SOURCE}
            or not isinstance(target_root_value, str) or not Path(target_root_value).is_absolute()
            or str(Path(target_root_value).resolve()) == str(Path(str(old_plan.get('version_root'))).resolve())
            or not isinstance(revision_id, str) or not revision_id
        ):
            _fail('SUPERSESSION_TARGET_IDENTITY_INVALID')
        target_root = _trusted_directory(Path(target_root_value), code='SUPERSESSION_TARGET_INVALID')
        if require_prepared:
            revision = self.store.read_revision(revision_id)
            if (
                revision.source.source_commit != source
                or str(Path(revision.source.version_root).resolve()) != str(target_root.resolve())
                or target.get('revision_fingerprint') not in {None, revision.fingerprint}
            ):
                _fail('SUPERSESSION_TARGET_IDENTITY_INVALID')
            # The existing material verifier remains authoritative for the new
            # candidate.  This check is deliberately before any effect or publish.
            self.material_verifier(target_root, expected_source=source)
            self._validate_target_layout(revision, target_root)
            env_path = _trusted_file(target_root / '.env', code='SUPERSESSION_TARGET_CONFIG_INVALID')
            compose_path = _trusted_file(target_root / 'docker-compose.yml', code='SUPERSESSION_TARGET_CONFIG_INVALID')
            env_raw = read_ordinary(env_path, expected_uid=0, private=True)
            compose_raw = read_ordinary(compose_path, expected_uid=0, private=True)
            if target.get('env_sha256') != sha256(env_raw) or target.get('compose_sha256') != sha256(compose_raw):
                _fail('SUPERSESSION_TARGET_CONFIG_INVALID')
            configured_path = _trusted_file(
                target_root / 'config' / 'CONFIGURED.json',
                code='SUPERSESSION_TARGET_CONFIG_INVALID',
            )
            configured = read_private_json(configured_path, expected_uid=0)
            if (
                configured.get('status') != 'CONFIGURED'
                or configured.get('target_revision') != revision_id
                or configured.get('source_commit') != source
                or configured.get('version_root') != str(target_root)
                or configured.get('revision_fingerprint') != revision.fingerprint
                or configured.get('env_sha256') != sha256(env_raw)
                or configured.get('compose_sha256') != sha256(compose_raw)
            ):
                _fail('SUPERSESSION_TARGET_CONFIG_INVALID')
            values = parse_env(env_raw.decode('utf-8'), schema=None, allow_unknown=True)
            if values.get('COMPOSE_PROJECT_NAME') != old_plan.get('project') or target.get('project') != old_plan.get('project'):
                _fail('SUPERSESSION_PROJECT_INVALID')
            material_sha256 = target.get('material_sha256', target.get('manifest_sha256'))
            if material_sha256 is not None:
                manifest = _trusted_file(target_root / 'MANIFEST-SHA256.txt', code='SUPERSESSION_TARGET_INVALID')
                if material_sha256 != sha256(read_ordinary(manifest)):
                    _fail('SUPERSESSION_TARGET_INVALID')
            revision_path = _trusted_file(
                self.store.revisions / f'{revision_id}.json',
                code='SUPERSESSION_TARGET_CONFIG_INVALID',
            )
            if target.get('config_identity') is not None and target.get('config_identity') != content_file_identity(revision_path.lstat()):
                _fail('SUPERSESSION_TARGET_CONFIG_INVALID')
            if target.get('config_sha256') is not None and target.get('config_sha256') != sha256(read_ordinary(revision_path, private=True)):
                _fail('SUPERSESSION_TARGET_CONFIG_INVALID')
        # Startup evidence is intentionally explicit and role limited.  The
        # runtime reader repeats the stopped-object checks before its first new
        # action; these fields bind the accepted failure to the old image and
        # source rather than treating every exit 1 as recoverable.
        if set(boundary.get('roles', {})) != set(D122_STARTUP_FAILURE_ROLES):
            _fail('SUPERSESSION_STARTUP_FAILURE_SET_INVALID')
        if boundary.get('current_conditions') is None and boundary.get('conditions') is None:
            _fail('SUPERSESSION_CURRENT_CONDITIONS_MISSING')
        old_worker = current.get('worker')
        if not isinstance(old_worker, Mapping):
            _fail('SUPERSESSION_WORKER_OBJECT_MISSING')
        writers = current.get('writers')
        writer_states = current.get('writer_states')
        if (
            not isinstance(writers, Mapping)
            or set(writers) != set(WRITERS)
            or not isinstance(writer_states, Mapping)
            or set(writer_states) != set(WRITERS)
        ):
            _fail('SUPERSESSION_WRITER_BINDING_INVALID')
        for role in WRITERS:
            state = writer_states.get(role)
            if (
                not isinstance(writers.get(role), Mapping)
                or not isinstance(state, Mapping)
                or set(state) != {'status', 'running', 'pid', 'paused', 'restarting'}
                or state.get('status') not in {'running', 'created', 'exited', 'restarting'}
                or state.get('status') == 'restarting' and role not in D122_STARTUP_FAILURE_ROLES
                or type(state.get('running')) is not bool
                or type(state.get('pid')) is not int
                or type(state.get('paused')) is not bool
                or type(state.get('restarting')) is not bool
            ):
                _fail('SUPERSESSION_WRITER_BINDING_INVALID')
        boundary_objects = boundary.get('current_objects')
        if not isinstance(boundary_objects, Mapping):
            _fail('SUPERSESSION_CURRENT_OBJECTS_MISSING')
        for role in D122_STARTUP_FAILURE_ROLES:
            if boundary_objects.get(role) != writers.get(role):
                _fail('SUPERSESSION_CURRENT_OBJECT_BINDING_INVALID')
        previous_worker_receipt = old_context.get('worker_staged_receipt')
        previous_worker = (
            previous_worker_receipt.get('object')
            if isinstance(previous_worker_receipt, Mapping)
            else old_context.get('migration_baseline', {}).get('objects', {}).get('proxmox-refresh-worker')
        )
        if not isinstance(previous_worker, Mapping) or old_worker != previous_worker:
            _fail('SUPERSESSION_WORKER_OBJECT_INVALID')
        if current.get('data_receipt_sha256', retained.get('receipt_sha256')) != retained.get('receipt_sha256'):
            _fail('SUPERSESSION_CURRENT_BINDING_INVALID')
        # Fresh target maintenance is bound by bytes and file identity when
        # callers provide those fields; the runner performs the time/project/
        # target check immediately before each target mutation.
        window_path = self.registry_root / LEGACY_WINDOW_FILE
        if window.get('sha256') is not None or window.get('identity') is not None:
            window_file = _trusted_file(window_path, code='SUPERSESSION_WINDOW_INVALID')
            window_raw = read_ordinary(window_file, expected_uid=0, private=True)
            if (window.get('sha256') != sha256(window_raw)
                    or window.get('identity') != content_file_identity(window_file.lstat())):
                _fail('SUPERSESSION_WINDOW_INVALID')
        return approval, old_context, approval_raw, content_file_identity(approval_file.lstat())

    def _prepare_supersession_config_under_high(self, approval, old_context, high, maintenance=None):
        """Prepare the approved candidate using the existing config primitives.

        The effective F2 revision supplies business/Secret/HOST facts; only
        verified generated material fields and their role projections change.
        Immutable staging allows the same input to finish partial publication.
        """
        from .legacy import SupersessionMigration, effective_plan
        high.assert_valid()
        if self.engine._held_high is not high:
            _fail('OPERATION_LOCK_REQUIRED')
        if not SupersessionMigration(self.engine, approval, old_context, maintenance)._maintenance_window(None):
            _fail('SUPERSESSION_WINDOW_INVALID')
        target = approval['target']
        root = _trusted_directory(Path(target['version_root']), code='SUPERSESSION_TARGET_INVALID')
        material = self.material_verifier(root, expected_source=target['source_commit'])
        if target.get('material_sha256') != sha256(read_ordinary(root / 'MANIFEST-SHA256.txt')):
            _fail('SUPERSESSION_TARGET_MATERIAL_INVALID')
        old_plan = effective_plan(old_context, self.store)
        previous = self.store.read_revision(old_plan.target_revision)
        old_root = _trusted_directory(Path(old_plan.version_root))
        old_env = parse_env(read_ordinary(old_root / '.env', private=True).decode('utf-8'))
        capability = old_env.pop(CONTROLLED_CAPABILITY_KEY, None)
        if capability not in {'true', 'false'} or old_env != dict(previous.values):
            _fail('SUPERSESSION_OLD_CONFIG_INVALID')
        if sha256(read_ordinary(old_root / '.env', private=True)) != old_plan.metadata['target_env_sha256']:
            _fail('SUPERSESSION_OLD_CONFIG_INVALID')
        if sha256(read_ordinary(old_root / 'docker-compose.yml', private=True)) != old_plan.metadata['target_compose_sha256']:
            _fail('SUPERSESSION_OLD_CONFIG_INVALID')
        generated = self._material_config_fields(material.version_record, root)
        source = SourceIdentity(str(root), target['source_commit'], sha256(canonical_bytes(material.version_record)))
        values = self._apply_material_config_fields(previous.values, generated)
        values, previous_roles = project_ldap_login_config(material.version_record, values, previous.role_values)
        roles = project_generated_material_role_expectations(
            previous_roles, base_values=previous.values, target_values=values,
            base_source=previous.source, target_source=source,
            guac_db_image=material.version_record.get("guac_db_image"),
        )
        roles = _asset_store_roles(
            roles, values.get("COMPOSE_PROJECT_NAME"),
            enabled=material.version_record.get("static_materials_profile") in ASSET_STORE_PROFILES,
        )
        revision = ConfigRevision.from_values(
            target['revision'], self.environment, source, values,
            parent_revision=previous.revision, role_values=roles,
            capability_rules=previous.capability_rules,
            pve_host_mapping=previous.pve_host_mapping,
        )
        if target.get('revision_fingerprint') != revision.fingerprint:
            _fail('SUPERSESSION_TARGET_CONFIG_INVALID')
        self._validate_target_layout(revision, root)
        self._ensure_renderer()
        class PreparedCapability:
            def resolve(self, **request):
                return CapabilityObservation(CONTROLLED_CAPABILITY_KEY, capability == 'true',
                    'inherit_active', True, request['source_commit'], request['config_revision'])
        rendered = build_compose_render(
            read_ordinary(root / 'templates/docker-compose.yml').decode('utf-8'),
            revision, renderer=self.renderer, capability_resolver=PreparedCapability(),
        )
        env_data = rendered.env_text.encode('utf-8')
        compose_data = rendered.compose_text.encode('utf-8')
        if (target.get('env_sha256') != sha256(env_data)
                or target.get('compose_sha256') != sha256(compose_data)):
            _fail('SUPERSESSION_TARGET_CONFIG_INVALID')
        current = self.store.current()
        if current is None or current.revision != old_context['plan']['base_revision']:
            _fail('SUPERSESSION_CURRENT_REVISION_INVALID')
        stage = self.registry_root / 'preparations' / approval['supersession_id']
        stage.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted_directory(stage)
        metadata = {
            'operation_id': approval['supersession_id'], 'status': 'STAGED',
            'base_revision': current.revision, 'target_revision': revision.revision,
            'source_commit': source.source_commit, 'version_root': str(root),
            'revision_fingerprint': revision.fingerprint,
            'env_sha256': sha256(env_data), 'compose_sha256': sha256(compose_data),
            'render_sha256': rendered.compose_fingerprint,
            'approval_sha256': sha256(canonical_bytes(approval)),
        }
        metadata_path = stage / 'metadata.json'
        if metadata_path.exists():
            saved = read_private_json(metadata_path)
            if {**saved, 'status': 'STAGED'} != metadata:
                _fail('CONFIG_PREPARE_STALE')
        for name, data in (('.env', env_data), ('docker-compose.yml', compose_data)):
            high.assert_valid()
            staged = stage / name
            if staged.exists():
                if read_ordinary(staged, private=True) != data:
                    _fail('CONFIG_PREPARE_STALE')
            else:
                atomic_write(staged, data, replace=False)
        if not metadata_path.exists():
            atomic_write(metadata_path, canonical_bytes(metadata), replace=False)
        self.store.revisions.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted_directory(self.store.revisions)
        self.store._write_immutable_revision(revision)
        for name, data in (('.env', env_data), ('docker-compose.yml', compose_data)):
            high.assert_valid()
            destination = root / name
            if destination.exists():
                if read_ordinary(destination, private=True) != data:
                    _fail('CONFIG_PREPARE_EXTERNAL_DRIFT')
            else:
                atomic_write(destination, data, replace=False)
        configured = {**metadata, 'status': 'CONFIGURED'}
        config_dir = root / 'config'
        config_dir.mkdir(mode=0o700, exist_ok=True)
        _trusted_directory(config_dir)
        configured_path = config_dir / 'CONFIGURED.json'
        if configured_path.exists():
            if read_private_json(configured_path) != configured:
                _fail('CONFIG_PREPARE_EXTERNAL_DRIFT')
        else:
            atomic_write(configured_path, canonical_bytes(configured), replace=False)
        atomic_write(metadata_path, canonical_bytes(configured))
        high.assert_valid()

    def _read_maintenance_approval(self, path, approval, old, approval_raw, approval_identity, high=None):
        """Explicit same-target renewal; never modify or replace the old authority."""
        if path is None:
            return None
        source = _trusted_file(Path(path), code='SUPERSESSION_MAINTENANCE_INVALID')
        identity = content_file_identity(source.lstat())
        raw = read_ordinary(source, expected_uid=0, private=True, expected_identity=identity)
        try:
            document = json.loads(raw)
        except (ValueError, UnicodeError):
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        target = approval['target']
        expected = {'old_operation_id':old['operation_id'],
            'old_journal_sha256':approval['old']['journal_sha256'],
            'approval_sha256':sha256(approval_raw), 'approval_identity':dict(approval_identity),
            'child_operation_id':approval['supersession_id'],
            'environment':old['plan']['environment'], 'project':old['plan']['project'],
            **{key:target[key] for key in ('source_commit','version_root','revision','revision_fingerprint',
                                         'env_sha256','compose_sha256','material_sha256')}}
        if (not isinstance(document, Mapping)
                or document.get('contract') != 'GOV-V2-04K-MAINTENANCE-v1'
                or document.get('status') != 'APPROVED' or document.get('approved_by') != 'PM'
                or document.get('binding') != expected or not isinstance(document.get('window'), Mapping)):
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        window = document['window']
        if (window.get('status') != 'APPROVED' or window.get('contract') != 'GOV04'
                or window.get('exclusive') is not True
                or window.get('environment') != expected['environment']
                or window.get('project') != expected['project']
                or window.get('operation_id') != expected['child_operation_id']
                or window.get('target_source_commit') != expected['source_commit']
                or window.get('target_version_root') != expected['version_root']):
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        try:
            opens = datetime.fromisoformat(str(window['opens_at']).replace('Z','+00:00'))
            expires = datetime.fromisoformat(str(window['expires_at']).replace('Z','+00:00'))
            if opens.tzinfo is None or expires.tzinfo is None or opens >= expires:
                raise ValueError
        except (KeyError, ValueError, TypeError):
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        # Existing explicit claim, if any, must still be the original one.
        existing = self._find_supersession(old['operation_id'])
        if existing is not None and existing != expected['child_operation_id']:
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        reference = {'kind':'RENEWAL', 'source_path':str(source), 'sha256':sha256(raw),
                     'source_identity':identity, 'binding':expected}
        if high is not None:
            high.assert_valid()
            if self.engine._held_high is not high:
                _fail('OPERATION_LOCK_REQUIRED')
            directory = self.registry_root / 'journal' / expected['child_operation_id'] / 'maintenance-approvals'
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            _trusted_directory(directory)
            snapshot = directory / (sha256(raw)+'.json')
            if snapshot.exists():
                if read_ordinary(_trusted_file(snapshot), private=True) != raw:
                    _fail('SUPERSESSION_MAINTENANCE_INVALID')
            else:
                atomic_write(snapshot, raw, replace=False)
            reference.update(path=str(snapshot), identity=content_file_identity(snapshot.lstat()))
        return {'window':dict(window), 'reference':reference}

    def _resume_supersession(self, supersession_id: str, maintenance_approval: Path | None = None) -> Mapping[str, Any]:
        from .legacy import SupersessionMigration
        path = self.registry_root / 'journal' / (str(supersession_id) + '.json')
        journal = read_private_json(path, expected_uid=0)
        if (journal.get('kind') != 'deploy'
                or journal.get('supersession_contract') != 'GOV-V2-04K-SUPERSESSION-v1'
                or journal.get('operation_id') != str(supersession_id)):
            _fail('SUPERSESSION_JOURNAL_INVALID')
        link = self._read_supersession_link(str(journal.get('superseded_operation_id')))
        if link.get('child_operation_id') != str(supersession_id):
            _fail('SUPERSESSION_LINK_INVALID')
        if journal.get('status') == 'COMPLETE':
            if maintenance_approval is not None:
                approval_path = Path(journal['approval_path'])
                approval_raw = read_ordinary(_trusted_file(approval_path), private=True)
                self._read_maintenance_approval(maintenance_approval, json.loads(approval_raw),
                    read_private_json(self.registry_root/'journal'/f"{journal['superseded_operation_id']}.json"),
                    approval_raw, content_file_identity(approval_path.lstat()))
            return _redact_projection(self._supersession_result(journal))
        approval_path = Path(str(journal.get('approval_path', '')))
        approval, old_context, approval_raw, approval_identity = self._validate_supersession_approval(
            str(journal.get('superseded_operation_id')), approval_path,
            expected_supersession=str(supersession_id),
        )
        if (journal.get('approval_sha256') != sha256(approval_raw)
                or journal.get('approval_identity') != approval_identity):
            _fail('SUPERSESSION_APPROVAL_CHANGED')
        context = dict(journal)
        with self.engine._operation_lock() as high:
            self.engine._assert_no_pending_except({str(journal['superseded_operation_id']), str(supersession_id)})
            maintenance = self._read_maintenance_approval(maintenance_approval, approval, old_context,
                approval_raw, approval_identity, high)
            runner = SupersessionMigration(self.engine, approval, old_context, maintenance)
            runner.run(context, high)
        return _redact_projection(self._supersession_result(context))

    def supersede(self, *, operation_id: str, approval: Path, maintenance_approval: Path | None = None) -> Mapping[str, Any]:
        from .legacy import SupersessionMigration, WRITERS
        self._ensure_runtime()
        approval_value, old_context, approval_raw, approval_identity = self._validate_supersession_approval(
            operation_id, approval, require_prepared=False,
        )
        supersession_id = str(approval_value['supersession_id'])
        existing_id = self._find_supersession(operation_id)
        if existing_id is not None and existing_id != supersession_id:
            _fail('SUPERSESSION_ALREADY_BOUND')
        path = self.registry_root / 'journal' / (supersession_id + '.json')
        with self.engine._operation_lock() as high:
            self.engine._assert_no_pending_except({str(operation_id), supersession_id})
            # Re-read all bindings under the high lock.  The first validation
            # prevents needless setup work; this one makes the old->child
            # claim and its approval bytes a single authoritative decision.
            rebound, rebound_old, rebound_raw, rebound_identity = self._validate_supersession_approval(
                operation_id, approval, expected_supersession=supersession_id, require_prepared=False,
            )
            if sha256(rebound_raw) != sha256(approval_raw) or rebound_identity != approval_identity:
                _fail('SUPERSESSION_APPROVAL_CHANGED')
            approval_value, old_context, approval_raw, approval_identity = (
                rebound, rebound_old, rebound_raw, rebound_identity
            )
            maintenance = self._read_maintenance_approval(maintenance_approval, approval_value, old_context,
                approval_raw, approval_identity, high)
            if not path.exists():
                self._prepare_supersession_config_under_high(approval_value, old_context, high, maintenance)
            approval_value, old_context, approval_raw, approval_identity = self._validate_supersession_approval(
                operation_id, approval, expected_supersession=supersession_id,
            )
            if path.exists() or path.is_symlink():
                current = read_private_json(path, expected_uid=0)
                if (current.get('kind') != 'deploy'
                        or current.get('supersession_contract') != 'GOV-V2-04K-SUPERSESSION-v1'
                        or current.get('superseded_operation_id') != operation_id
                        or current.get('approval_sha256') != sha256(approval_raw)
                        or current.get('approval_identity') != approval_identity):
                    _fail('SUPERSESSION_ALREADY_CLAIMED')
                context = dict(current)
            else:
                old_plan = old_context['plan']
                target = approval_value['target']
                current_revision = self.store.current()
                if current_revision is None or old_plan.get('base_revision') != current_revision.revision:
                    _fail('SUPERSESSION_CURRENT_REVISION_INVALID')
                plan = OperationPlan(
                    operation_id=supersession_id,
                    kind='deploy',
                    environment=self.environment,
                    project=str(old_plan['project']),
                    target_revision=str(target['revision']),
                    version_root=str(target['version_root']),
                    source_commit=str(target['source_commit']),
                    services=tuple(WRITERS),
                    need_drain=('pve',),
                    base_revision=str(old_plan['base_revision']),
                    final_state='preserve',
                    metadata={
                        'profile': 'legacy-supersession',
                        'previous_version_root': str(old_plan['version_root']),
                        'previous_source_commit': str(old_plan['source_commit']),
                        'target_env_sha256': target['env_sha256'],
                        'target_compose_sha256': target['compose_sha256'],
                        'superseded_operation_id': operation_id,
                        'supersession_id': supersession_id,
                        'approval_sha256': sha256(approval_raw),
                        'retained_data_sha256': approval_value['retained_data']['receipt_sha256'],
                    },
                )
                context = {
                    'version': 1,
                    'kind': 'deploy',
                    'supersession_contract': 'GOV-V2-04K-SUPERSESSION-v1',
                    'operation_id': supersession_id,
                    'superseded_operation_id': operation_id,
                    'environment': self.environment,
                    'status': 'IN_PROGRESS',
                    'phase': 'PREPARED',
                    'supersession_phase': 'PREPARED',
                    'high_lock_path': str(self.engine.high_lock_path),
                    'approval_path': str(approval.resolve()),
                    'approval_sha256': sha256(approval_raw),
                    'approval_identity': approval_identity,
                    'old_journal_sha256': approval_value['old']['journal_sha256'],
                    'old_plan_sha256': approval_value['old']['plan_sha256'],
                    'old_effects_sha256': approval_value['old']['effects_sha256'],
                    'supersession_link': {
                        'contract': 'GOV-V2-04K-SUPERSESSION-v1',
                        'old_operation_id': operation_id,
                        'child_operation_id': supersession_id,
                        'old_journal_sha256': approval_value['old']['journal_sha256'],
                        'old_plan_sha256': approval_value['old']['plan_sha256'],
                        'old_effects_sha256': approval_value['old']['effects_sha256'],
                        'approval_sha256': sha256(approval_raw),
                        'target_source_commit': target['source_commit'],
                        'target_version_root': target['version_root'],
                        'target': {
                            'revision': target['revision'],
                            'version_root': target['version_root'],
                            'source_commit': target['source_commit'],
                            'env_sha256': target['env_sha256'],
                            'compose_sha256': target['compose_sha256'],
                        },
                    },
                    'original_unknown_preserved': True,
                    'old_journal_identity': approval_value['old']['journal_identity'],
                    'plan': plan.as_dict(),
                    'admission_before': old_context.get('admission_before'),
                    'migration_baseline': old_context['migration_baseline'],
                    'data_receipt': old_context['data_receipt'],
                    'previous_worker_staged_receipt': old_context.get('worker_staged_receipt'),
                    'supersession_effects': {},
                    'external_effects_confirmed': False,
                    'effect_completed': False,
                    'active_published': False,
                    'detail': '',
                }
                path.parent.mkdir(mode=0o700, exist_ok=True)
                atomic_write(path, canonical_bytes(context), mode=0o600, replace=False)
            link = self._write_supersession_link(
                operation_id, context, approval_value, approval_raw, approval_identity,
            )
            context['supersession_link'] = dict(link)
            runner = SupersessionMigration(self.engine, approval_value, old_context, maintenance)
            runner.run(context, high)
        return _redact_projection(self._supersession_result(context))

    def resume(self, operation_id: str, maintenance_approval: Path | None = None, *, restore_source: bool = False,
               native_controller_binding: Path | None = None, enable_forward_approval: Path | None = None,
               enable_exec_continuation: Path | None = None,
               off_worker_approval: Path | None = None,
               pve_preflight_approval: Path | None = None) -> Mapping[str, Any]:
        self._ensure_runtime()
        if pve_preflight_approval is not None:
            if any((maintenance_approval,restore_source,native_controller_binding,enable_forward_approval,
                    enable_exec_continuation,off_worker_approval)):
                _fail('PVE_PREFLIGHT_SCOPE_INVALID')
            return _redact_projection(_PveEnablePreflightResume(self,operation_id,pve_preflight_approval).run().as_dict())
        if off_worker_approval is not None:
            if any((maintenance_approval, restore_source, native_controller_binding,
                    enable_forward_approval, enable_exec_continuation)):
                _fail('OFF_WORKER_SCOPE_INVALID')
            from .off_worker import OffWorkerRecovery
            result = OffWorkerRecovery(self, off_worker_approval).run(operation_id)
            return _redact_projection(result.as_dict())
        if enable_forward_approval is not None and native_controller_binding is None:
            _fail('ENABLE_FORWARD_BINDING_REQUIRED')
        if enable_exec_continuation is not None and (native_controller_binding is None or enable_forward_approval is None):
            _fail('EXEC_CONTINUATION_APPROVAL_REQUIRED')
        if native_controller_binding is not None:
            from .source_material import verify_native_controller_binding
            bound = verify_native_controller_binding(native_controller_binding,
                parent_journal=self.engine._journal_path(operation_id))
            if bound['operation_id'] != operation_id:
                _fail('NATIVE_CONTROLLER_PARENT_INVALID')
            self._native_controller_binding = Path(native_controller_binding)
        self.engine.enable_forward_approval = enable_forward_approval
        self.engine.enable_exec_continuation = enable_exec_continuation
        if restore_source:
            value=read_private_json(self.engine._journal_path(operation_id))
            if not value.get('plan',{}).get('metadata',{}).get('schema_transition'):
                _fail('SCHEMA_SOURCE_RESTORE_NOT_APPLICABLE')
        # D-122 continuations use a separate immutable journal.  An old
        # operation id may locate that journal, but the old UNKNOWN journal is
        # never rewritten and its external effects are never replayed.
        candidate = self._find_supersession(operation_id)
        if candidate is not None:
            return self._resume_supersession(candidate, maintenance_approval)
        direct = self.registry_root / 'journal' / (str(operation_id) + '.json')
        try:
            if direct.exists():
                direct_value = read_private_json(direct)
                if (direct_value.get('kind') != 'deploy'
                        or direct_value.get('supersession_contract') != 'GOV-V2-04K-SUPERSESSION-v1'):
                    direct_value = None
                if direct_value is not None:
                    return self._resume_supersession(str(operation_id), maintenance_approval)
        except (OSError, ReleaseError, ValueError, TypeError):
            _fail('SUPERSESSION_JOURNAL_INVALID')
        if maintenance_approval is not None:
            _fail('SUPERSESSION_MAINTENANCE_INVALID')
        result = self.engine.resume(operation_id,restore_source=restore_source)
        return _redact_projection(result.__dict__ if isinstance(result, OwnerResult) else result.as_dict())

    def confirm_deployment(self, operation_id: str, approval: Path) -> Mapping[str, Any]:
        self._ensure_runtime()
        from .deploy_confirmation import DeployConfirmation
        try:
            result = self.engine.confirm_deployment(operation_id, DeployConfirmation(self, approval))
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            _fail('DEPLOY_CONFIRM_INPUT_UNVERIFIED')
        return _redact_projection(result.as_dict())

    def execute(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        command = request.get("command")
        if command not in _COMMANDS:
            _fail("COMMAND_INVALID")
        if command == 'registration-source revoke':
            from .c2_producer import revoke
            output=Path(str(request['output']));_trusted_directory(output.parent)
            return revoke(output)
        if command == 'registration-source prepare':
            return self.registration_source_prepare(declarations=Path(str(request['declarations'])),
                state=str(request['state']),output=Path(str(request['output'])))
        if command == 'config resume-preflight':
            self._ensure_runtime()
            return _redact_projection(_ConfigPreflightResume(
                self, str(request['operation_id']), Path(str(request['approval']))).run().as_dict())
        if command == 'config continue':
            self._ensure_runtime()
            from .config_continuation import ConfigContinuation
            approval=read_private_json(_trusted_file(Path(str(request['approval']))))
            return _redact_projection(ConfigContinuation(self,approval).run().as_dict())
        if command == "status":
            return self.status()
        if command == "logs":
            return self.logs(tuple(request.get("services", ())))
        if command.startswith("pve "):
            return _plain(self.pve(command.split(" ", 1)[1], request=request))
        if command == "config import":
            return self.config_import(
                snapshot=Path(str(request["snapshot"])),
                revision=str(request["revision"]),
                registration_source=Path(str(request['registration_source'])) if request.get('registration_source') else None,
            )
        if command == 'config prepare':
            return self.config_prepare(target_revision=str(request['target_revision']),
                                       operation_id=request.get('operation_id'))
        if command == "config plan":
            return self.configplan(
                base_revision=str(request["base_revision"]),
                target_revision=str(request["target_revision"]),
                allowed_fields=tuple(request.get("fields", ())),
                output=Path(str(request["output"])),
            )
        if command == "config apply":
            return self.apply({"plan": str(request["plan"])})
        if command == "config reconcile":
            current = self.store.current()
            if current is None:
                _fail("CONFIG_CURRENT_MISSING")
            current_revision = self.store.read_revision(current.revision)
            target_revision = self.store.read_revision(str(request["target_revision"]))
            return self.reconcile(
                base=current_revision.values,
                current=self._actual_config_values(current_revision),
                target=target_revision.values,
                action=str(request["action_choice"]),
                fields=tuple(request.get("fields", ())),
                target_revision_id=target_revision.revision,
            )
        if command == "deploy plan":
            return self.deployplan(
                target_revision=str(request["target_revision"]),
                services=tuple(request.get("services", ())),
                need_drain=tuple(request.get("need_drain", ("pve",))),
                version_root=Path(request["version_root"])
                if request.get("version_root")
                else None,
                output=Path(str(request["output"])),
                profile=str(request.get('profile', 'ordinary')),
            )
        if command == "deploy apply":
            return self.apply({"plan": str(request["plan"])})
        if command == 'deploy confirm':
            return self.confirm_deployment(str(request['operation_id']), Path(request['approval']))
        if command == "deploy resume":
            return self.resume(str(request["operation_id"]),
                Path(request['maintenance_approval']) if request.get('maintenance_approval') else None,
                restore_source=bool(request.get('restore_source')),
                native_controller_binding=Path(request['native_controller_binding']) if request.get('native_controller_binding') else None,
                enable_forward_approval=Path(request['enable_forward_approval']) if request.get('enable_forward_approval') else None,
                enable_exec_continuation=Path(request['enable_exec_continuation']) if request.get('enable_exec_continuation') else None,
                off_worker_approval=Path(request['off_worker_approval']) if request.get('off_worker_approval') else None,
                pve_preflight_approval=Path(request['pve_preflight_approval']) if request.get('pve_preflight_approval') else None)
        if command == "deploy supersede":
            return self.supersede(
                operation_id=str(request["operation_id"]),
                approval=Path(str(request["approval"])),
                maintenance_approval=Path(request['maintenance_approval']) if request.get('maintenance_approval') else None,
            )
        _fail("COMMAND_INVALID")
        raise AssertionError

    def _make_config_plan(
        self,
        *,
        base_revision: str,
        target_revision: str,
        allowed_fields: Sequence[str],
        plan_id: str | None,
    ) -> ConfigPlan:
        base = self.store.read_revision(base_revision)
        target = self.store.read_revision(target_revision)
        self._require_hospital_access_policy(base, target)
        material = self._validate_target_layout(target, self.version_root)
        current = self.store.current()
        if current is None:
            _fail("CONFIG_CURRENT_MISSING")
        plan = create_plan(base, target, allowed_fields=allowed_fields, plan_id=plan_id)
        actual = self._actual_config_values(base)
        validate_plan(
            plan,
            current_revision=current.revision,
            current_values=actual,
            source=base.source,
            role_values=base.role_values,
            capability_rules=base.capability_rules,
            pve_host_mapping=base.pve_host_mapping,
        )
        self._require_guac_db_volume(base, target, material, observed_values=actual)
        return plan

    def _config_plan_from_mapping(self, value: Mapping[str, Any]) -> ConfigPlan:
        base = self.store.read_revision(str(value["base_revision"]))
        target = self.store.read_revision(str(value["target_revision"]))
        self._require_hospital_access_policy(base, target)
        material = self._validate_target_layout(target, self.version_root)
        actual = self._actual_config_values(base)
        plan = create_plan(
            base,
            target,
            allowed_fields=tuple(value.get("allowed_fields", ())),
            plan_id=str(value["plan_id"]),
            current_values=actual,
        )
        if plan.plan_fingerprint != value.get("plan_fingerprint"):
            _fail("CONFIG_PLAN_STALE")
        current = self.store.current()
        if current is None:
            _fail("CONFIG_CURRENT_MISSING")
        validate_plan(
            plan,
            current_revision=current.revision,
            current_values=actual,
            source=base.source,
            role_values=base.role_values,
            capability_rules=base.capability_rules,
            pve_host_mapping=base.pve_host_mapping,
        )
        self._require_guac_db_volume(base, target, material, observed_values=actual)
        return plan

    def _project_for_revision(self, revision: ConfigRevision) -> str:
        value = revision.values.get("COMPOSE_PROJECT_NAME")
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", value
        ):
            _fail("COMPOSE_PROJECT_INVALID")
        return value

    @staticmethod
    def _require_hospital_access_policy(source, target, *, deploy=False):
        before = source.values.get(HOSPITAL_ACCESS_KEY, "false") if source is not None else "false"
        after = target.values.get(HOSPITAL_ACCESS_KEY, "false")
        if before == "true" and after != "true":
            _fail("SCHEMA_HOSPITAL_ACCESS_DOWNGRADE_FORBIDDEN")
        if not deploy and before != after:
            _fail("SCHEMA_HOSPITAL_ACCESS_COORDINATED_SWITCH_REQUIRED")
        return before == "false" and after == "true"

    def _validate_target_layout(self, revision: ConfigRevision, root: Path):
        material = self.material_verifier(
            root, expected_source=revision.source.source_commit
        )
        layout = material.layout
        if layout.source_commit != revision.source.source_commit:
            _fail("SOURCE_COMMIT_MISMATCH")
        if (
            Path(revision.source.version_root).is_absolute()
            and Path(revision.source.version_root).resolve() != root.resolve()
        ):
            _fail("VERSION_ROOT_IDENTITY_MISMATCH")
        if self._complete_material_required:
            generated = self._material_config_fields(material.version_record, root)
            if self._apply_material_config_fields(revision.values, generated) != revision.values:
                _fail("CONFIG_GENERATED_MATERIAL_MISMATCH")
            directory_attributes = material.version_record.get("ldap_login_lookup") == LDAP_DIRECTORY_LOOKUP
            validate_ldap_lookup_contract(revision.values, directory_attributes=directory_attributes)
            if directory_attributes and any(
                LDAP_LEGACY_SUFFIX in role.environment for role in revision.role_values.values()
            ):
                _fail("CONFIG_LDAP_SUFFIX_OBSOLETE")
        return material

    def _material_config_fields(
        self, version: Mapping[str, Any], root: Path
    ) -> Mapping[str, str]:
        tag = version["image_tag"]
        fields = {
            "API_IMAGE": f"remote-ops/api:{tag}",
            "GATEWAY_IMAGE": f"remote-ops/gateway:{tag}",
            "FRONTEND_IMAGE": f"remote-ops/frontend:{tag}",
            "FE012_21_IMAGE_REVISION": str(version["source_commit"]),
            "GUACAMOLE_EXTENSION_JAR_HOST_PATH": str(root / version["jar"]["path"]),
            "GUACAMOLE_EXTENSION_JAR_SHA256": str(version["jar"]["sha256"]),
            "GUACAMOLE_ENTRYPOINT_HOST_PATH": str(root / 'scripts/guacamole-entrypoint.sh'),
            "OFFLINE_IMAGE_DIR": "offline-images",
            'FE012_21_PACKAGE_PROVENANCE_FILE': str(root / 'offline-images/PACKAGE-PROVENANCE.txt'),
        }
        if (guacd_image := version.get("guacd_image")) is not None:
            if guacd_image != f"remote-ops/guacd:{tag}":
                _fail("CONFIG_GENERATED_MATERIAL_MISMATCH")
            fields[GUACD_IMAGE_KEY] = guacd_image
            fields[COLLABORATION_FILES_KEY] = "true"
        return fields

    @staticmethod
    def _apply_material_config_fields(values, generated):
        # Compatibility rollback to stock removes fields the historical
        # Compose and controller have no consumer for.
        return {
            **{key: value for key, value in values.items()
               if key not in (GUACD_IMAGE_KEY, COLLABORATION_FILES_KEY)},
            **generated,
        }

    def _actual_config_values(
        self, current_revision: ConfigRevision
    ) -> Mapping[str, str]:
        env_path = _trusted_file(
            self.version_root / ".env", code="CONFIG_SOURCE_INVALID"
        )
        actual = parse_env(
            read_ordinary(env_path, expected_uid=0, private=True).decode("utf-8"),
            schema=DEFAULT_SCHEMA,
        )
        actual.pop(CONTROLLED_CAPABILITY_KEY, None)
        if current_revision.pve_host_mapping is not None:
            self._ensure_renderer()
            rendered = self.renderer.render_json(
                read_ordinary(self.version_root / 'docker-compose.yml', private=True).decode('utf-8'),
                parse_env(read_ordinary(env_path, private=True).decode('utf-8')),
                project_directory=str(self.version_root),
            )
            validate_pve_host_projection(rendered, current_revision.pve_host_mapping)
        return actual

    def _fields_need_pve(self, fields: Sequence[str]) -> bool:
        prefixes = (
            "APP_PROXMOX_",
            "PROXMOX_",
            "APP_DB_",
            "APP_MYSQL_",
            "APP_DATABASE_",
            "APP_RUNTIME_DB_",
            "APP_CONTROL_",
            "PROXMOX_API_TOKEN",
        )
        return any(str(field).startswith(prefixes) for field in fields)

    def _operation_config_plan(self, config_plan: ConfigPlan, *, _preflight_permit=None) -> OperationPlan:
        self._ensure_renderer()
        base = self.store.read_revision(config_plan.base_revision)
        target = self.store.read_revision(config_plan.target_revision)
        template = read_ordinary(
            self.version_root / "templates" / "docker-compose.yml", expected_uid=0
        ).decode("utf-8")
        actual_values = self._actual_config_values(base)
        observed = ConfigRevision.from_values(
            base.revision,
            base.environment,
            base.source,
            actual_values,
            role_values=render_role_expectations(self._roles_for_revision(base),
                base_values=base.values, target_values=actual_values,
                approved_fields=config_plan.allowed_fields, source=base.source),
            capability_rules=base.capability_rules,
            pve_host_mapping=base.pve_host_mapping,
        )
        before = build_compose_render(
            template,
            observed,
            renderer=self.renderer,
            capability_resolver=self.resolver,
        )
        after = build_compose_render(
            template, target, renderer=self.renderer, capability_resolver=self.resolver,
            role_expectations=render_role_expectations(self._roles_for_revision(base),
                base_values=base.values, target_values=target.values,
                approved_fields=config_plan.allowed_fields, source=base.source),
        )
        services_before = before.compose_json.get("services", {})
        services_after = after.compose_json.get("services", {})
        effective_before = {
            role: service_effective_config(before.compose_json, role)
            for role in set(services_before) | set(services_after)
        }
        effective_after = {
            role: service_effective_config(after.compose_json, role)
            for role in effective_before
        }
        services = tuple(
            sorted(
                role
                for role in set(services_before) | set(services_after)
                if effective_before[role] != effective_after[role]
                and services_after.get(role, {}).get("restart") != "no"
            )
        )
        # Compose's service hash omits top-level secret definitions. Bind the
        # exact consumers that require recreation into the rederived plan.
        secret_recreate_services = [
            role for role in services
            if (effective_before[role] or {}).get("referenced_secrets", {})
            != (effective_after[role] or {}).get("referenced_secrets", {})
        ]
        self._require_registration_staged_for_guacamole(services)
        need_drain = (
            ("pve",)
            if (
                "proxmox-refresh-worker" in services
                or self._fields_need_pve(
                    tuple(
                        key
                        for key in set(actual_values) | set(target.values)
                        if actual_values.get(key) != target.values.get(key)
                    )
                )
            )
            else ()
        )
        if ldap_revoke_policy_transition(
            base.values, target.values, source=base.source, approved_fields=config_plan.allowed_fields
        ) and (services != ("revoke-worker",) or need_drain or secret_recreate_services):
            _fail("CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID")
        return self.engine.plan_config(
            config_plan=config_plan,
            _preflight_permit=_preflight_permit,
            services=services,
            need_drain=need_drain,
            project=self._project_for_revision(target),
            metadata={
                "requires_file_publish": True,
                "config_plan": config_plan.to_mapping(),
                "secret_recreate_services": secret_recreate_services,
                "before_env_sha256": sha256(
                    read_ordinary(
                        self.version_root / ".env", expected_uid=0, private=True
                    )
                ),
                "before_compose_sha256": sha256(
                    read_ordinary(
                        self.version_root / "docker-compose.yml", expected_uid=0
                    )
                ),
                "target_compose_fingerprint": after.compose_fingerprint,
                "base_pve_host_mapping": base.pve_host_mapping,
                "target_pve_host_mapping": target.pve_host_mapping,
            },
        )

    def _ensure_renderer(self) -> None:
        if self.renderer is not None:
            return
        descriptor = read_private_json(
            self.registry_root / "host-runtime.json", expected_uid=0
        )
        if not isinstance(descriptor, Mapping):
            _fail("HOST_RUNTIME_DESCRIPTOR_INVALID")
        paths = descriptor.get("path")
        if (
            not isinstance(paths, list)
            or not paths
            or any(not isinstance(p, str) for p in paths)
        ):
            _fail("HOST_RUNTIME_DESCRIPTOR_INVALID")
        for path in paths:
            _trusted_directory(Path(path), code="HOST_RUNTIME_INVALID")
        executable = shutil.which("docker", path=os.pathsep.join(paths))
        if executable is None:
            _fail("COMPOSE_RENDERER_UNAVAILABLE")
        _trusted_file(Path(executable), code="HOST_RUNTIME_INVALID")
        self.renderer = SubprocessComposeRenderer(
            executable=executable, command_path=paths
        )

    def _resolve_migration_config(self, plan, context, high):
        from .legacy import resolve_config
        return resolve_config(self, plan, context, high)

    def _validate_migration_target(self, plan):
        revision=self.store.read_revision(plan.target_revision)
        root=_trusted_directory(Path(plan.version_root))
        self._validate_target_layout(revision,root)
        material=self.material_verifier(root,expected_source=plan.source_commit)
        generated=self._material_config_fields(material.version_record,root)
        if any(revision.values.get(name)!=value for name,value in generated.items()):
            _fail('CONFIG_GENERATED_MATERIAL_MISMATCH')

    def _publish_config_files(self, plan: OperationPlan, phase: str) -> ActionOutcome:
        config_payload = plan.metadata.get("config_plan")
        if not isinstance(config_payload, Mapping):
            return ActionOutcome("UNKNOWN", "CONFIG_PLAN_MISSING")
        revision = self.store.read_revision(str(config_payload["target_revision"]))
        if "BROWSER_TRANSPORT_MODE" in config_payload.get("allowed_fields", ()):
            # Also reject a retained pre-fix plan before stage IO or a persisted
            # stage is published. Never normalize an old revision at this point.
            validate_browser_target(revision.values)
        compose_path = self.version_root / "docker-compose.yml"
        env_path = self.version_root / ".env"
        stage_dir = self.registry_root / "journal" / plan.operation_id / "files"
        metadata_path = stage_dir / "metadata.json"
        if phase == "stage":
            from .c2_config import validate_proof
            validate_proof(revision.values,environment=self.environment,version_root=self.version_root,
                           source_commit=revision.source.source_commit,live=True,
                           pve_host_mapping=revision.pve_host_mapping,runtime_root=self.version_root)
            self._ensure_renderer()
            compose_text = read_ordinary(
                self.version_root / "templates" / "docker-compose.yml",
                expected_uid=0,
                private=False,
            ).decode("utf-8")
            rendered = build_compose_render(
                compose_text,
                revision,
                renderer=self.renderer,
                source=revision.source,
                environment=self.environment,
                config_revision=revision.revision,
                capability_resolver=self.resolver,
                role_expectations=render_role_expectations(
                    self._roles_for_revision(self.store.read_revision(plan.base_revision)),
                    base_values=self.store.read_revision(plan.base_revision).values,
                    target_values=revision.values,
                    approved_fields=plan.metadata['config_plan']['allowed_fields'],
                    source=revision.source,
                ),
            )
            stage_dir.mkdir(parents=True, exist_ok=True)
            stage_dir.chmod(0o700)
            env_stage = stage_dir / ".env"
            compose_stage = stage_dir / "docker-compose.yml"
            render_stage = stage_dir / "compose-render.json"
            compose_bytes = rendered.compose_text.encode("utf-8")
            for path, data in (
                (env_stage, rendered.env_text.encode("utf-8")),
                (compose_stage, compose_bytes),
                (render_stage, canonical_bytes(rendered.to_mapping())),
            ):
                if path.exists():
                    if read_ordinary(path, expected_uid=0, private=True) != data:
                        return ActionOutcome("UNKNOWN", "FILES_STAGE_EXTERNAL_DRIFT")
                else:
                    atomic_write(path, data, mode=0o600, replace=False)
            before_env = env_path.read_bytes() if env_path.exists() else None
            before_compose = (
                compose_path.read_bytes() if compose_path.exists() else None
            )
            metadata = {
                "version": 1,
                "operation_id": plan.operation_id,
                "target_revision": revision.revision,
                "version_root": str(self.version_root),
                "source_commit": revision.source.source_commit,
                "env_stage": str(env_stage),
                "compose_stage": str(compose_stage),
                "render_stage": str(render_stage),
                "env_sha256": sha256(env_stage.read_bytes()),
                "compose_sha256": sha256(compose_stage.read_bytes()),
                "render_sha256": sha256(render_stage.read_bytes()),
                "before_env_sha256": sha256(before_env)
                if before_env is not None
                else None,
                "before_compose_sha256": sha256(before_compose)
                if before_compose is not None
                else None,
                "status": "STAGED",
                "env_published": False,
                "compose_published": False,
            }
            atomic_write(
                metadata_path, canonical_bytes(metadata), mode=0o600, replace=True
            )
            return ActionOutcome(
                "PASS",
                "FILES_STAGED",
                fields={
                    "staged": True,
                    "published": False,
                    "env_sha256": metadata["env_sha256"],
                    "compose_sha256": metadata["compose_sha256"],
                },
            )
        if phase != "publish":
            return ActionOutcome("FAIL", "FILES_PHASE_INVALID")
        try:
            metadata = read_private_json(metadata_path, expected_uid=0)
        except ReleaseError:
            return ActionOutcome("UNKNOWN", "FILES_STAGE_MISSING")
        if (
            not isinstance(metadata, Mapping)
            or metadata.get("operation_id") != plan.operation_id
            or metadata.get("target_revision") != plan.target_revision
            or metadata.get("version_root") != str(self.version_root)
            or metadata.get("source_commit") != plan.source_commit
            or metadata.get("status") not in {"STAGED", "PUBLISHING", "PUBLISHED"}
        ):
            return ActionOutcome("UNKNOWN", "FILES_STAGE_IDENTITY_INVALID")
        env_stage = Path(str(metadata["env_stage"]))
        compose_stage = Path(str(metadata["compose_stage"]))
        expected_stage = self.registry_root / "journal" / plan.operation_id / "files"
        render_stage = Path(str(metadata["render_stage"]))
        if (
            env_stage.parent != expected_stage
            or compose_stage.parent != expected_stage
            or render_stage.parent != expected_stage
        ):
            return ActionOutcome("UNKNOWN", "FILES_STAGE_PATH_INVALID")
        staged_env = read_ordinary(env_stage, expected_uid=0, private=True)
        staged_compose = read_ordinary(compose_stage, expected_uid=0, private=True)
        if sha256(staged_env) != metadata.get("env_sha256") or sha256(
            staged_compose
        ) != metadata.get("compose_sha256"):
            return ActionOutcome("UNKNOWN", "FILES_STAGE_HASH_MISMATCH")
        current_env = env_path.read_bytes() if env_path.exists() else None
        current_compose = compose_path.read_bytes() if compose_path.exists() else None
        current_env_sha = sha256(current_env) if current_env is not None else None
        current_compose_sha = (
            sha256(current_compose) if current_compose is not None else None
        )
        if metadata.get("env_published"):
            if current_env_sha != metadata.get("env_sha256"):
                return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        elif current_env_sha != metadata.get("before_env_sha256"):
            return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        if metadata.get("compose_published"):
            if current_compose_sha != metadata.get("compose_sha256"):
                return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        elif current_compose_sha != metadata.get("before_compose_sha256"):
            return ActionOutcome("UNKNOWN", "FILES_EXTERNAL_DRIFT")
        metadata = dict(metadata)
        metadata["status"] = "PUBLISHING"
        atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)

        def publish_one(
            path: Path, data: bytes, expected: bytes | None, key: str
        ) -> bool:
            try:
                atomic_write(path, data, mode=0o600, expected=expected, replace=True)
            except ReleaseError:
                try:
                    if (
                        path.exists()
                        and read_ordinary(path, expected_uid=0, private=True) == data
                    ):
                        metadata[key] = True
                        atomic_write(
                            metadata_path,
                            canonical_bytes(metadata),
                            mode=0o600,
                            replace=True,
                        )
                except (OSError, ReleaseError):
                    pass
                return False
            if not path.exists() or path.read_bytes() != data:
                return False
            metadata[key] = True
            atomic_write(
                metadata_path, canonical_bytes(metadata), mode=0o600, replace=True
            )
            return True

        if not metadata.get("env_published") and not publish_one(
            env_path, staged_env, current_env, "env_published"
        ):
            return ActionOutcome("UNKNOWN", "FILES_ENV_PUBLICATION_UNKNOWN")
        if not metadata.get("compose_published") and not publish_one(
            compose_path, staged_compose, current_compose, "compose_published"
        ):
            return ActionOutcome("UNKNOWN", "FILES_COMPOSE_PUBLICATION_UNKNOWN")
        metadata["status"] = "PUBLISHED"
        atomic_write(metadata_path, canonical_bytes(metadata), mode=0o600, replace=True)
        return ActionOutcome(
            "PASS",
            "FILES_PUBLISHED",
            fields={
                "staged": True,
                "published": True,
                "env_sha256": metadata["env_sha256"],
                "compose_sha256": metadata["compose_sha256"],
            },
        )

    def _owner_state(self, request: Mapping[str, Any]) -> CapabilityState:
        self._ensure_runtime()
        snapshot_path = request.get(
            "snapshot_path", self.registry_root / "owner" / "current.json"
        )
        if (
            not isinstance(snapshot_path, (str, os.PathLike))
            or not Path(snapshot_path).is_absolute()
        ):
            _fail("CONTROL_BASELINE_PATH_INVALID")
        snapshot = self.owner_controller.load_snapshot(snapshot_path)
        current = self.store.current()
        if current is None or current.revision != snapshot.config_revision:
            _fail("CONTROL_BASELINE_INVALID")
        env_path = _trusted_file(
            Path(request.get("env_path", self._baseline_env_path())),
            code="CONFIG_SOURCE_INVALID",
        )
        raw = read_ordinary(env_path, expected_uid=0, private=True)
        observed = self.adapter.observe()
        if not isinstance(observed, ControlObservation):
            _fail("CONTROL_STATE_UNKNOWN")
        return CapabilityState(
            current_env=raw,
            baseline=snapshot,
            version_root=snapshot.version_root,
            source_commit=snapshot.source_commit,
            config_revision=snapshot.config_revision,
            db_enabled=observed.db_enabled,
            worker_state=observed.worker_state,
            admission=observed.admission,
            inflight=observed.inflight,
            env_path=env_path,
            environment=self.environment,
            project=self.engine.project,
            source_manifest_sha256=sha256(read_ordinary(Path(snapshot.version_root) / 'MANIFEST-SHA256.txt')),
        )

    @staticmethod
    def _ordinary_deploy_completion(plan: OperationPlan) -> bool:
        return (plan.kind == 'deploy' and plan.metadata.get('profile') == 'ordinary'
                and bool(plan.base_revision) and not plan.metadata.get('schema_transition'))

    @staticmethod
    def _shared_completion(plan):
        return (plan.kind == 'config' and not plan.metadata.get('continuation_contract') or plan.kind == 'deploy'
                and plan.metadata.get('profile') == 'ordinary'
                and not plan.metadata.get('schema_transition'))

    @staticmethod
    def _completion_owner_payload(plan, root, env_raw, capability):
        return {
            "key": CONTROLLED_CAPABILITY_KEY,
            "value": capability,
            "raw_hex": env_raw.hex(),
            "raw_sha256": sha256(env_raw),
            "version_root": str(root),
            "source_commit": plan.source_commit,
            "config_revision": plan.target_revision,
            "trusted": True,
            "completed": True,
            "producer": "config_apply",
            "accepted": True,
            "owner_uid": 0,
            "operation_id": plan.operation_id,
        }

    def _verify_ordinary_completion_owner(self, plan, root, env_raw, capability):
        try:
            revision = self.store.read_revision(plan.target_revision)
            values = parse_env(env_raw.decode('utf-8'), schema=DEFAULT_SCHEMA)
            enabled = values.pop(CONTROLLED_CAPABILITY_KEY, None)
            if (type(capability) is not bool or enabled not in {'true', 'false'}
                    or capability is not (enabled == 'true') or values != dict(revision.values)
                    or revision.environment != plan.environment or plan.environment != self.environment
                    or revision.source.source_commit != plan.source_commit
                    or Path(revision.source.version_root) != root
                    or self._project_for_revision(revision) != plan.project):
                return ActionOutcome('UNKNOWN', 'EFFECT_OWNER_SCOPE_INVALID')
            expected = canonical_bytes(self._completion_owner_payload(plan, root, env_raw, capability))
            owner_dir = _trusted_directory(self.registry_root / 'owner')
            owned = read_ordinary(_trusted_file(owner_dir / f'owned-{plan.operation_id}.json'),
                                  expected_uid=0, private=True)
            if owned != expected:
                return ActionOutcome('UNKNOWN', 'EFFECT_OWNER_RECEIPT_MISMATCH')
            current = read_ordinary(_trusted_file(owner_dir / 'current.json'),
                                    expected_uid=0, private=True)
            if current != owned:
                return ActionOutcome('UNKNOWN', 'EFFECT_OWNER_CURRENT_MISMATCH')
            return ActionOutcome('PASS', 'EFFECT_OWNER_REVERIFIED')
        except (OSError, ReleaseError, KeyError, ValueError, TypeError):
            return ActionOutcome('UNKNOWN', 'EFFECT_OWNER_READBACK_UNKNOWN')

    def _verify_partial_owner(self, plan, expected):
        try:
            context = self.engine._read_journal(self.engine._journal_path(plan.operation_id))
            owner_dir = self.registry_root/'owner'
            owned_path = owner_dir/f'owned-{plan.operation_id}.json'
            owned = read_ordinary(_trusted_file(owned_path), private=True) if os.path.lexists(owned_path) else None
            if owned is not None and owned != expected:
                return ActionOutcome('UNKNOWN', 'EFFECT_OWNER_RECEIPT_MISMATCH')
            current = self.engine._private_proof(owner_dir/'current.json')
            if current['raw_hex'] == expected.hex():
                valid = owned == expected
            elif 'completion_base_owner' in context:
                valid = current == context['completion_base_owner']
            else:
                valid = current['raw_hex'] is None and owned == expected
            return ActionOutcome('PASS' if valid else 'UNKNOWN',
                'PARTIAL_OWNER_VERIFIED' if valid else 'PARTIAL_OWNER_DRIFT')
        except (OSError, ReleaseError, KeyError, ValueError, TypeError):
            return ActionOutcome('UNKNOWN', 'PARTIAL_OWNER_UNVERIFIED')

    def _config_origin_bytes(self, plan, revision, effects):
        return canonical_bytes({'version': 1, 'environment': self.environment,
            'revision': revision.revision, 'revision_fingerprint': revision.fingerprint,
            'source_commit': plan.source_commit, 'version_root': plan.version_root,
            'project': plan.project, 'operation_id': plan.operation_id,
            'plan_sha256': sha256(canonical_bytes(plan.as_dict())), 'effects_sha256': sha256(effects)})

    def _publish_config_origin(self, plan, revision, effects):
        path = self._config_origin_path(revision)
        raw = self._config_origin_bytes(plan, revision, effects)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        _trusted_directory(path.parent)
        if os.path.lexists(path):
            if read_ordinary(_trusted_file(path), private=True) != raw:
                _fail('CONFIG_ORIGIN_CONFLICT')
        else:
            atomic_write(path, raw, mode=0o600, replace=False)

    def _validate_completion_registration(self, plan, revision, root):
        from .c2_config import validate_proof

        scope = {
            "environment": self.environment, "version_root": root,
            "source_commit": plan.source_commit, "pve_host_mapping": revision.pve_host_mapping,
            "runtime_root": root,
        }
        try:
            validate_proof(revision.values, live=True, **scope)
            return None
        except ReleaseError as error:
            witness = self.registry_root / "journal" / plan.operation_id / (
                "registration-proof-continuation.json"
            )
            if (
                error.code != "REGISTRATION_SOURCE_CHANGED" or plan.kind != "config"
                or not self._shared_completion(plan) or "guacamole" not in plan.services
                or not os.path.lexists(witness)
            ):
                raise
        return self._validate_registration_continuation(plan, revision, witness, scope)

    def _validate_registration_continuation(self, plan, revision, witness, scope):
        """Resolve a stale role identity only while publishing confirmed effects."""
        from .c2_config import ENABLED_KEY, JSON_KEY, KEYS, PROOF_KEY, PROOF_SHA_KEY, validate_proof
        from .c2_producer import DockerSourceReader
        from .c2_shared import source

        code = "REGISTRATION_PROOF_CONTINUATION_INVALID"
        journal = self.engine._read_journal(self.engine._journal_path(plan.operation_id))
        if journal.get("plan") != plan.as_dict() or not self.engine.metadata_resume_candidate(journal):
            _fail(code)
        try:
            witness_raw = read_ordinary(_trusted_file(witness), private=True)
            request = source.strict_json(witness_raw)
            if not isinstance(request, dict) or set(request) != {
                "contract", "operation_id", "plan_sha256", "target_revision", "source_commit",
                "old_proof_sha256", "new_values_path", "new_values_sha256",
            } or (
                request["contract"] != "C2_CONFIG_FINALIZATION_PROOF_V1"
                or request["operation_id"] != plan.operation_id
                or request["plan_sha256"] != sha256(canonical_bytes(plan.as_dict()))
                or request["target_revision"] != plan.target_revision
                or request["source_commit"] != plan.source_commit
                or request["old_proof_sha256"] != revision.values[PROOF_SHA_KEY]
            ):
                _fail(code)
            values_path = _trusted_file(Path(request["new_values_path"]), code=code)
            raw = read_ordinary(values_path, private=True)
            fresh = source.strict_json(raw)
            if (
                sha256(raw) != request["new_values_sha256"] or not isinstance(fresh, dict)
                or set(fresh) != set(KEYS) or fresh[ENABLED_KEY] != "true"
                or revision.values[ENABLED_KEY] != "true"
                or values_path.name != "config-values.json"
                or Path(fresh[PROOF_KEY]) != values_path.with_name("producer-proof.json")
            ):
                _fail(code)
            old_projection = source.parse_source(revision.values[JSON_KEY]).mapping()
            new_projection = source.parse_source(fresh[JSON_KEY]).mapping()
            if (
                old_projection.pop("source_version_marker") == new_projection.pop("source_version_marker")
                or old_projection != new_projection or old_projection.get("state") != "ACTIVE"
            ):
                _fail(code)
            old_proof, new_proof = (
                self._read_registration_continuation_proof(values, code)
                for values in (revision.values, fresh)
            )
            variable = {"api_identity", "guacamole_identity", "projection_sha256"}
            if (
                {key: value for key, value in old_proof.items() if key not in variable}
                != {key: value for key, value in new_proof.items() if key not in variable}
                or old_proof["project"] != plan.project
            ):
                _fail(code)
            old_guac, new_guac = old_proof["guacamole_identity"], new_proof["guacamole_identity"]
            if (
                {key: old_guac[key] for key in ("image_id", "project")}
                != {key: new_guac[key] for key in ("image_id", "project")}
                or new_guac["project"] != plan.project or old_guac["id"] == new_guac["id"]
                or datetime.fromisoformat(old_guac["started_at"])
                >= datetime.fromisoformat(new_guac["started_at"])
                or old_proof["api_identity"]["image_id"] != new_proof["api_identity"]["image_id"]
            ):
                _fail(code)
        except (OSError, KeyError, TypeError, ValueError):
            _fail(code)
        validate_proof(revision.values, live=False, **scope)
        validate_proof({**revision.values, **fresh}, live=True, **scope)
        api = DockerSourceReader(scope["runtime_root"], plan.project).service("api")
        if new_proof["api_identity"] != {"id": api["Id"], "image_id": api["Image"]}:
            _fail(code)
        return {
            "witness_sha256": sha256(witness_raw),
            "new_proof_sha256": fresh[PROOF_SHA_KEY],
        }

    @staticmethod
    def _read_registration_continuation_proof(values, code):
        from .c2_config import PROOF_KEY, PROOF_SHA_KEY
        from .c2_shared import source

        raw = read_ordinary(_trusted_file(Path(values[PROOF_KEY]), code=code), private=True)
        proof = source.strict_json(raw)
        if sha256(raw) != values[PROOF_SHA_KEY] or not isinstance(proof, dict):
            _fail(code)
        return proof

    def _completion_ldap_revoke_policy(self, plan, revision, root):
        """Seal the actual worker readiness for the one-role compatibility change."""
        if plan.kind != "config":
            return None
        fields = plan.metadata.get("config_plan", {}).get("allowed_fields", ())
        if LDAP_REVOKE_POLICY_FIELD not in fields:
            return None
        base = self.store.read_revision(plan.base_revision)
        if not ldap_revoke_policy_transition(
            base.values, revision.values, source=base.source, approved_fields=fields
        ):
            return None
        if plan.services != ("revoke-worker",) or plan.need_drain:
            _fail("CONFIG_LDAP_REVOKE_COMPAT_SCOPE_INVALID")
        from .c2_producer import DockerSourceReader

        reader = DockerSourceReader(root, plan.project)
        policy = _ldap_worker_environment(revision.values)
        expected = policy if LDAP_REVOKE_POLICY_FIELD in revision.values else {}
        api = reader.service("api")
        worker = reader.service("revoke-worker")

        def environment(row):
            pairs = [item.split("=", 1) for item in row["Config"]["Env"]
                     if item.startswith("APP_LDAP_") and "=" in item]
            result = dict(pairs)
            if len(result) != len(pairs):
                _fail("CONFIG_LDAP_REVOKE_COMPAT_LIVE_MISMATCH")
            return result

        api_policy = _ldap_worker_environment(environment(api))
        if (
            api_policy["APP_LDAP_ENABLED"] != policy["APP_LDAP_ENABLED"]
            or api_policy[LDAP_REVOKE_POLICY_FIELD] != policy[LDAP_REVOKE_POLICY_FIELD]
            or (policy["APP_LDAP_ENABLED"] == "true" and api_policy != policy)
            or environment(worker) != expected
            or worker["Image"] != api["Image"]
            or any(mount.get("Destination") in {
                "/run/secrets/ldap_query_password", "/run/secrets/ldap_ca",
            } for mount in worker.get("Mounts", []))
        ):
            _fail("CONFIG_LDAP_REVOKE_COMPAT_LIVE_MISMATCH")
        for row in (api, worker):
            labels = row["Config"]["Labels"]
            if (labels.get("com.docker.compose.project.working_dir") != str(root)
                    or labels.get("org.opencontainers.image.revision") != plan.source_commit):
                _fail("CONFIG_LDAP_REVOKE_COMPAT_LIVE_MISMATCH")
        return {
            "worker_id": worker["Id"], "image_id": worker["Image"],
            "started_at": worker["State"]["StartedAt"],
            "policy_sha256": sha256(canonical_bytes(expected)),
        }

    def _publish_completion(self, plan: OperationPlan) -> ActionOutcome:
        """Publish owned provenance only after the engine confirmed all effects."""
        # The receipt is published before parent.effect_completed. A lost return
        # must verify the completed pair before any owner write can hide drift.
        if self._shared_completion(plan):
            progress = self.engine.completion_selection_evidence(plan)
            if progress.status != 'PASS':
                return progress
            if not self.engine.service_receipt_evidence(plan.operation_id):
                return ActionOutcome('UNKNOWN', 'SERVICE_CALLER_UNCONFIRMED')
        if self._shared_completion(plan) and os.path.lexists(
                self.registry_root / 'journal' / plan.operation_id / 'effects.json'):
            receipt_path = self.registry_root/'journal'/plan.operation_id/'effects.json'
            original = read_ordinary(_trusted_file(receipt_path), private=True)
            verified = self._verify_completion(plan, allow_missing_origin=True)
            if verified.status != 'PASS':
                return verified
            if read_ordinary(_trusted_file(receipt_path), private=True) != original:
                return ActionOutcome('UNKNOWN', 'EFFECT_RECEIPT_CHANGED')
            if plan.kind == 'config':
                self._publish_config_origin(plan, self.store.read_revision(plan.target_revision), original)
            return ActionOutcome('PASS', 'EFFECTS_CONFIRMED', fields={'effect_completed': True})
        revision = self.store.read_revision(plan.target_revision)
        root = _trusted_directory(Path(plan.version_root))
        self._validate_target_layout(revision, root)
        env_raw = read_ordinary(root / ".env", expected_uid=0, private=True)
        values = parse_env(env_raw.decode("utf-8"), schema=DEFAULT_SCHEMA)
        capability = values.pop(CONTROLLED_CAPABILITY_KEY, None)
        if capability not in {"true", "false"} or values != dict(revision.values):
            return ActionOutcome("UNKNOWN", "EFFECT_CONFIG_READBACK_MISMATCH")
        compose_raw = read_ordinary(
            root / "docker-compose.yml", expected_uid=0, private=True
        )
        if plan.kind == 'deploy' and sha256(compose_raw) != plan.metadata.get('target_compose_sha256'):
            return ActionOutcome('UNKNOWN', 'EFFECT_FILES_READBACK_MISMATCH')
        control_observation = None
        from .c2_producer import verify_api_projection
        verify_api_projection(root,plan.project,revision.values,plan.source_commit)
        registration_continuation = self._validate_completion_registration(plan, revision, root)
        ldap_revoke_policy = self._completion_ldap_revoke_policy(plan, revision, root)
        if plan.kind == 'deploy' or 'pve' in plan.need_drain:
            observed = self.engine.effect_adapter(plan).observe()
            if (observed.env_enabled is not (capability == 'true') or observed.inflight is not False
                    or type(observed.db_enabled) is not bool or observed.admission is not observed.db_enabled
                    or observed.db_enabled and observed.worker_state not in {'RUNNING', 'ENABLED'}
                    or not observed.db_enabled and observed.worker_state not in {'STOPPED', 'NONE'}):
                return ActionOutcome('UNKNOWN', 'EFFECT_CONTROL_UNVERIFIED')
            control_observation = dict(observed.__dict__)
        if plan.kind == "config":
            staged = read_private_json(
                self.registry_root
                / "journal"
                / plan.operation_id
                / "files"
                / "metadata.json"
            )
            if (
                staged.get("status") != "PUBLISHED"
                or staged.get("env_sha256") != sha256(env_raw)
                or staged.get("compose_sha256") != sha256(compose_raw)
            ):
                return ActionOutcome("UNKNOWN", "EFFECT_FILES_READBACK_MISMATCH")
            if revision.pve_host_mapping is not None or plan.metadata.get('base_pve_host_mapping') is not None:
                self._ensure_renderer()
                rendered = self.renderer.render_json(compose_raw.decode('utf-8'),
                    parse_env(env_raw.decode('utf-8')), project_directory=str(root))
                validate_pve_host_projection(rendered, revision.pve_host_mapping)
                from .legacy import MigrationRuntime
                external = MigrationRuntime(self.engine.effect_adapter(plan), plan, self.registry_root)
                for role in ('api', 'revoke-worker', 'proxmox-refresh-worker'):
                    external._service(role)
        current = self.store.current()
        if (current.revision if current else '') not in {
            plan.base_revision,
            plan.target_revision,
        }:
            return ActionOutcome("UNKNOWN", "EFFECT_REVISION_CONFLICT")
        owner_dir = self.registry_root / "owner"
        if self._shared_completion(plan):
            expected = canonical_bytes(self._completion_owner_payload(plan, root, env_raw, capability == 'true'))
            partial = self._verify_partial_owner(plan, expected)
            if partial.status != 'PASS':
                return partial
        owner_dir.mkdir(mode=0o700, exist_ok=True)
        _trusted_directory(owner_dir)
        payload = self._completion_owner_payload(plan, root, env_raw, capability == 'true')
        supersession_summary = None
        if plan.metadata.get('profile') == 'legacy-supersession':
            context = read_private_json(
                self.registry_root / 'journal' / f'{plan.operation_id}.json',
                expected_uid=0,
            )
            if (
                context.get('kind') != 'deploy'
                or context.get('supersession_contract') != 'GOV-V2-04K-SUPERSESSION-v1'
                or context.get('superseded_operation_id') != plan.metadata.get('superseded_operation_id')
                or context.get('original_unknown_preserved') is not True
                or context.get('status') not in {'IN_PROGRESS', 'COMPLETE', 'UNKNOWN', 'FINALIZATION_PENDING'}
                or not isinstance(context.get('data_receipt'), Mapping)
                or not isinstance(context.get('writers_stopped_receipt'), Mapping)
                or not isinstance(context.get('writers_replaced_receipt'), Mapping)
                or not isinstance(context.get('worker_staged_receipt'), Mapping)
                or not isinstance(context.get('worker_final_receipt'), Mapping)
                or not isinstance(context.get('database_gate_receipt'), Mapping)
                or not isinstance(context.get('activation_receipt'), Mapping)
            ):
                return ActionOutcome('UNKNOWN', 'SUPERSESSION_EFFECT_PROVENANCE_INVALID')
            supersession_summary = {
                'contract': 'GOV-V2-04K-SUPERSESSION-v1',
                'superseded_operation_id': context['superseded_operation_id'],
                'original_status': 'UNKNOWN',
                'original_phase': 'WORKER_STAGED',
                'admission_before': context.get('admission_before'),
                'retained_data_source': 'APPROVED_CURRENT_DATA_RECEIPT',
                'data_receipt': context['data_receipt'],
                'writers_stopped_receipt': context['writers_stopped_receipt'],
                'database_gate_receipt': context['database_gate_receipt'],
                'writers_replaced_receipt': context['writers_replaced_receipt'],
                'worker_staged_receipt': context['worker_staged_receipt'],
                'worker_final_receipt': context['worker_final_receipt'],
                'activation_receipt': context['activation_receipt'],
                'supersession_effects': context.get('supersession_effects', {}),
            }
            payload['supersession'] = supersession_summary
        raw = canonical_bytes(payload)
        owned_path = owner_dir / f"owned-{plan.operation_id}.json"
        if owned_path.exists():
            if read_ordinary(owned_path, private=True) != raw:
                return ActionOutcome("UNKNOWN", "EFFECT_OWNER_RECEIPT_MISMATCH")
        else:
            atomic_write(owned_path, raw, mode=0o600, replace=False)
        atomic_write(owner_dir / "current.json", raw, mode=0o600)
        receipt_path = (
            self.registry_root / "journal" / plan.operation_id / "effects.json"
        )
        receipt_path.parent.mkdir(mode=0o700, exist_ok=True)
        _trusted_directory(receipt_path.parent)
        receipt = {
            "operation_id": plan.operation_id,
            "source_commit": plan.source_commit,
            "target_revision": plan.target_revision,
            "version_root": str(root),
            "env_sha256": sha256(env_raw),
            "compose_sha256": sha256(compose_raw),
            "status": "EFFECTS_CONFIRMED",
            'env_identity': self._effect_identity(root / '.env'),
            'compose_identity': self._effect_identity(root / 'docker-compose.yml'),
            'control_observation': control_observation,
        }
        if registration_continuation is not None:
            receipt['registration_proof_continuation'] = registration_continuation
        if ldap_revoke_policy is not None:
            receipt['ldap_revoke_policy'] = ldap_revoke_policy
        if supersession_summary is not None:
            receipt['supersession'] = supersession_summary
        if plan.metadata.get('profile')=='legacy-migrate':
            from .legacy import effective_plan
            context=read_private_json(self.registry_root/'journal'/(plan.operation_id+'.json'))
            if (effective_plan(context,self.store).as_dict()!=plan.as_dict()
                    or not isinstance(context.get('worker_staged_receipt'),Mapping)
                    or not isinstance(context.get('worker_final_receipt'),Mapping)):
                return ActionOutcome('UNKNOWN','LEGACY_WORKER_RECEIPT_REQUIRED')
            receipt['worker_staged_receipt']=context['worker_staged_receipt']
            receipt['worker_final_receipt']=context['worker_final_receipt']
        receipt_raw = canonical_bytes(receipt)
        if receipt_path.exists():
            if read_ordinary(receipt_path, private=True) != receipt_raw:
                return ActionOutcome("UNKNOWN", "EFFECT_RECEIPT_MISMATCH")
        else:
            atomic_write(receipt_path, receipt_raw, mode=0o600, replace=False)
        if plan.kind == 'config':
            self._publish_config_origin(plan, revision, receipt_raw)
        return ActionOutcome(
            "PASS", "EFFECTS_CONFIRMED", fields={"effect_completed": True}
        )

    @staticmethod
    def _effect_identity(path: Path) -> Mapping[str, int]:
        item = path.lstat()
        return {key: getattr(item, key) for key in
                ('st_dev', 'st_ino', 'st_uid', 'st_gid', 'st_mode', 'st_nlink', 'st_size', 'st_mtime_ns')}

    def _verify_completion(self, plan: OperationPlan, *, allow_missing_origin=False) -> ActionOutcome:
        try:
            from .c2_producer import verify_api_projection
            verify_api_projection(Path(plan.version_root),plan.project,
                                  self.store.read_revision(plan.target_revision).values,plan.source_commit)
            ordinary = self._shared_completion(plan)
            if ordinary:
                progress = self.engine.completion_selection_evidence(plan)
                if progress.status != 'PASS':
                    return progress
                if not self.engine.service_receipt_evidence(plan.operation_id):
                    return ActionOutcome('UNKNOWN', 'SERVICE_CALLER_UNCONFIRMED')
                revision = self.store.read_revision(plan.target_revision)
                registration_continuation = self._validate_completion_registration(
                    plan, revision, Path(plan.version_root)
                )
                ldap_revoke_policy = self._completion_ldap_revoke_policy(
                    plan, revision, Path(plan.version_root)
                )
            receipt_path = self.registry_root / 'journal' / plan.operation_id / 'effects.json'
            if ordinary:
                receipt_raw = read_ordinary(_trusted_file(receipt_path), expected_uid=0, private=True)
                receipt = json.loads(receipt_raw)
                if not isinstance(receipt, Mapping):
                    return ActionOutcome('UNKNOWN', 'EFFECT_RECEIPT_IDENTITY_INVALID')
            else:
                receipt = read_private_json(receipt_path)
            root = Path(plan.version_root)
            if (receipt.get('operation_id') != plan.operation_id or receipt.get('target_revision') != plan.target_revision
                    or receipt.get('source_commit') != plan.source_commit or receipt.get('version_root') != str(root)):
                return ActionOutcome('UNKNOWN', 'EFFECT_RECEIPT_IDENTITY_INVALID')
            files, identities = {}, {}
            for name, key in (('.env', 'env'), ('docker-compose.yml', 'compose')):
                path = _trusted_file(root / name)
                files[key] = read_ordinary(path, private=True)
                identities[key] = self._effect_identity(path)
                if (sha256(files[key]) != receipt.get(key + '_sha256')
                        or identities[key] != receipt.get(key + '_identity')):
                    return ActionOutcome('UNKNOWN', 'EFFECT_EXTERNAL_DRIFT')
            self._validate_target_layout(self.store.read_revision(plan.target_revision), root)
            requires_control = plan.kind == 'deploy' or 'pve' in plan.need_drain
            observation = None
            if receipt.get('control_observation') is not None or ordinary and requires_control:
                observed = self.engine.effect_adapter(plan).observe()
                observation = dict(observed.__dict__)
                if observation != receipt.get('control_observation'):
                    return ActionOutcome('UNKNOWN', 'EFFECT_CONTROL_DRIFT')
                if ordinary:
                    if (type(observed.env_enabled) is not bool or type(observed.db_enabled) is not bool
                            or observed.inflight is not False or observed.admission is not observed.db_enabled
                            or observed.db_enabled and observed.worker_state not in {'RUNNING', 'ENABLED'}
                            or not observed.db_enabled and observed.worker_state not in {'STOPPED', 'NONE'}):
                        return ActionOutcome('UNKNOWN', 'EFFECT_CONTROL_DRIFT')
            if ordinary:
                if not requires_control:
                    observation = None
                expected_receipt = {'operation_id': plan.operation_id, 'source_commit': plan.source_commit,
                    'target_revision': plan.target_revision, 'version_root': str(root),
                    'env_sha256': sha256(files['env']), 'compose_sha256': sha256(files['compose']),
                    'status': 'EFFECTS_CONFIRMED', 'env_identity': identities['env'],
                    'compose_identity': identities['compose'], 'control_observation': observation}
                if registration_continuation is not None:
                    expected_receipt['registration_proof_continuation'] = registration_continuation
                if ldap_revoke_policy is not None:
                    expected_receipt['ldap_revoke_policy'] = ldap_revoke_policy
                if receipt_raw != canonical_bytes(expected_receipt):
                    return ActionOutcome('UNKNOWN', 'EFFECT_RECEIPT_MISMATCH')
                capability = parse_env(files['env'].decode('utf-8'), schema=DEFAULT_SCHEMA).get(CONTROLLED_CAPABILITY_KEY)
                if requires_control and observed.env_enabled is not (capability == 'true'):
                    return ActionOutcome('UNKNOWN', 'EFFECT_CONTROL_DRIFT')
                owner = self._verify_ordinary_completion_owner(plan, root, files['env'], capability == 'true')
                if owner.status != 'PASS':
                    return owner
                if plan.kind == 'config':
                    revision = self.store.read_revision(plan.target_revision)
                    origin_path = self._config_origin_path(revision)
                    if os.path.lexists(origin_path):
                        if read_ordinary(_trusted_file(origin_path), private=True) != self._config_origin_bytes(plan, revision, receipt_raw):
                            return ActionOutcome('UNKNOWN', 'CONFIG_ORIGIN_CONFLICT')
                    else:
                        context = self.engine._read_journal(self.engine._journal_path(plan.operation_id))
                        if not allow_missing_origin or context.get('effect_completed') is not False:
                            return ActionOutcome('UNKNOWN', 'CONFIG_ORIGIN_MISSING')
            if plan.kind == 'config' and (plan.metadata.get('target_pve_host_mapping') is not None
                    or plan.metadata.get('base_pve_host_mapping') is not None):
                revision = self.store.read_revision(plan.target_revision)
                self._ensure_renderer()
                rendered = self.renderer.render_json(
                    read_ordinary(root / 'docker-compose.yml', private=True).decode('utf-8'),
                    parse_env(read_ordinary(root / '.env', private=True).decode('utf-8')),
                    project_directory=str(root))
                validate_pve_host_projection(rendered, revision.pve_host_mapping)
                from .legacy import MigrationRuntime
                external = MigrationRuntime(self.engine.effect_adapter(plan), plan, self.registry_root)
                for role in ('api', 'revoke-worker', 'proxmox-refresh-worker'):
                    external._service(role)
            if plan.kind == 'deploy':
                verified = self.engine.effect_adapter(plan).validate_deployment(plan, 'after')
                if verified.status != 'PASS' or not all(verified.fields.get(key) is True for key in
                        ('source_verified', 'images_verified', 'schema_verified', 'dependencies_verified', 'healthy')):
                    return ActionOutcome('UNKNOWN', 'EFFECT_DEPLOYMENT_DRIFT')
            if plan.metadata.get('profile') == 'legacy-supersession':
                context = read_private_json(
                    self.registry_root / 'journal' / f'{plan.operation_id}.json',
                    expected_uid=0,
                )
                summary = receipt.get('supersession')
                if (
                    not isinstance(summary, Mapping)
                    or summary.get('contract') != 'GOV-V2-04K-SUPERSESSION-v1'
                    or summary.get('superseded_operation_id') != plan.metadata.get('superseded_operation_id')
                    or summary.get('original_status') != 'UNKNOWN'
                    or summary.get('admission_before') != context.get('admission_before')
                    or summary.get('retained_data_source') != 'APPROVED_CURRENT_DATA_RECEIPT'
                    or summary.get('data_receipt') != context.get('data_receipt')
                    or summary.get('writers_stopped_receipt') != context.get('writers_stopped_receipt')
                    or summary.get('writers_replaced_receipt') != context.get('writers_replaced_receipt')
                    or summary.get('worker_staged_receipt') != context.get('worker_staged_receipt')
                    or summary.get('worker_final_receipt') != context.get('worker_final_receipt')
                    or summary.get('database_gate_receipt') != context.get('database_gate_receipt')
                    or summary.get('activation_receipt') != context.get('activation_receipt')
                ):
                    return ActionOutcome('UNKNOWN', 'SUPERSESSION_EFFECT_PROVENANCE_INVALID')
                active = self.store.read_active_selection()
                selected = (isinstance(active, Mapping) and active.get('operation_id') == plan.operation_id
                    and active.get('source_commit') == plan.source_commit
                    and active.get('config_revision_at_selection') == plan.target_revision)
                before_selection = (not context.get('active_published') and isinstance(active, Mapping)
                    and active.get('source_commit') == self.store.read_revision(plan.base_revision).source.source_commit
                    and active.get('version_root') == self.store.read_revision(plan.base_revision).source.version_root)
                if not (selected or before_selection):
                    return ActionOutcome('UNKNOWN', 'SUPERSESSION_ACTIVE_PUBLICATION_INVALID')
                owner = read_private_json(self.registry_root / 'owner' / 'current.json', expected_uid=0)
                if owner.get('supersession') != summary:
                    return ActionOutcome('UNKNOWN', 'SUPERSESSION_OWNER_PUBLICATION_INVALID')
            if plan.metadata.get('profile')=='legacy-migrate':
                from .legacy import effective_plan, MigrationRuntime
                context=read_private_json(self.registry_root/'journal'/(plan.operation_id+'.json'))
                if (effective_plan(context,self.store).as_dict()!=plan.as_dict()
                        or receipt.get('worker_staged_receipt')!=context.get('worker_staged_receipt')
                        or receipt.get('worker_final_receipt')!=context.get('worker_final_receipt')):
                    return ActionOutcome('UNKNOWN','LEGACY_WORKER_RECEIPT_DRIFT')
                adapter=self.engine.effect_adapter(plan)
                external=getattr(adapter,'migration_runtime',None) or MigrationRuntime(adapter,plan,self.registry_root)
                external.assert_final_worker(receipt['worker_final_receipt'],context['admission_before'])
            return ActionOutcome('PASS', 'EFFECTS_REVERIFIED')
        except (OSError, ReleaseError, ValueError, TypeError):
            return ActionOutcome('UNKNOWN', 'EFFECT_READBACK_UNKNOWN')

    def _control_context(self) -> Mapping[str, Any]:
        current = self.store.current()
        if current is None:
            _fail('CONTROL_REVISION_UNKNOWN')
        revision = self.store.read_revision(current.revision)
        root = _trusted_directory(Path(revision.source.version_root))
        if root != self.version_root or self._project_for_revision(revision) != self.engine.project:
            _fail('CONTROL_SOURCE_IDENTITY_INVALID')
        self._validate_target_layout(revision, root)
        from types import SimpleNamespace
        self._committed_config_origin(SimpleNamespace(root=root, project=self.engine.project), revision)
        return {'version_root': str(root), 'source_commit': revision.source.source_commit,
                'config_revision': current.revision, 'revision_fingerprint': revision.fingerprint}

    def _verify_owner_source(self, state: CapabilityState) -> SourceVerification:
        root = _trusted_directory(Path(state.version_root))
        current = self.store.current()
        if current is None or current.revision != state.config_revision:
            _fail('CONTROL_OWNER_IDENTITY_CHANGED')
        revision = self.store.read_revision(current.revision)
        if self._complete_material_required:
            if (revision.source.version_root != state.version_root
                    or revision.source.source_commit != state.source_commit):
                _fail('CONTROL_OWNER_IDENTITY_CHANGED')
        legacy = self._control_legacy_layout
        if legacy is not None and Path(legacy.root) == root:
            layout = resolve_layout(root, allow_legacy=True, expected_source=state.source_commit)
        else:
            layout = self.material_verifier(root, expected_source=state.source_commit).layout
        return SourceVerification(version_root=str(root), source_commit=layout.source_commit,
                                  manifest_sha256=sha256(read_ordinary(root / 'MANIFEST-SHA256.txt')))

    def _roles_for_revision(self, revision: ConfigRevision) -> Mapping[str, RoleSnapshot]:
        """Use a completed approved projection without rewriting its input revision."""
        from .source_material import approved_role_values
        return approved_role_values(self.registry_root, revision)

    def _require_registration_staged_for_guacamole(self, services) -> None:
        if 'guacamole' not in services:
            return
        current = self.store.current()
        if current is None:
            return
        base = self.store.read_revision(current.revision)
        from .c2_config import JSON_KEY, ENABLED_KEY, validate_values
        if JSON_KEY not in base.values and ENABLED_KEY not in base.values:
            return  # Historical source without C2 fields.
        if JSON_KEY not in base.values or base.values.get(ENABLED_KEY, 'false') != 'false':
            _fail('REGISTRATION_SOURCE_STAGE_REQUIRED')
        parsed = validate_values(base.values)
        if parsed is not None and parsed.state != 'STAGED':
            _fail('REGISTRATION_SOURCE_STAGE_REQUIRED')
        from .c2_producer import verify_api_projection
        verify_api_projection(Path(base.source.version_root), self._project_for_revision(base),
                              base.values, base.source.source_commit)

    def _require_guac_db_volume(
        self, source: ConfigRevision, target: ConfigRevision, material,
        *, upgrade_services: Sequence[str] = (), observed_values: Mapping[str, Any] | None = None,
    ) -> None:
        if (not self._complete_material_required or material is None
                or material.version_record.get("guac_db_image") != "mysql:8.4"):
            return
        database = source.role_values.get("guac-db")
        if database is None or database.image not in {"mysql:8.0", "mysql:8.4"}:
            _fail("DEPLOY_GUAC_DB_SOURCE_UNVERIFIED")

        upgrading = database.image == "mysql:8.0"
        default_volume = "remote-ops-p2-003-guac-mysql84"
        field = "GUAC_MYSQL_VOLUME_NAME"
        source_volume = source.values.get(field) or (
            "remote-ops-p2-003-guac-mysql80" if upgrading else default_volume
        )
        target_volume = target.values.get(field)
        if upgrading:
            if "guac-db" not in upgrade_services:
                _fail("DEPLOY_GUAC_DB_SERVICE_REQUIRED")
            if (not target_volume or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", target_volume)
                    or target_volume == source_volume):
                _fail("DEPLOY_GUAC_DB_VOLUME_REQUIRED")
        else:
            if (target_volume or default_volume) != source_volume:
                _fail("DEPLOY_GUAC_DB_VOLUME_CHANGE_FORBIDDEN")
            if observed_values is not None:
                if (observed_values.get(field) or default_volume) != source_volume:
                    _fail("DEPLOY_GUAC_DB_SOURCE_UNVERIFIED")
                return

        project = self._project_for_revision(source)
        if self._project_for_revision(target) != project:
            _fail("DEPLOY_GUAC_DB_SOURCE_UNVERIFIED")
        self._ensure_renderer()
        from .c2_producer import DockerSourceReader

        command_env = {"PATH": os.pathsep.join(self.renderer.command_path), "HOME": "/root", "LANG": "C.UTF-8"}
        reader = DockerSourceReader(
            Path(source.source.version_root), project, docker=self.renderer.executable,
            runner=lambda args, **kwargs: subprocess.run(args, env=command_env, **kwargs),
        )
        try:
            live = reader.service("guac-db")
            mounts = [mount for mount in live["Mounts"] if mount.get("Destination") == "/var/lib/mysql"]
            if (live["Config"].get("Image") != database.image or len(mounts) != 1
                    or mounts[0].get("Type") != "volume" or mounts[0].get("Name") != source_volume):
                _fail("DEPLOY_GUAC_DB_SOURCE_UNVERIFIED")
            target_in_use = upgrading and reader.run(["ps", "-q", "--filter", f"volume={target_volume}"]).strip()
        except (ReleaseError, OSError, KeyError, ValueError, TypeError):
            _fail("DEPLOY_GUAC_DB_SOURCE_UNVERIFIED")
        if target_in_use:
            _fail("DEPLOY_GUAC_DB_VOLUME_IN_USE")

    @staticmethod
    def _require_guacd_replacement(source, target, services):
        current_image = source.values.get(GUACD_IMAGE_KEY, STOCK_GUACD_IMAGE)
        target_image = target.values.get(GUACD_IMAGE_KEY, STOCK_GUACD_IMAGE)
        if current_image != target_image and not {
            "api", "revoke-worker", "gateway", "gateway-worker", "guacamole", "guacd"
        } <= set(services):
            _fail("DEPLOY_COLLABORATION_FILES_SERVICES_REQUIRED")

    @staticmethod
    def _asset_catalog(revision):
        root = Path(revision.source.version_root)
        key = "GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"
        actual = parse_env(read_ordinary(root / ".env", private=True).decode(), schema=DEFAULT_SCHEMA)
        if any(actual.get(name) != revision.values.get(name) for name in (key, "COMPOSE_PROJECT_NAME")):
            _fail("DEPLOY_ASSET_INPUT_CHANGED")
        path = _trusted_file(root / revision.values[key], code="DEPLOY_ASSET_CATALOG_INVALID")
        return path, read_ordinary(path, private=True)

    def _require_asset_store_transition(self, source, target, material, services):
        """Validate again under the deployment mutex before any transition effect."""
        enabled = material.version_record.get("static_materials_profile") in ASSET_STORE_PROFILES
        sealed = material.version_record.get("static_materials_profile") == SEALED_PROFILE
        was_sealed = False
        previous = False
        if source is not None and source.source.material_digest is None:
            guacamole = source.role_values.get("guacamole")
            if enabled or any(
                volume.target in ("/run/remote-ops/assets", "/run/secrets/remote_ops_asset_key")
                for volume in getattr(guacamole, "volumes", ())
            ):
                _fail("DEPLOY_ASSET_SOURCE_UNVERIFIED")
        if source is not None and source.source.material_digest is not None:
            try:
                record = json.loads(read_ordinary(Path(source.source.version_root) / "VERSION.json"))
            except (OSError, ValueError, ReleaseError):
                raise ReleaseError("DEPLOY_ASSET_SOURCE_UNVERIFIED") from None
            if not isinstance(record, dict):
                _fail("DEPLOY_ASSET_SOURCE_UNVERIFIED")
            if (record.get("source_commit") != source.source.source_commit
                    or sha256(canonical_bytes(record)) != source.source.material_digest):
                _fail("DEPLOY_ASSET_SOURCE_UNVERIFIED")
            previous = record.get("static_materials_profile") in ASSET_STORE_PROFILES
            was_sealed = record.get("static_materials_profile") == SEALED_PROFILE
        if not enabled and not previous:
            return
        from .asset_store import AssetStore, merged_catalog, plain_base_catalog

        project = self._project_for_revision(target)
        if source is not None and self._project_for_revision(source) != project:
            _fail("DEPLOY_ASSET_PROJECT_INVALID")
        if (previous != enabled or sealed != was_sealed) and "guacamole" not in services:
            _fail("DEPLOY_ASSET_SERVICE_REQUIRED")
        for revision, dynamic in ((source, previous), (target, enabled)):
            if revision is not None and _asset_store_roles(
                revision.role_values, project, enabled=dynamic
            ) != revision.role_values:
                _fail("DEPLOY_ASSET_MOUNTS_INVALID")
        try:
            store = AssetStore(project)
            start = store.index()
            target_path, target_raw = self._asset_catalog(target)
            if enabled:
                effective_target = merged_catalog(store, target_raw, sealed=sealed)
            else:
                effective_target = target_raw
            if start or (source is not None and (sealed or was_sealed)):
                if source is None:
                    _fail("DEPLOY_ASSET_SOURCE_UNVERIFIED")
                source_path, source_raw = self._asset_catalog(source)
                effective_source = merged_catalog(store, source_raw, sealed=was_sealed)
                if sealed and not was_sealed:
                    from .asset_store import verify_migration
                    verify_migration(store, source_raw, target_raw)
                if was_sealed and not sealed and (target_path == source_path or
                        plain_base_catalog(store, target_raw) != effective_source):
                    _fail("DEPLOY_ASSET_ROLLBACK_EXPORT_REQUIRED")
                if not previous and source_raw != effective_source:
                    _fail("DEPLOY_ASSET_SOURCE_UNVERIFIED")
                if not enabled and (target_path == source_path or target_raw != effective_source):
                    _fail("DEPLOY_ASSET_ROLLBACK_EXPORT_REQUIRED")
                if effective_target != effective_source:
                    _fail("DEPLOY_ASSET_CATALOG_CHANGED")
                if source_raw != read_ordinary(source_path, private=True):
                    _fail("DEPLOY_ASSET_INPUT_CHANGED")
            if start != store.index() or target_raw != read_ordinary(target_path, private=True):
                _fail("DEPLOY_ASSET_INPUT_CHANGED")
        except (OSError, ValueError, KeyError, TypeError, ReleaseError) as failure:
            if isinstance(failure, ReleaseError) and failure.code.startswith("DEPLOY_ASSET_"):
                raise
            raise ReleaseError("DEPLOY_ASSET_STORE_UNVERIFIED") from None

    def _validate_operation_inputs(self, plan: OperationPlan) -> ActionOutcome:
        try:
            revision = self.store.read_revision(plan.target_revision)
            root = _trusted_directory(Path(plan.version_root))
            material = self._validate_target_layout(revision, root)
            current = self.store.current()
            if (current.revision if current else '') != plan.base_revision:
                return ActionOutcome('UNKNOWN', 'OPERATION_INPUT_STALE')
            self._require_registration_staged_for_guacamole(plan.services)
            if plan.kind == 'config':
                self._config_plan_from_mapping(plan.metadata['config_plan'])
            else:
                profile = plan.metadata.get('profile', 'ordinary')
                if profile not in {'ordinary', 'retained-rollback', 'legacy-migrate'}:
                    return ActionOutcome('UNKNOWN', 'DEPLOY_PROFILE_INVALID')
                source_revision = self.store.read_revision(current.revision) if current else None
                activates_access = self._require_hospital_access_policy(source_revision, revision, deploy=True)
                if activates_access and (source_revision is None or not self._complete_material_required
                                         or profile == "legacy-migrate"
                                         or not plan.metadata.get("schema_transition", {}).get("hospital_access_activation")):
                    return ActionOutcome('UNKNOWN', 'SCHEMA_HOSPITAL_ACCESS_MUST_BE_STAGED')
                configured = read_private_json(root / 'config' / 'CONFIGURED.json')
                if (configured.get('target_revision') != plan.target_revision
                        or configured.get('revision_fingerprint') != revision.fingerprint
                        or sha256(read_ordinary(root / '.env', private=True)) != plan.metadata.get('target_env_sha256')
                        or sha256(read_ordinary(root / 'docker-compose.yml', private=True)) != plan.metadata.get('target_compose_sha256')):
                    return ActionOutcome('UNKNOWN', 'DEPLOY_PLAN_STALE')
                if self._complete_material_required and profile != "legacy-migrate":
                    self._require_asset_store_transition(source_revision, revision, material, plan.services)
                if (profile in {"ordinary", "retained-rollback"} and current is not None
                        and self._complete_material_required):
                    self._require_guacd_replacement(source_revision, revision, plan.services)
                    self._require_guac_db_volume(
                        source_revision, revision, material,
                        upgrade_services=plan.services,
                    )
                    from .schema_transition import fe010_schema_mode
                    from .source_material import verify_bound_source

                    source = verify_bound_source(
                        Path(source_revision.source.version_root), source_revision.source,
                    )
                    schema_mode = fe010_schema_mode(
                        {row["service"]: row for row in source.version_record["required_db_schemas"]},
                        {row["service"]: row for row in material.version_record["required_db_schemas"]},
                        plan.services,
                    )
                    if schema_mode:
                        binding = plan.metadata.get("schema_transition", {})
                        if (
                            binding.get("version") != 2
                            or (binding.get("mode") == "retained_rollback")
                            != (schema_mode == "retained_rollback")
                        ):
                            return ActionOutcome('UNKNOWN', 'SCHEMA_PAIRED_TRANSITION_REQUIRED')
            return ActionOutcome('PASS', 'OPERATION_INPUT_VERIFIED')
        except ReleaseError as exc:
            if exc.code.startswith(('REGISTRATION_', 'DEPLOY_GUAC_DB_', 'DEPLOY_ASSET_', 'SCHEMA_HOSPITAL_ACCESS_')):
                return ActionOutcome('UNKNOWN', exc.code)
            return ActionOutcome('UNKNOWN', 'OPERATION_INPUT_STALE')
        except (KeyError, ValueError, TypeError, OSError):
            return ActionOutcome('UNKNOWN', 'OPERATION_INPUT_STALE')

    def _publish_control_completion(self, context: Mapping[str, Any], *, parent_lock) -> ActionOutcome:
        try:
            current = self.store.current()
            if current is None:
                return ActionOutcome('UNKNOWN', 'CONTROL_REVISION_UNKNOWN')
            revision = self.store.read_revision(current.revision)
            if (context.get('config_revision') != current.revision
                    or context.get('revision_fingerprint') != revision.fingerprint
                    or context.get('source_commit') != revision.source.source_commit
                    or context.get('version_root') != revision.source.version_root):
                return ActionOutcome('UNKNOWN', 'CONTROL_SOURCE_IDENTITY_INVALID')
            root = _trusted_directory(Path(str(context['version_root'])))
            self._validate_target_layout(revision, root)
            raw = read_ordinary(root / '.env', private=True)
            target = bytes.fromhex(str(context['target_env_hex']))
            if (raw != target or sha256(raw) != context.get('target_env_sha256')
                    or self._effect_identity(root / '.env') != context.get('target_env_identity')):
                return ActionOutcome('UNKNOWN', 'CONTROL_COMPLETION_DRIFT')
            if isinstance(self.adapter, SubprocessActionAdapter):
                expected = 'ENABLE_CONFIRMED' if context['action'] == 'enable' else 'DISABLE_DRAIN_CONFIRMED'
                receipt = context.get('control_receipt', {})
                if context.get('control_code') != expected or receipt.get('RESULT') != 'PASS':
                    return ActionOutcome('UNKNOWN', 'CONTROL_RECEIPT_UNVERIFIED')
            values = parse_env(raw.decode('utf-8'), schema=None, allow_unknown=True)
            before = parse_env(bytes.fromhex(str(context['before_env_hex'])).decode('utf-8'), schema=None, allow_unknown=True)
            capability = values.pop(CONTROLLED_CAPABILITY_KEY, None)
            before.pop(CONTROLLED_CAPABILITY_KEY, None)
            if values != before or capability not in {'true', 'false'}:
                return ActionOutcome('UNKNOWN', 'CONTROL_COMPLETION_DRIFT')
            observed = self.adapter.observe()
            if (observed.inflight is not False or observed.db_enabled is not (context['action'] == 'enable')
                    or context['action'] == 'enable' and (capability != 'true' or observed.worker_state != 'RUNNING')
                    or context['action'] == 'disable' and observed.worker_state not in {'STOPPED', 'NONE'}):
                return ActionOutcome('UNKNOWN', 'CONTROL_COMPLETION_UNVERIFIED')
            owner = self.registry_root / 'owner'
            owner.mkdir(mode=0o700, exist_ok=True)
            _trusted_directory(owner)
            payload = {'key': CONTROLLED_CAPABILITY_KEY, 'value': capability == 'true', 'raw_hex': raw.hex(),
                       'raw_sha256': sha256(raw), 'version_root': revision.source.version_root,
                       'source_commit': revision.source.source_commit, 'config_revision': current.revision,
                       'trusted': True, 'completed': True, 'producer': 'control_complete', 'accepted': True,
                       'owner_uid': 0, 'operation_id': context['operation_id']}
            with parent_lock.control(self.engine.control_lock_path) as low:
                low.assert_valid()
                if (read_ordinary(root / '.env', private=True) != target
                        or self._effect_identity(root / '.env') != context['target_env_identity']
                        or self.store.current().revision != current.revision):
                    return ActionOutcome('UNKNOWN', 'CONTROL_COMPLETION_DRIFT')
                path = owner / ('owned-' + str(context['operation_id']) + '.json')
                encoded = canonical_bytes(payload)
                if path.exists():
                    if read_ordinary(path, private=True) != encoded:
                        return ActionOutcome('UNKNOWN', 'CONTROL_COMPLETION_DRIFT')
                else:
                    atomic_write(path, encoded, replace=False)
                atomic_write(owner / 'current.json', encoded)
            return ActionOutcome('PASS', 'CONTROL_SOURCE_REGISTERED')
        except (OSError, KeyError, ValueError, TypeError, ReleaseError):
            return ActionOutcome('UNKNOWN', 'CONTROL_COMPLETION_UNKNOWN')


class _RuntimePreflightBaseline:
    """Read-only file/container observations shared by bounded approvals."""

    def _containers(self, project):
        """Complete stable all/running projections; values stay private."""
        self.app._ensure_renderer()
        executable = self.app.renderer.executable
        command_env = {'PATH':os.pathsep.join(self.app.renderer.command_path),
                       'HOME':'/root','LANG':'C.UTF-8'}
        def run(args):
            result = subprocess.run([executable,*args],capture_output=True,timeout=30,env=command_env)
            if result.returncode:
                _fail('CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE')
            return result.stdout
        def ids(running):
            args = ['ps','-q' if running else '-aq','--no-trunc',
                    '--filter','label=com.docker.compose.project='+project]
            values = run(args).decode('ascii').split()
            if len(values) != len(set(values)) or any(not re.fullmatch('[0-9a-f]{64}',x) for x in values):
                _fail('CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE')
            return sorted(values)
        all_ids, running = ids(False), ids(True)
        if not all_ids or not set(running) <= set(all_ids):
            _fail('CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE')
        try:
            rows = json.loads(run(['inspect',*all_ids]))
            if {row['Id'] for row in rows} != set(all_ids) or len(rows) != len(all_ids):
                raise ValueError()
            projection = {}
            for row in rows:
                if row['Config'].get('Labels',{}).get('com.docker.compose.project') != project:
                    raise ValueError()
                projection[row['Id']] = {
                    'image':row['Image'],'running':row['State']['Running'],'status':row['State']['Status'],
                    'process':{key:row['State'][key] for key in
                               ('Pid','StartedAt','FinishedAt','Paused','Restarting','OOMKilled','Dead','ExitCode')},
                    'restart_count':row['RestartCount'],'config':row['Config'],'host_config':row['HostConfig'],
                    'mounts':sorted(row['Mounts'],key=lambda x:canonical_bytes(x)),
                    'networks':row['NetworkSettings']['Networks'],
                }
        except (ValueError,TypeError,KeyError):
            _fail('CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE')
        if (ids(False),ids(True)) != (all_ids,running):
            _fail('CONFIG_PREFLIGHT_BASELINE_CHANGED')
        if sorted(k for k,v in projection.items() if v['running']) != running:
            _fail('CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE')
        return {'all_ids':all_ids,'running_ids':running,'sha256':sha256(canonical_bytes(projection))}

    def baseline(self, project, extra_files=()):
        """Read-only approval input. It never authorizes or claims an operation."""
        root, registry = self.app.version_root, self.app.registry_root
        paths = [registry/'current-config.json',registry/'active-deployment.json',
                 registry/'owner/current.json',registry/'host-runtime.json',root/'.env',
                 root/'docker-compose.yml',root/'VERSION.json',root/'SOURCE-COMMIT.txt',
                 root/'MANIFEST-SHA256.txt']
        extra = sorted(set(str(Path(x)) for x in extra_files))
        paths.extend(Path(x) for x in extra)
        files = {}
        for path in paths:
            if not path.is_absolute() or path.resolve() != path:
                _fail('CONFIG_PREFLIGHT_BASELINE_UNAVAILABLE')
            if not path.exists() and not path.is_symlink():
                files[str(path)] = {'absent':True}
                continue
            identity = content_file_identity(path.lstat())
            raw = read_ordinary(path,expected_identity=identity)
            files[str(path)] = {'bytes':len(raw),'sha256':sha256(raw),'identity':identity}
        return {'files':files,'containers':self._containers(project),'extra_files':extra}


class _ConfigPreflightResume(_RuntimePreflightBaseline):
    """One PM-bound, same-ID replan of an archived no-effect config failure."""

    CONTRACT = 'CONFIG_PREFLIGHT_RESUME_V1'
    APPROVAL_KEYS = {'version','contract','approved_by','operation_id','environment','project',
                     'source','base_revision','target_revision','target_fingerprint','allowed_fields',
                     'original_journal','original_plan_sha256','baseline'}

    def __init__(self, app, operation_id, approval_path):
        self.app, self.engine = app, app.engine
        try:
            if str(uuid.UUID(operation_id)) != operation_id:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            _fail('CONFIG_PREFLIGHT_APPROVAL_INVALID')
        self.operation_id = operation_id
        self.approval_path = Path(approval_path)
        self.directory = self.engine.journal_dir / operation_id / 'preflight-resume'

    @staticmethod
    def _decode(raw):
        def unique(pairs):
            if len({key for key,_ in pairs}) != len(pairs):
                raise ValueError()
            return dict(pairs)
        try:
            if len(raw) > 256 * 1024:
                raise ValueError()
            value = json.loads(raw, object_pairs_hook=unique,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, TypeError, UnicodeError):
            _fail('CONFIG_PREFLIGHT_APPROVAL_INVALID')

    @staticmethod
    def _reference(path, raw):
        return {'path':str(path),'bytes':len(raw),'sha256':sha256(raw)}


    def _persist(self, name, raw):
        path = self.directory/name
        if path.exists() or path.is_symlink():
            if read_ordinary(path,private=True) != raw:
                _fail('CONFIG_PREFLIGHT_RECORD_CHANGED')
        else:
            atomic_write(path,raw,replace=False)

    def run(self):
        from .operations import _ConfigPreflightPermit, _config_preflight_candidate, _config_preflight_records
        approval_raw = read_ordinary(_trusted_file(self.approval_path),private=True)
        approval = self._decode(approval_raw)
        if (set(approval) != self.APPROVAL_KEYS or type(approval['version']) is not int
                or approval['version'] != 1 or approval['contract'] != self.CONTRACT
                or approval['approved_by'] != 'PM' or approval['operation_id'] != self.operation_id
                or approval['environment'] != self.app.environment
                or type(approval['allowed_fields']) is not list
                or not all(isinstance(x,str) for x in approval['allowed_fields'])
                or approval['allowed_fields'] != sorted(set(approval['allowed_fields']))):
            _fail('CONFIG_PREFLIGHT_APPROVAL_INVALID')
        path = self.engine._journal_path(self.operation_id)
        with self.engine._operation_lock() as high:
            high.assert_valid()
            # Bind the actual file, not an approval dict cached before the lock.
            if read_ordinary(self.approval_path,private=True) != approval_raw:
                _fail('CONFIG_PREFLIGHT_APPROVAL_CHANGED')
            original_raw = read_ordinary(path,private=True)
            context = json.loads(original_raw)
            lineage_path = self.directory/'lineage.json'
            if lineage_path.exists() or lineage_path.is_symlink():
                lineage = read_private_json(lineage_path)
                if lineage.get('approval_sha256') != sha256(approval_raw):
                    _fail('CONFIG_PREFLIGHT_APPROVAL_CHANGED')
                if sha256(original_raw) != lineage.get('original_journal_sha256'):
                    _config_preflight_records(self.engine,context)
                    if context.get('status') not in {'COMMITTED','COMPLETE'}:
                        self.engine._assert_no_pending(exclude=self.operation_id)
                    return self.engine._resume_locked(self.operation_id,high)
            _config_preflight_candidate(self.engine,context,self.operation_id)
            reference = self._reference(path,original_raw)
            old_plan = context['plan']
            if (approval['original_journal'] != reference
                    or approval['original_plan_sha256'] != sha256(canonical_bytes(old_plan))
                    or old_plan['environment'] != approval['environment']
                    or context['environment'] != approval['environment']
                    or old_plan['operation_id'] != self.operation_id
                    or old_plan['project'] != approval['project']
                    or old_plan['version_root'] != approval['source']['version_root']
                    or old_plan['source_commit'] != approval['source']['source_commit']
                    or old_plan['base_revision'] != approval['base_revision']
                    or old_plan['metadata']['config_plan']['source'] != approval['source']):
                _fail('CONFIG_PREFLIGHT_ORIGINAL_CHANGED')
            self.engine._assert_no_pending(exclude=self.operation_id)
            current = self.app.store.current()
            base = self.app.store.read_revision(approval['base_revision'])
            target = self.app.store.read_revision(approval['target_revision'])
            if (current is None or current.revision != base.revision or target.environment != base.environment
                    or base.source.to_mapping() != approval['source'] or target.source != base.source
                    or target.fingerprint != approval['target_fingerprint']
                    or self.app._project_for_revision(target) != approval['project']):
                _fail('CONFIG_PREFLIGHT_TARGET_CHANGED')
            expected_baseline = approval['baseline']
            if (not isinstance(expected_baseline,dict) or set(expected_baseline) != {'files','containers','extra_files'}
                    or not isinstance(expected_baseline['extra_files'],list)
                    or not all(isinstance(x,str) for x in expected_baseline['extra_files'])
                    or canonical_bytes(self.baseline(approval['project'],expected_baseline['extra_files']))
                       != canonical_bytes(expected_baseline)):
                _fail('CONFIG_PREFLIGHT_BASELINE_CHANGED')
            self.app._validate_target_layout(target,self.app.version_root)
            from .c2_config import validate_proof
            validate_proof(target.values,environment=self.app.environment,version_root=self.app.version_root,
                           source_commit=target.source.source_commit,live=True,
                           pve_host_mapping=target.pve_host_mapping,runtime_root=self.app.version_root)
            validate_browser_target(target.values)
            permit = _ConfigPreflightPermit(self.engine,self.operation_id,sha256(original_raw),
                approval['environment'],approval['project'],approval['source'],base.revision,target.revision,
                target.content_fingerprint,tuple(approval['allowed_fields']))
            config_plan = self.app._make_config_plan(base_revision=base.revision,target_revision=target.revision,
                allowed_fields=approval['allowed_fields'],plan_id=self.operation_id.replace('-',''))
            operation = self.app._operation_config_plan(config_plan,_preflight_permit=permit)
            if operation.project != approval['project']:
                _fail('CONFIG_PREFLIGHT_TARGET_CHANGED')
            envelope = {'config_plan':config_plan.to_mapping(),'operation_plan':operation.as_dict()}
            encoded_plan = canonical_bytes(envelope)
            lineage = {'contract':self.CONTRACT,'operation_id':self.operation_id,
                       'original_journal_sha256':sha256(original_raw),
                       'original_plan_sha256':sha256(canonical_bytes(old_plan)),
                       'approval_sha256':sha256(approval_raw),'new_plan_sha256':sha256(encoded_plan)}
            for directory in (self.directory.parent,self.directory):
                directory.mkdir(mode=0o700,exist_ok=True)
                _trusted_directory(directory)
            if any(p.name not in {'original-journal.json','original-plan.json','approval.json','plan.json','lineage.json'}
                   for p in self.directory.iterdir()):
                _fail('CONFIG_PREFLIGHT_RECORD_CHANGED')
            self._persist('original-journal.json',original_raw)
            self._persist('original-plan.json',canonical_bytes(old_plan))
            self._persist('approval.json',approval_raw)
            self._persist('plan.json',encoded_plan)
            self._persist('lineage.json',canonical_bytes(lineage))
            # Recheck the no-effect baseline after all read-only derivation and
            # before the durable one-way bind to the normal effects chain.
            if (canonical_bytes(self.baseline(approval['project'],expected_baseline['extra_files']))
                    != canonical_bytes(expected_baseline)):
                _fail('CONFIG_PREFLIGHT_BASELINE_CHANGED')
            return self.engine._apply_config_preflight(operation,lineage,permit,high)


class _PveEnablePreflightResume(_RuntimePreflightBaseline):
    """One ordinary enable after a fully proved pre-admin host rejection."""
    CONTRACT = 'PVE_ENABLE_PREFLIGHT_RESUME_V1'
    NATIVE_BASE = Path('/var/lib/remote-ops/native-control-captures')
    APPROVAL_KEYS = {'version','contract','approved_by','operation_id','original_journal',
                     'environment','project','source','current_revision','revision_fingerprint',
                     'native_capture','sdk_capture','evidence','baseline'}
    _decode = staticmethod(_ConfigPreflightResume._decode)
    _reference = staticmethod(_ConfigPreflightResume._reference)

    def __init__(self, app, operation_id, approval_path):
        self.app,self.engine = app,app.engine
        self.operation_id = str(operation_id)
        self.engine._journal_path(self.operation_id)
        self.approval_path = Path(approval_path)
        self.directory = self.engine.journal_dir/self.operation_id/'pve-enable-preflight'

    @staticmethod
    def _directory(path):
        _trusted_directory(path)
        if path.resolve() != path:
            _fail('PVE_PREFLIGHT_EVIDENCE_INVALID')

    @staticmethod
    def _stdout_fields(raw):
        fields = {}
        for line in raw.decode('ascii').splitlines():
            key,separator,value = line.partition(':')
            key,value = key.strip(),value.strip()
            if not separator or key in fields:
                _fail('PVE_PREFLIGHT_EVIDENCE_INVALID')
            fields[key] = value
        return fields

    @classmethod
    def failure_evidence(cls, engine, original, native, sdk):
        """Validate all original bytes, including the hash-proved parent image.

        PVE's ordinary SDK intent legitimately has source_commit=None and an
        empty plan hash. The material/native producer supplies the business S.
        """
        try:
            operation = original['operation_id']
            if (original['kind'] != 'pve' or original['action'] != 'enable'
                    or original['status'] != 'FAIL' or original['phase'] != 'FAIL'
                    or original['control_code'] != 'CONTROL_HOST_PREFLIGHT_FAILED'
                    or 'pve_preflight_retry' in original):
                raise ValueError()
            expected_keys = {'version','operation_id','kind','environment','status','phase','action',
                'project','version_root','high_lock_path','config_revision','revision_fingerprint',
                'source_commit','before_env_hex','control_receipt','control_code'}
            if set(original) != expected_keys:
                raise ValueError()
            material = Path(original['version_root'])
            native,sdk = Path(native),Path(sdk)
            if (native.parent != cls.NATIVE_BASE or str(uuid.UUID(native.name)) != native.name
                    or sdk.parent != engine.journal_dir/operation/'native-control-captures'
                    or str(uuid.UUID(sdk.name)) != sdk.name):
                raise ValueError()
            cls._directory(native);cls._directory(sdk)
            records = {}
            def read(key,path):
                raw = read_ordinary(path,private=True)
                records[key] = (path,raw)
                return raw
            intent=json.loads(read('sdk/intent.json',sdk/'intent.json'))
            outcome=json.loads(read('sdk/outcome.json',sdk/'outcome.json'))
            stdout=read('sdk/stdout.private',sdk/'stdout.private')
            stderr=read('sdk/stderr.private',sdk/'stderr.private')
            n=json.loads(read('native/native-return.json',native/'native-return.json'))
            failure={'RESULT':'FAIL','CODE':'CONTROL_HOST_PREFLIGHT_FAILED','CONTROL_CODE':'NOT_ATTEMPTED',
                     'FENCE_STATE':'UNKNOWN','DRAIN_STATE':'NOT_ATTEMPTED','RESIDUAL_PRESENT':'false'}
            if (cls._stdout_fields(stdout) != failure or stderr or original['control_receipt'] != failure
                    or outcome['fields'] != failure or outcome['status'] != 'FAIL'
                    or outcome['code'] != failure['CODE'] or outcome['exit'] != 1
                    or outcome['timeout'] is not False or outcome['exec_continuation'] is not None
                    or outcome['stdout_sha256'] != sha256(stdout) or outcome['stderr_sha256'] != sha256(stderr)
                    or outcome['stdout_path'] != str(sdk/'stdout.private') or outcome['stderr_path'] != str(sdk/'stderr.private')):
                raise ValueError()
            before={k:v for k,v in original.items() if k not in {'control_code','control_receipt'}}
            before.update(status='IN_PROGRESS',phase='PREPARED')
            before_raw=canonical_bytes(before);parent_hash=sha256(before_raw)
            parent_path=str(engine._journal_path(operation));plan_hash=sha256(canonical_bytes({}))
            script=material/'scripts/proxmox-refresh-control.sh'
            if (intent['parent_journal'] != parent_path or outcome['parent_journal'] != parent_path
                    or intent['parent_sha256'] != parent_hash or intent['plan_sha256'] != plan_hash
                    or intent['phase'] != 'PREPARED' or intent['action'] != 'enable'
                    or intent['source_commit'] is not None or intent['exec_continuation'] is not None
                    or intent['native_controller_binding'] != '' or intent['interpreter'] is not None
                    or intent['root'] != str(material) or intent['actual_script'] != str(script)
                    or intent['host_runtime'] != outcome['host_runtime'] or outcome['interpreter'] is not None
                    or intent['high_lock_path'] != original['high_lock_path']
                    or n['contract'] != 'C2_NATIVE_CAPTURE_CHAIN_V1' or n['operation_id'] != operation
                    or n['native_invocation_id'] != native.name or n['action'] != 'enable'
                    or n['result'] != 'FAIL' or n['code'] != failure['CODE']
                    or n['control_code'] != 'NOT_ATTEMPTED' or n['fence_state'] != 'UNKNOWN'
                    or n['parent_sha256'] != parent_hash or n['parent_journal'] != parent_path
                    or n['plan_sha256'] != plan_hash or n['material_root'] != str(material)
                    or n['source_commit'] != original['source_commit'] or n['actual_script_path'] != str(script)
                    or any(n[key] is not None for key in ('binding_path','binding_sha256','controller_source'))):
                raise ValueError()
            version=json.loads(read_ordinary(material/'VERSION.json'))
            manifest={name:digest for digest,name in (line.split('  ',1)
                for line in read_ordinary(material/'MANIFEST-SHA256.txt').decode().splitlines())}
            if (version['source_commit'] != original['source_commit']
                    or sha256(read_ordinary(script)) != manifest['scripts/proxmox-refresh-control.sh']
                    or n['actual_script_sha256'] != manifest['scripts/proxmox-refresh-control.sh']
                    or intent['actual_script_sha256'] != n['actual_script_sha256']
                    or sha256(read_ordinary(material/'scripts/ubuntu-preflight.sh')) != manifest['scripts/ubuntu-preflight.sh']):
                raise ValueError()
            expected_sdk_argv=[str(script),'enable','--reason','ACTIVATION_BEGIN','--parent-fd',
                               str(intent['parent_fd']),'--parent-journal',parent_path]
            if intent['argv'] != expected_sdk_argv or set(p.name for p in sdk.iterdir()) != {'intent.json','outcome.json','stdout.private','stderr.private'}:
                raise ValueError()
            prefix=['docker','compose','--project-name',original['project'],'--project-directory',str(material),
                    '--env-file',str(material/'.env'),'-f',str(material/'docker-compose.yml')]
            image='remote-ops/api:'+version['image_tag']
            commands=[prefix+['--profile','admin','config','--format','json'],
                      ['docker','image','inspect','--format','{{.Id}}',image],
                      ['docker','image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}',image],
                      prefix+['ps','-aq','proxmox-refresh-worker'],None,['bash',str(material/'scripts/ubuntu-preflight.sh')]]
            if [x['sequence'] for x in n['children']] != list(range(1,7)):
                raise ValueError()
            child_outputs=[];native_names={'native-return.json'}
            for number,child in enumerate(n['children'],1):
                if set(child) != {'sequence','files'} or set(child['files']) != {'intent','result','stdout','stderr'}:
                    raise ValueError()
                values={}
                for kind,suffix in [('intent','.intent.json'),('result','.result.json'),('stdout',''),('stderr','.stderr')]:
                    name='out.'+str(number)+suffix;ref=child['files'][kind]
                    data=read('native/'+name,native/name);native_names.add(name)
                    if ref != {'name':name,'bytes':len(data),'sha256':sha256(data)}:
                        raise ValueError()
                    values[kind]=data
                ci,cr=json.loads(values['intent']),json.loads(values['result'])
                if number==5:
                    workers=child_outputs[3].decode().split()
                    if len(workers)!=1 or not re.fullmatch('[0-9a-f]{64}',workers[0]):raise ValueError()
                    commands[4]=['docker','inspect',workers[0]]
                if (ci['argv'] != commands[number-1] or ci['native_invocation_id'] != native.name
                        or ci['action'] != 'enable' or ci['material_root'] != str(material)
                        or ci['source_commit'] != original['source_commit'] or ci['phase'] != 'enable'
                        or ci['parent_phase'] != 'PREPARED' or ci['protocol_kind'] != '' or ci['protocol_mode'] != ''
                        or ci['parent_journal'] != parent_path or ci['plan_sha256'] != plan_hash
                        or ci['parent_fd'] != intent['parent_fd'] or ci['high_lock_path'] != intent['high_lock_path']
                        or ci['control_lock_path'] != intent['control_lock_path'] or ci['control_fd'] != 9
                        or cr['timeout'] is not False or cr.get('started',True) is not True
                        or cr['exit'] != (1 if number==6 else 0)
                        or cr['stdout'] != str(native/('out.'+str(number))) or cr['stderr'] != str(native/('out.'+str(number)+'.stderr'))
                        or cr['stdout_sha256'] != sha256(values['stdout']) or cr['stderr_sha256'] != sha256(values['stderr'])
                        or type(ci['issued_at_ns']) is not int or type(cr['ended_at_ns']) is not int
                        or not intent['issued_at_ns'] <= ci['issued_at_ns'] <= cr['ended_at_ns'] <= outcome['ended_at_ns']):
                    raise ValueError()
                child_outputs.append(values['stdout'])
            if set(p.name for p in native.iterdir()) != native_names:
                raise ValueError()
            worker=json.loads(child_outputs[4])
            if len(worker)!=1 or worker[0]['Id'] != child_outputs[3].decode().strip() or worker[0]['State']['Running'] is not False:
                raise ValueError()
            return records,before_raw
        except (OSError,KeyError,TypeError,ValueError,ReleaseError):
            _fail('PVE_PREFLIGHT_EVIDENCE_INVALID')

    def _persist(self, name, raw):
        path=self.directory/name
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        self._directory(path.parent)
        if path.exists() or path.is_symlink():
            if read_ordinary(path,private=True) != raw:_fail('PVE_PREFLIGHT_RECORD_CHANGED')
        else:atomic_write(path,raw,replace=False)

    def _activity(self):
        self.app._ensure_renderer()
        docker=self.app.renderer.executable
        environment={'PATH':os.pathsep.join(self.app.renderer.command_path),'HOME':'/root','LANG':'C.UTF-8'}
        ids=subprocess.run([docker,'ps','-q','--no-trunc','--filter',
            'label=com.docker.compose.project='+self.engine.project,'--filter','label=com.docker.compose.service=api'],
            env=environment,capture_output=True,timeout=15)
        identifiers=ids.stdout.decode().split()
        if ids.returncode or len(identifiers)!=1 or not re.fullmatch('[0-9a-f]{64}',identifiers[0]):
            _fail('PVE_PREFLIGHT_ACTIVITY_UNAVAILABLE')
        code="""import json,os
from sqlalchemy import create_engine,text
engine=create_engine(os.environ['APP_DATABASE_URL'])
queries={
'leases':"SELECT COUNT(*) FROM workspace_leases WHERE status IN ('LEASED','IN_USE','DISCONNECTED','RELEASING')",
'sessions':'SELECT COUNT(*) FROM remote_sessions WHERE disconnected_at IS NULL',
'slots':'SELECT COUNT(*) FROM workspace_lease_slots',
'transfers':"SELECT COUNT(*) FROM file_transfer_records WHERE status='STARTED'",
'launch':"SELECT COUNT(*) FROM guacamole_launch_intents WHERE status IN ('PENDING','CONNECTED')",
'claims':"SELECT COUNT(*) FROM guacamole_launch_claims WHERE state NOT IN ('CONSUMED','CANCELLED','CANCELED','EXPIRED','REJECTED','FAILED','RELEASED')",
'reserved':'SELECT COUNT(*) FROM resource_onboarding_operations WHERE active_reservation=1',
'fence':"SELECT COUNT(*) FROM guacamole_maintenance_fence WHERE phase<>'IDLE' OR holder_operation_id IS NOT NULL"}
with engine.connect() as connection:
 connection.exec_driver_sql('START TRANSACTION READ ONLY')
 values={k:connection.execute(text(q)).scalar_one() for k,q in queries.items()}
 connection.rollback()
engine.dispose();print(json.dumps(values))
"""
        result=subprocess.run([docker,'exec','-i',identifiers[0],'/usr/local/bin/remote-ops-runtime-env','python','-c',code],
            env=environment,capture_output=True,timeout=30)
        try:
            values=json.loads(result.stdout)
            if (result.returncode or set(values) != {'leases','sessions','slots','transfers','launch','claims','reserved','fence'}
                    or any(type(x) is not int or x != 0 for x in values.values())):
                raise ValueError()
        except (ValueError,TypeError):_fail('PVE_PREFLIGHT_ACTIVITY_PRESENT_OR_UNKNOWN')
        return values

    def _fresh(self, approval):
        current=self.app.store.current()
        revision=self.app.store.read_revision(approval['current_revision'])
        if (current is None or current.revision != revision.revision
                or revision.fingerprint != approval['revision_fingerprint']
                or revision.source.to_mapping() != approval['source']
                or self.app._project_for_revision(revision) != approval['project']
                or Path(revision.source.version_root) != self.app.version_root):
            _fail('PVE_PREFLIGHT_SCOPE_CHANGED')
        self.app._validate_target_layout(revision,self.app.version_root)
        observed=self.app.adapter.observe()
        if (observed.env_enabled is not True or observed.db_enabled is not False
                or observed.admission is not False or observed.inflight is not False
                or observed.worker_state not in {'STOPPED','NONE'}):
            _fail('PVE_PREFLIGHT_OFF_BASELINE_CHANGED')
        self._activity()
        baseline=approval['baseline']
        if canonical_bytes(self.baseline(approval['project'],baseline['extra_files'])) != canonical_bytes(baseline):
            _fail('PVE_PREFLIGHT_BASELINE_CHANGED')

    def _host_preflight(self):
        descriptor=read_private_json(self.app.registry_root/'host-runtime.json')
        env={'PATH':str(Path(descriptor['python']).parent)+':/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
             'HOME':'/root','LANG':'C.UTF-8','PYTHONNOUSERSITE':'1','PYTHONDONTWRITEBYTECODE':'1'}
        result=subprocess.run(['/usr/bin/bash',str(self.app.version_root/'scripts/ubuntu-preflight.sh')],
            env=env,capture_output=True,timeout=300)
        if result.returncode:_fail('PVE_PREFLIGHT_HOST_STILL_REJECTS')

    def run(self):
        approval_raw=read_ordinary(_trusted_file(self.approval_path),private=True)
        approval=self._decode(approval_raw)
        if (set(approval) != self.APPROVAL_KEYS or type(approval['version']) is not int or approval['version']!=1
                or approval['contract']!=self.CONTRACT or approval['approved_by']!='PM'
                or approval['operation_id']!=self.operation_id or approval['environment']!=self.app.environment):
            _fail('PVE_PREFLIGHT_APPROVAL_INVALID')
        journal=self.engine._journal_path(self.operation_id)
        with self.engine._operation_lock() as high:
            high.assert_valid()
            if read_ordinary(self.approval_path,private=True)!=approval_raw:_fail('PVE_PREFLIGHT_APPROVAL_CHANGED')
            raw=read_ordinary(journal,private=True);context=json.loads(raw)
            lineage_path=self.directory/'lineage.json'
            if lineage_path.exists() or lineage_path.is_symlink():
                lineage=read_private_json(lineage_path)
                if lineage['approval_sha256']!=sha256(approval_raw):_fail('PVE_PREFLIGHT_APPROVAL_CHANGED')
                if sha256(raw)!=lineage['original_journal_sha256']:
                    self.records(self.engine,context)
                    if context['status']!='PASS':self.engine._assert_no_pending(exclude=self.operation_id)
                    return self.resume_bound(self.engine,context,high)
            if self._reference(journal,raw)!=approval['original_journal']:_fail('PVE_PREFLIGHT_ORIGINAL_CHANGED')
            records,parent=self.failure_evidence(self.engine,context,approval['native_capture'],approval['sdk_capture'])
            index={key:self._reference(path,value) for key,(path,value) in records.items()}
            if index != approval['evidence']:_fail('PVE_PREFLIGHT_EVIDENCE_CHANGED')
            if (context['environment']!=approval['environment'] or context['project']!=approval['project']
                    or context['config_revision']!=approval['current_revision']
                    or context['revision_fingerprint']!=approval['revision_fingerprint']
                    or context['source_commit']!=approval['source']['source_commit']
                    or context['version_root']!=approval['source']['version_root']
                    or bytes.fromhex(context['before_env_hex'])!=read_ordinary(self.app.version_root/'.env',private=True)):
                _fail('PVE_PREFLIGHT_SCOPE_CHANGED')
            self.engine._assert_no_pending(exclude=self.operation_id)
            self._fresh(approval);self._host_preflight()
            self._persist('original-journal.json',raw)
            self._persist('parent-before-image.json',parent)
            self._persist('approval.json',approval_raw)
            for key,(_path,data) in records.items():self._persist('original/'+key,data)
            self._persist('evidence-index.json',canonical_bytes(index))
            lineage={'contract':self.CONTRACT,'operation_id':self.operation_id,
                     'original_journal_sha256':sha256(raw),'approval_sha256':sha256(approval_raw),
                     'evidence_index_sha256':sha256(canonical_bytes(index)),
                     'parent_before_image_sha256':sha256(parent)}
            if lineage_path.exists():
                existing=read_private_json(lineage_path)
                if {k:existing[k] for k in lineage}!=lineage:_fail('PVE_PREFLIGHT_RECORD_CHANGED')
                lineage=existing
            else:
                lineage['sdk_attempt_id']=str(uuid.uuid4())
                self._persist('lineage.json',canonical_bytes(lineage))
            self._fresh(approval)
            new={k:v for k,v in context.items() if k not in {'control_code','control_receipt'}}
            new.update(status='IN_PROGRESS',phase='PVE_PREFLIGHT_BOUND',pve_preflight_retry=lineage)
            self.engine._write_journal(new)
            # Both durable markers precede the only native dispatch. A new
            # process never executes this branch after the journal is bound.
            new['phase']='PVE_PREFLIGHT_ISSUING'
            self._persist('attempt.json',canonical_bytes({'sdk_attempt_id':lineage['sdk_attempt_id'],
                'parent_sha256':sha256(canonical_bytes(new)),'operation_id':self.operation_id}))
            self.engine._write_journal(new)
            self.app.adapter.native_capture_id=lineage['sdk_attempt_id']
            outcome=self.engine._control_call('enable',high,journal)
            if outcome.status=='PASS':
                if self._pass_evidence(self.engine,new) is None:
                    self.engine._unknown(new,'PVE_PREFLIGHT_PASS_EVIDENCE_MISSING')
                    return self.engine._result(new)
            self.engine._finish_control(new,outcome,high)
            return self.engine._result(new)

    @classmethod
    def records(cls, engine, context):
        """Immutable retry lineage gate shared by every new journal reader."""
        try:
            marker=context['pve_preflight_retry'];op=context['operation_id']
            directory=engine.journal_dir/op/'pve-enable-preflight'
            cls._directory(directory);cls._directory(directory.parent)
            if read_private_json(directory/'lineage.json')!=marker or marker['contract']!=cls.CONTRACT or marker['operation_id']!=op:
                raise ValueError()
            original=read_ordinary(directory/'original-journal.json',private=True)
            approval_raw=read_ordinary(directory/'approval.json',private=True)
            index_raw=read_ordinary(directory/'evidence-index.json',private=True)
            parent=read_ordinary(directory/'parent-before-image.json',private=True)
            if (sha256(original)!=marker['original_journal_sha256'] or sha256(approval_raw)!=marker['approval_sha256']
                    or sha256(index_raw)!=marker['evidence_index_sha256'] or sha256(parent)!=marker['parent_before_image_sha256']):
                raise ValueError()
            approval=cls._decode(approval_raw);old=json.loads(original);index=json.loads(index_raw)
            if (set(approval)!=cls.APPROVAL_KEYS or approval['approved_by']!='PM' or approval['contract']!=cls.CONTRACT
                    or approval['operation_id']!=op or approval['original_journal']!=cls._reference(engine._journal_path(op),original)
                    or index!=approval['evidence'] or json.loads(parent)['operation_id']!=op):
                raise ValueError()
            for key,reference in index.items():
                relative=Path(key)
                if relative.is_absolute() or '..' in relative.parts:raise ValueError()
                raw=read_ordinary(directory/'original'/relative,private=True)
                if len(raw)!=reference['bytes'] or sha256(raw)!=reference['sha256']:raise ValueError()
            if (context['kind']!='pve' or context['action']!='enable' or old['source_commit']!=context['source_commit']
                    or context['config_revision']!=approval['current_revision']
                    or context['revision_fingerprint']!=approval['revision_fingerprint']
                    or context['environment']!=approval['environment'] or context['project']!=approval['project']
                    or context['version_root']!=approval['source']['version_root']
                    or context['source_commit']!=approval['source']['source_commit']):raise ValueError()
            revision=engine.revision_store.read_revision(context['config_revision'])
            if revision.fingerprint!=approval['revision_fingerprint']:raise ValueError()
            if context['status']=='PASS' and (context['phase']!='COMPLETE' or context.get('control_code')!='ENABLE_CONFIRMED'):
                raise ValueError()
            if context['status']=='PASS':
                witness=read_private_json(directory/'pass-evidence.json')
                sdk=engine.journal_dir/op/'native-control-captures'/marker['sdk_attempt_id']
                native=cls.NATIVE_BASE/witness['native_invocation_id']
                if (witness['sdk_attempt_id']!=marker['sdk_attempt_id'] or str(native)==approval['native_capture']
                        or sha256(read_ordinary(sdk/'outcome.json',private=True))!=witness['sdk_outcome_sha256']
                        or sha256(read_ordinary(native/'native-return.json',private=True))!=witness['native_return_sha256']
                        or context['control_receipt']!=read_private_json(sdk/'outcome.json')['fields']
                        or context['control_receipt'].get('RESULT')!='PASS'
                        or context['control_receipt'].get('CODE')!='ENABLE_CONFIRMED'
                        or 'target_env_identity' not in context or 'target_env_sha256' not in context):
                    raise ValueError()
                for child in read_private_json(native/'native-return.json')['children']:
                    for reference in child['files'].values():
                        name=reference['name']
                        if Path(name).name!=name:raise ValueError()
                        raw=read_ordinary(native/name,private=True)
                        if len(raw)!=reference['bytes'] or sha256(raw)!=reference['sha256']:raise ValueError()
            return approval,directory
        except (OSError,KeyError,TypeError,ValueError,ReleaseError):
            _fail('PVE_PREFLIGHT_RECORD_CHANGED')

    @classmethod
    def _pass_evidence(cls, engine, context):
        """Read a returned successful attempt; never redispatch native enable."""
        approval,directory=cls.records(engine,context)
        attempt=read_private_json(directory/'attempt.json')
        token=context['pve_preflight_retry']['sdk_attempt_id']
        if attempt['sdk_attempt_id']!=token or attempt['operation_id']!=context['operation_id']:
            _fail('PVE_PREFLIGHT_RECORD_CHANGED')
        sdk=engine.journal_dir/context['operation_id']/'native-control-captures'/token
        if not (sdk/'outcome.json').exists():return None
        try:
            cls._directory(sdk)
            intent=read_private_json(sdk/'intent.json');outcome=read_private_json(sdk/'outcome.json')
            stdout=read_ordinary(sdk/'stdout.private',private=True);stderr=read_ordinary(sdk/'stderr.private',private=True)
            fields=cls._stdout_fields(stdout)
            script=Path(context['version_root'])/'scripts/proxmox-refresh-control.sh'
            manifest={name:digest for digest,name in (line.split('  ',1)
                for line in read_ordinary(Path(context['version_root'])/'MANIFEST-SHA256.txt').decode().splitlines())}
            if (outcome['status']!='PASS' or outcome['code']!='ENABLE_CONFIRMED' or outcome['exit']!=0
                    or outcome['timeout'] is not False or outcome['fields']!=fields or stderr
                    or fields['RESULT']!='PASS' or fields['CODE']!='ENABLE_CONFIRMED'
                    or fields['FENCE_STATE']!='CONFIRMED_TRUE' or fields['RESIDUAL_PRESENT']!='false'
                    or fields['CONTROL_CODE'] not in {'CONTROL_CHANGED','CONTROL_NOOP','CONTROL_ALREADY_ENABLED'}
                    or outcome['stdout_sha256']!=sha256(stdout) or outcome['stderr_sha256']!=sha256(stderr)
                    or outcome['stdout_path']!=str(sdk/'stdout.private') or outcome['stderr_path']!=str(sdk/'stderr.private')
                    or outcome['parent_journal']!=str(engine._journal_path(context['operation_id']))
                    or intent['parent_sha256']!=attempt['parent_sha256'] or intent['action']!='enable'
                    or intent['parent_journal']!=outcome['parent_journal'] or intent['exec_continuation'] is not None
                    or intent['native_controller_binding']!='' or intent['interpreter'] is not None
                    or intent['root']!=context['version_root'] or intent['actual_script']!=str(script)
                    or intent['actual_script_sha256']!=manifest['scripts/proxmox-refresh-control.sh']
                    or sha256(read_ordinary(script))!=intent['actual_script_sha256']
                    or intent['source_commit'] is not None or intent['phase']!='PVE_PREFLIGHT_ISSUING'
                    or intent['plan_sha256']!=sha256(canonical_bytes({}))
                    or intent['high_lock_path']!=context['high_lock_path']
                    or intent['host_runtime']!=outcome['host_runtime'] or outcome['interpreter'] is not None
                    or outcome['exec_continuation'] is not None
                    or intent['argv']!=[str(script),'enable','--reason','ACTIVATION_BEGIN','--parent-fd',
                                        str(intent['parent_fd']),'--parent-journal',intent['parent_journal']]):return None
            matched=[]
            for root in cls.NATIVE_BASE.iterdir():
                path=root/'native-return.json'
                if root.is_symlink() or not root.is_dir() or not path.exists():continue
                if path.stat().st_mtime_ns < intent['issued_at_ns']:continue
                try:value=read_private_json(path)
                except (OSError,ReleaseError):continue
                if value.get('operation_id')==context['operation_id'] and value.get('parent_sha256')==attempt['parent_sha256']:
                    matched.append((root,value))
            if len(matched)!=1:return None
            root,n=matched[0];cls._directory(root)
            if (str(root)==approval['native_capture'] or n['native_invocation_id']!=root.name
                    or n['contract']!='C2_NATIVE_CAPTURE_CHAIN_V1' or n['action']!='enable'
                    or n['result']!='PASS' or n['code']!='ENABLE_CONFIRMED'
                    or n['control_code']!=fields['CONTROL_CODE'] or n['fence_state']!='CONFIRMED_TRUE'
                    or n['source_commit']!=context['source_commit'] or n['material_root']!=context['version_root']
                    or n['actual_script_path']!=intent['actual_script'] or n['actual_script_sha256']!=intent['actual_script_sha256']
                    or n['parent_journal']!=intent['parent_journal'] or n['plan_sha256']!=intent['plan_sha256']
                    or any(n[key] is not None for key in ('binding_path','binding_sha256','controller_source'))):return None
            names={'native-return.json'}
            if [x['sequence'] for x in n['children']]!=list(range(1,len(n['children'])+1)) or len(n['children'])<7:return None
            for child in n['children']:
                number=child['sequence'];values={}
                for kind,suffix in [('intent','.intent.json'),('result','.result.json'),('stdout',''),('stderr','.stderr')]:
                    name='out.'+str(number)+suffix;raw=read_ordinary(root/name,private=True);names.add(name)
                    if child['files'][kind]!={'name':name,'bytes':len(raw),'sha256':sha256(raw)}:return None
                    values[kind]=raw
                ci,cr=json.loads(values['intent']),json.loads(values['result'])
                if (ci['native_invocation_id']!=root.name or ci['parent_journal']!=intent['parent_journal']
                        or ci['parent_phase']!='PVE_PREFLIGHT_ISSUING' or ci['action']!='enable'
                        or ci['source_commit']!=context['source_commit'] or ci['material_root']!=context['version_root']
                        or ci['plan_sha256']!=intent['plan_sha256'] or ci['parent_fd']!=intent['parent_fd']
                        or ci['high_lock_path']!=intent['high_lock_path'] or ci['control_lock_path']!=intent['control_lock_path']
                        or ci['control_fd']!=9
                        or cr['exit']!=0 or cr['timeout'] is not False
                        or cr['stdout']!=str(root/('out.'+str(number)))
                        or cr['stderr']!=str(root/('out.'+str(number)+'.stderr'))
                        or not intent['issued_at_ns']<=ci['issued_at_ns']<=cr['ended_at_ns']<=outcome['ended_at_ns']
                        or cr['stdout_sha256']!=sha256(values['stdout']) or cr['stderr_sha256']!=sha256(values['stderr'])):return None
            if set(x.name for x in root.iterdir())!=names:return None
            proof={'sdk_attempt_id':token,'native_invocation_id':root.name,
                   'sdk_outcome_sha256':sha256(read_ordinary(sdk/'outcome.json',private=True)),
                   'native_return_sha256':sha256(read_ordinary(root/'native-return.json',private=True))}
            path=directory/'pass-evidence.json';encoded=canonical_bytes(proof)
            if path.exists():
                if read_ordinary(path,private=True)!=encoded:_fail('PVE_PREFLIGHT_RECORD_CHANGED')
            else:atomic_write(path,encoded,replace=False)
            return ActionOutcome('PASS','ENABLE_CONFIRMED',fields=fields)
        except (OSError,KeyError,TypeError,ValueError):return None

    @classmethod
    def resume_bound(cls, engine, context, high):
        cls.records(engine,context);high.assert_valid()
        if context['status']=='PASS' and context['phase']=='COMPLETE':return engine._result(context)
        if not (engine.journal_dir/context['operation_id']/'pve-enable-preflight/attempt.json').exists():
            engine._unknown(context,'PVE_PREFLIGHT_ATTEMPT_OUTCOME_UNKNOWN')
            return engine._result(context)
        outcome=cls._pass_evidence(engine,context)
        if outcome is None:
            engine._unknown(context,'PVE_PREFLIGHT_ATTEMPT_OUTCOME_UNKNOWN')
            return engine._result(context)
        if context.get('control_code')=='ENABLE_CONFIRMED' and 'target_env_identity' in context:
            engine._complete_control_metadata(context,high)
        else:engine._finish_control(context,outcome,high)
        return engine._result(context)


__all__ = ["RuntimeApplication"]
